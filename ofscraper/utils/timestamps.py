"""Parse the ISO timestamps written to status files.

Uses only the standard library so ``ofscraper health`` can import it without
loading the scraper's settings.
"""

from datetime import datetime, timezone


def parse_utc(value):
    """Return an aware UTC datetime, or None for a missing or invalid value.

    A value without an offset is read as UTC.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError:
        # e.g. year 1 at a positive offset: before the first UTC date
        return None
