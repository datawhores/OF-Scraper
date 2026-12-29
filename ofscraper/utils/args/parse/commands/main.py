import copy

import cloup as click
from click import UsageError
from cloup.formatting import HelpSection, ensure_is_cloup_formatter

import ofscraper.commands.tools as tools
import ofscraper.utils.args.parse.arguments.utils.retry as retry_helper
from ofscraper.utils.args.parse.group_bundles.advanced_common import main_advanced_args
from ofscraper.utils.args.parse.group_bundles.main import main_program_args

# the options plain --help shows; --help-all shows every option
EVERYDAY_OPTIONS = frozenset(
    {
        "actions",
        "usernames",
        "posts",
        "mediatypes",
        "date",
        "size",
        "site",
        "profile",
        "config",
        "dry_run",
        "daemon",
        "live",
        "live_watch",
        "nfo",
        "block_ads",
        "config_set",
        "log_level",
        "output_level",
        "no_rich",
        "version",
        "help_all",
    }
)
_HELP_ALL = "ofscraper.help_all"

# the commands plain --help lists, with the short forms and presets among
# them; --help-all lists the commands and the offline tools in full
EVERYDAY_COMMANDS = (
    ("download [CREATORS...]", "Download media from creators (all if omitted)"),
    ("live [CREATORS...]", "Watch and record livestreams (--once, --tui)"),
    ("run NAME | --list", "Run a saved preset from config.json"),
    ("manual [URLS...]", "Download specific post, message, or story URLs/IDs"),
    ("check AREA", "Browse a media table: posts, messages, stories, paid"),
    ("db [TOOL]", "Query local databases ('db --help' lists tools)"),
    ("metadata", "Update stored metadata or database entries"),
    ("doctor", "Check config, auth, ffmpeg, keys, and folders"),
    ("health", "Check status of a running daemon"),
)

QUICK_START_EXAMPLES = (
    "ofscraper download alice bob --posts timeline --media-type videos",
    "ofscraper download alice --date 2026-01-01.. --size 10mb..",
    "ofscraper live alice --tui",
    "ofscraper run daily --dry-run",
)

# Plain --help groups everyday options by user intent instead of internal
# option-group layout, with concise one-line summaries and readable metavars.
# --help-all keeps the full option groups, detailed text, and legacy aliases.
SHORT_OPTION_SECTIONS = (
    ("What to scrape", ("usernames", "actions", "posts", "mediatypes", "date", "size", "block_ads", "nfo")),
    ("How to run", ("dry_run", "daemon", "live", "live_watch")),
    ("Setup & output", ("site", "profile", "config", "config_set", "output_level", "log_level", "no_rich")),
    ("Help & info", ("version", "help_all", "help")),
)

SHORT_OPTION_COPY = {
    "usernames": ("NAMES", "Creators to include (comma-separated, or ALL)"),
    "actions": ("ACTION", "Batch action: download, like, or unlike"),
    "posts": ("AREA", "Post areas to scan (e.g. timeline, messages, all)"),
    "mediatypes": ("TYPE", "Media types to keep: videos, audios, images"),
    "date": ("MIN..MAX", "Post date range (e.g. 2026-01-01..2026-01-31)"),
    "size": ("MIN..MAX", "File size range (e.g. 10mb..1gb; 0 = no limit)"),
    "block_ads": (None, "Skip promotional posts and ad-network spam"),
    "nfo": (None, "Write Jellyfin/Kodi/Emby .nfo files for videos"),
    "dry_run": (None, "Preview what would download without saving files"),
    "daemon": ("MINUTES", "Repeat on a schedule every N minutes"),
    "live": (None, "Record currently live creators once, then continue"),
    "live_watch": (None, "Keep watching and recording livestreams"),
    "site": ("SITE", "Site for this run: onlyfans or fansly"),
    "profile": ("NAME", "Profile to use (defaults to config.json)"),
    "config": ("PATH", "Path to a config file or folder"),
    "config_set": ("KEY=VAL", "Override a config.json setting for this run"),
    "output_level": ("LEVEL", "Console verbosity: prompt, low, normal, debug"),
    "log_level": ("LEVEL", "Log file verbosity: off, low, normal, debug, trace"),
    "no_rich": (None, "Disable the live terminal UI"),
    "version": (None, "Show version and exit"),
    "help_all": (None, "Show every option, legacy alias, and offline tool"),
}

ALL_EPILOG = (
    tools.help_section()
    + "\n\n\b\nShort forms (creators named without -u):\n"
    "  ofscraper download [CREATORS...] [OPTIONS]   --action download -u CREATORS\n"
    "  ofscraper live [CREATORS...] [--once|--tui]  --live-watch, --live or live_tui\n"
    "  ofscraper manual [URLS...] [OPTIONS]         manual -u URLS"
    + "\n\n\b\nPresets (\"presets\" in config.json):\n"
    "  ofscraper run NAME [OPTIONS]   Run with a preset's options; OPTIONS win\n"
    "  ofscraper run --list           List the presets"
)


