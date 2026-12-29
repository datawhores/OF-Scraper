import sys

import ofscraper.commands.tools as tools
import ofscraper.commands.verbs as verbs
import ofscraper.main.open.load as load


def _leading_config(args):
    """a --config given before run (--config X, --config=X, -cg X)"""
    if args and args[0].startswith("--config="):
        return args[:1]
    if len(args) > 1 and args[0] in ("--config", "-cg"):
        return args[:2]
    return []


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args and args[0] in tools.TOOLS:
        return tools.run(args[0], args[1:])
    # ofscraper db <tool>: the db command itself takes no positional
    # arguments, so a tool name right after it can't be one of its values
    if len(args) > 1 and args[0] == "db" and args[1] in tools.DB_TOOLS:
        return tools.run(tools.DB_TOOLS[args[1]], args[2:], prog=f"ofscraper db {args[1]}")
    lead = _leading_config(args)
    verb = args[len(lead)] if len(args) > len(lead) else None
    # only the first word, after a --config, is a verb: in -u live, live is
    # a creator's name
    if verb in verbs.VERBS:
        return verbs.main(verb, args[len(lead) + 1 :], start=load.main, lead=lead)
    if verb == "run":
        import ofscraper.commands.run as run_preset

        rest = args[len(lead) + 1 :]
        # after the preset's name, with the options for the run
        return run_preset.main([*rest[:1], *lead, *rest[1:]] if rest else [], start=load.main)
    load.main()


if __name__ == "__main__":
    sys.exit(main())
