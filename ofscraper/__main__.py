import os
import sys

import ofscraper.commands.tools as tools
import ofscraper.commands.verbs as verbs
import ofscraper.main.open.load as load
from ofscraper.__version__ import __version__

# Flags whose output is machine-parsed or standalone help/version text:
# never prepend the interactive startup banner for these.
_QUIET_BANNER_FLAGS = frozenset(
    {
        "-h",
        "--help",
        "--help-all",
        "-v",
        "--version",
        "--json",
        "--dry-run-json",
        "--list-paid-creators",
        "--list",
    }
)


_BANNER = r"""
    _______  _______         _______  _______  _______  _______  _______  _______  _______
    (  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
    | (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
    | |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
    | |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
    | |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
    | (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
    (_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/
"""

_banner_printed = False


def _print_startup_banner(args: list[str]) -> None:
    """Print the terminal banner immediately on interactive terminals so users
    see progress right away while config, auth, and the TUI initialize."""
    global _banner_printed
    if not sys.stdout.isatty():
        return
    if any(a.split("=", 1)[0] in _QUIET_BANNER_FLAGS for a in args):
        return
    from rich.console import Console

    Console().print(_BANNER)
    print(f"Starting OF-Scraper {__version__}...", flush=True)
    _banner_printed = True

# the global options that take a value ("Program Options"), which may come
# before a verb or run as they may before any other command
LEADING = ("-cg", "--config", "-r", "--profile", "--site", "--env-files")


def _leading_options(args):
    """the global options given before the verb or run (--profile X,
    --config=X, -cg X, ...), any number of them"""
    i = 0
    while i < len(args):
        name, eq, _value = args[i].partition("=")
        if eq and name.startswith("--") and name in LEADING:
            i += 1
        elif args[i] in LEADING and i + 1 < len(args):
            i += 2
        else:
            break
    return args[:i]


def main(argv=None):
    if os.environ.get("OFSC_BUNDLE_SMOKE") == "1":
        import ofscraper.utils.bundle_smoke as bundle_smoke

        return bundle_smoke.run()
    args = sys.argv[1:] if argv is None else list(argv)
    if args and args[0] in tools.TOOLS:
        return tools.run(args[0], args[1:])
    # ofscraper db <tool>: the db command itself takes no positional
    # arguments, so a tool name right after it can't be one of its values
    if len(args) > 1 and args[0] == "db" and args[1] in tools.DB_TOOLS:
        return tools.run(tools.DB_TOOLS[args[1]], args[2:], prog=f"ofscraper db {args[1]}")
    lead = _leading_options(args)
    verb = args[len(lead)] if len(args) > len(lead) else None
    # only the first word, after the global options, is a verb: in -u live, live is
    # a creator's name
    if verb in verbs.VERBS:
        return verbs.main(verb, args[len(lead) + 1 :], start=load.main, lead=lead)
    if verb == "run":
        import ofscraper.commands.run as run_preset

        rest = args[len(lead) + 1 :]

        def _start_preset():
            _print_startup_banner(args)
            load.main()

        # after the preset's name, with the options for the run
        return run_preset.main([*rest[:1], *lead, *rest[1:]] if rest else [], start=_start_preset)
    _print_startup_banner(args)
    load.main()


if __name__ == "__main__":
    sys.exit(main())