def _short_option(option):
    """The option as plain --help shows it: its first short and first canonical
    long flag, plus a concise metavar and one-line summary when defined."""
    shorts = [o for o in option.opts if not o.startswith("--")]
    longs = [o for o in option.opts if o.startswith("--")]
    trimmed = copy.copy(option)
    trimmed.opts = [*shorts[:1], *longs[:1]] or option.opts[:1]
    if option.name in SHORT_OPTION_COPY:
        metavar, summary = SHORT_OPTION_COPY[option.name]
        if metavar is not None:
            trimmed.metavar = metavar
        trimmed.help = summary
    return trimmed


class TieredHelpGroup(click.Group):
    """A group whose --help is concise and user-first (examples, commands, and
    everyday options grouped by intent); --help-all lists every option, legacy
    alias, and offline tool. Parsing is the same either way."""

    def format_help(self, ctx, formatter):
        if ctx.meta.get(_HELP_ALL):
            return super().format_help(ctx, formatter)
        self.format_usage(ctx, formatter)
        self.format_help_text(ctx, formatter)
        self.format_examples(ctx, formatter)
        self.format_commands(ctx, formatter)
        self.format_params(ctx, formatter)
        self.format_epilog(ctx, formatter)

    def format_help_text(self, ctx, formatter):
        if ctx.meta.get(_HELP_ALL):
            return super().format_help_text(ctx, formatter)
        formatter.write_paragraph()
        with formatter.indentation():
            formatter.write_text("Download, organize, and archive media from OnlyFans and Fansly.")
            formatter.write_text("Run with no arguments to open the interactive menu.")

    def format_examples(self, ctx, formatter):
        with formatter.section("Quick start"):
            for example in QUICK_START_EXAMPLES:
                formatter.write_text(example)

    def format_params(self, ctx, formatter):
        if ctx.meta.get(_HELP_ALL):
            return super().format_params(ctx, formatter)
        formatter = ensure_is_cloup_formatter(formatter)
        help_option = self.get_help_option(ctx)
        by_name = {
            ("help" if option is help_option else option.name): option
            for group in [*self.option_groups, self.get_default_option_group(ctx)]
            if not group.hidden
            for option in group.options
            if option.name in EVERYDAY_OPTIONS or option is help_option
        }
        placed = {name for _title, names in SHORT_OPTION_SECTIONS for name in names}
        extras = [name for name in by_name if name not in placed]

        sections = []
        for title, names in SHORT_OPTION_SECTIONS:
            group_names = (*names, *extras) if title == "Setup & output" else names
            records = [
                record
                for name in group_names
                if (option := by_name.get(name)) is not None
                and (record := _short_option(option).get_help_record(ctx))
            ]
            if records:
                sections.append(HelpSection(heading=title, definitions=records))
        formatter.write_many_sections(sections, aligned=self.must_align_option_groups(ctx))

    def format_commands(self, ctx, formatter):
        if ctx.meta.get(_HELP_ALL):
            return super().format_commands(ctx, formatter)
        with formatter.section("Commands"):
            formatter.write_dl(list(EVERYDAY_COMMANDS))

    def format_epilog(self, ctx, formatter):
        if ctx.meta.get(_HELP_ALL):
            return super().format_epilog(ctx, formatter)
        with formatter.section("More help"):
            formatter.write_text("Run 'ofscraper <command> --help' for command-specific options.")
            formatter.write_text("Run 'ofscraper --help-all' for every option, legacy alias, and db tool.")


def _show_all_help(ctx, _param, value):
    if not value or ctx.resilient_parsing:
        return
    ctx.meta[_HELP_ALL] = True
    click.echo(ctx.get_help(), color=ctx.color)
    ctx.exit()


@click.group(
    cls=TieredHelpGroup,
    help="OF-Scraper Options",
    epilog=ALL_EPILOG,
    context_settings=dict(help_option_names=["-h", "--help"]),
    invoke_without_command=True,
    show_constraints=True,
)
@main_program_args
@main_advanced_args
@click.option(
    "--help-all",
    is_flag=True,
    expose_value=False,
    is_eager=True,
    callback=_show_all_help,
    help="Show every option and exit.",
)
@click.pass_context
def program(ctx, *args, **kwargs):
    # a subcommand's own options replace these, so the migration would be
    # dropped without a word
    if ctx.invoked_subcommand and kwargs.get("migrate_sqlite_to_postgres"):
        raise UsageError(
            f"--migrate-sqlite-to-postgres can't be used with '{ctx.invoked_subcommand}'. "
            "Run it on its own: ofscraper --migrate-sqlite-to-postgres PATH"
        )
    ctx = retry_helper.retry_modifiy(ctx)
    from ofscraper.commands.scraper.multi_profile import validate_multi_profile_args

    error = validate_multi_profile_args(ctx.params)
    if error:
        raise UsageError(error, ctx=ctx)
    return ctx.params, ctx.info_name
