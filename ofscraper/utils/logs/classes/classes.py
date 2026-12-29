import functools
import logging
import re

from rich.errors import MarkupError, StyleSyntaxError
from rich.logging import RichHandler
from rich.style import Style
from rich.text import Text

# Assumes you have this module for getting sensitive patterns
import ofscraper.utils.logs.utils.sensitive as sensitive


def _unescape(t: str) -> str:
    # What Rich would have done with "\[" escapes
    return re.sub(r"\\(\[)", r"\1", t)


@functools.lru_cache(maxsize=1024)
def _is_style(tag: str) -> bool:
    """Whether the text of a tag, such as "bold red" or "/bold", is formatting."""
    name = tag.removeprefix("/").strip()
    if not name or name == "link" or name.startswith("link=http"):
        return True
    try:
        Style.parse(name)
    except StyleSyntaxError:
        return False
    return True


def keep_brackets(t: str) -> str:
    """Escape text in brackets that isn't formatting, such as a "[creator]"
    before a message: Rich takes any lowercase word in brackets for a style,
    and leaves it out."""

    def escaped(match):
        slashes, tag = match.groups()
        # an odd number of backslashes escapes it already
        if len(slashes) % 2 or _is_style(tag):
            return match.group()
        return f"{slashes * 2}\\[{tag}]"

    # what Rich reads as a tag (rich.markup.RE_TAGS)
    return re.sub(r"(\\*)\[([a-z#/@][^\[]*?)\]", escaped, t)


def markup_text(t: str) -> Text:
    """Styled text of a Rich-markup string; the text as is (escapes removed)
    if the markup is broken (e.g. a stray closing tag), so the line is still
    shown."""
    try:
        return Text.from_markup(keep_brackets(t))
    except MarkupError:
        return Text(_unescape(t))


def strip_markup(t: str) -> str:
    """Plain text of a Rich-markup string, as :func:`markup_text` reads it."""
    return markup_text(t).plain


class SafeRichHandler(RichHandler):
    """RichHandler that prints a line with broken markup as plain text instead
    of dropping it."""

    def render_message(self, record, message):
        try:
            return super().render_message(record, keep_brackets(message))
        except MarkupError:
            return Text(_unescape(message))


class TraceBackOnly(logging.Filter):
    """A filter to only allow log records with a specific traceback level."""

    def filter(self, record):
        return record.levelno == 11


class NoTraceBack(logging.Filter):
    """A filter to exclude log records with a specific traceback level."""

    def filter(self, record):
        return record.levelno != 11


class SensitiveFormatter(logging.Formatter):
    """
    Base formatter that dynamically removes sensitive information in logs
    by fetching all patterns from the 'sensitive' module at runtime.
    """

    def _redact(self, s: str) -> str:
        # Fetch the rules
        sensitive_dict = sensitive.getSenstiveDict()
        for pattern, replacement in sensitive_dict.items():
            try:
                # Use cached compiled regexes instead of thrashing re._cache
                s = sensitive.compile_pattern(pattern).sub(replacement, s)
            except re.error:
                # DO NOT use sys.stderr here if you are worried about Rich.
                # Instead, modify 's' to include the warning.
                # This ensures Rich prints it safely as part of the log line.
                # Without the pattern: it can be the secret itself.
                s += "\n [LOGGING ERROR: skipped a pattern that hides private values: not a regex]"
        return s

    def _convert(self, s: str) -> str:
        return s

    def _filter(self, s: str) -> str:
        return self._convert(self._redact(s))

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        # The time and place before the message hold nothing private, and a
        # home folder called "media" must not rewrite them
        start = max(line.find(record.message), 0)
        return self._convert(line[:start] + self._redact(line[start:]))


class DiscordFormatter(SensitiveFormatter):
    """
    Formatter that converts rich markup and removes sensitive information
    for safe display in Discord.
    """

    def _convert(self, t: str) -> str:
        # --- Convert Rich-style tags to Discord Markdown ---
        t = re.sub(
            r"\[bold[^\]]*](.*?)\[/bold[^\]]*]", r"**\1**", t, flags=re.IGNORECASE
        )
        t = re.sub(
            r"\[italic[^\]]*](.*?)\[/italic[^\]]*]", r"*\1*", t, flags=re.IGNORECASE
        )
        t = re.sub(
            r"\[underline[^\]]*](.*?)\[/underline[^\]]*]",
            r"__\1__",
            t,
            flags=re.IGNORECASE,
        )
        t = re.sub(
            r"\[strike[^\]]*](.*?)\[/strike[^\]]*]", r"~~\1~~", t, flags=re.IGNORECASE
        )
        t = re.sub(r"\[code[^\]]*](.*?)\[/code[^\]]*]", r"`\1`", t, flags=re.IGNORECASE)

        # --- Cleanup and Final Touches ---
        t = strip_markup(t)  # Handle any lingering markup entities
        t = re.sub(r" +", " ", t)  # Consolidate multiple spaces
        t = re.sub(r"\*\*+", "**", t)  # Fix cases like "****"
        t = re.sub(r"__+", "__", t)
        t = re.sub(r"~~+", "~~", t)
        # Remove escape characters
        t = re.sub(r"\\([\[\]])", r"\1", t)
        return t.strip()


class LogFileFormatter(SensitiveFormatter):
    """
    Formatter that strips all rich markup for clean log files,
    after redacting sensitive information.
    """

    def _convert(self, t: str) -> str:
        return strip_markup(t)
