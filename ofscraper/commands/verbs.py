"""``ofscraper download|live [CREATORS...] [OPTIONS]``: runs named by a verb.

``download a b -mt videos`` is ``--action download -u a -u b -mt videos``,
``live a`` is ``--live-watch -u a``, ``live --once a`` is ``--live -u a`` and
``live --tui a`` is ``live_tui -u a``. Like ``ofscraper run``, the verb's
command line is turned into the usual one and the run starts as usual from
it, so every check of the options still applies.
"""

import re
import sys

import click

USAGE = {
    "download": """usage: ofscraper download [CREATORS...] [OPTIONS]

Downloads from the named creators: the same as
ofscraper --action download -u CREATOR,... [OPTIONS].
OPTIONS are any of ofscraper's own (ofscraper --help lists them).""",
    "live": """usage: ofscraper live [CREATORS...] [--once | --tui] [OPTIONS]

Records the named creators' livestreams (all followed creators when none
are named). It keeps watching, as --live-watch does; --once checks once,
as --live does; --tui opens the live_tui dashboard.
OPTIONS are any of ofscraper's own, or live_tui's with --tui.""",
    "watch": """usage: ofscraper watch [CREATORS...] [--areas posts,messages,live] [--tui] [OPTIONS]

Watches the named creators (or all active creators when none or 'all' are
given) for new posts, new messages, and/or livestreams. Only what's posted or
sent from when it starts (with a 5-minute clock-skew margin) is downloaded, not
older posts and messages.
Use --areas (e.g. posts,messages or live) and -mt/--mediatype (e.g. videos,images)
to control what is watched and downloaded. Pass --tui for the live dashboard.""",
}

VERBS = tuple(USAGE)
USAGE_ERROR = 2


class VerbError(ValueError):
    pass


def _program():
    from ofscraper.utils.args.parse.commands.main import program

    return program


def _live_tui():
    from ofscraper.utils.args.parse.commands.live_tui import live_tui

    return live_tui


def split(command, argv, flags=()):
    """(creators, options, given) for argv: creators are the words that are
    neither an option of command nor an option's value, options are the
    other words in order, and given is {option name: [values]} for
    command's options that take a value. flags are extra flag words that
    command doesn't know; they are left in options."""
    params = {}
    for param in command.params:
        if isinstance(param, click.Option):
            for opt in (*param.opts, *param.secondary_opts):
                params[opt] = param
    creators, options, given = [], [], {}
    words = iter(argv)
    for word in words:
        if word == "--":
            creators.extend(words)
            break
        if not word.startswith("-") or word == "-":
            creators.append(word)
            continue
        options.append(word)
        if word in flags:
            continue
        name, eq, value = word.partition("=")
        param = params.get(word) or (params.get(name) if eq else None)
        if param is None and not word.startswith("--"):
            # click reads an unknown -abc as -a -b -c, and -ovalue as -o value
            param, attached = _short_run(word, params)
            if attached:
                given.setdefault(param.name, []).append(attached)
                continue
        if param is None or param.is_flag or param.count:
            # an unknown word is left for the run to report
            continue
        if eq:
            values = [value]
        else:
            values = [next(words, None) for _ in range(param.nargs)]
            values = [v for v in values if v is not None]
            options.extend(values)
        given.setdefault(param.name, []).extend(values)
    return creators, options, given


def _short_run(word, params):
    """(param, attached value) for a word of one-letter options run together,
    read as click does: flags until one that takes a value, which takes the
    rest of the word, or the next word when nothing is left. (None, "") when
    it ends on flags or a letter that isn't an option."""
    for i, letter in enumerate(word[1:], 2):
        param = params.get(f"-{letter}")
        if param is None:
            return None, ""
        if not (param.is_flag or param.count):
            return param, word[i:]
    return None, ""


def _users(creators):
    return [word for creator in creators for word in ("-u", creator)]


def _download(options_argv):
    creators, options, given = split(_program(), options_argv)
    actions = {a.lower() for v in given.get("actions", []) for a in re.split(r"[,\s]+", v) if a}
    other = sorted(actions - {"download"})
    if other:
        raise VerbError(
            f"--action {','.join(other)} doesn't go with download;"
            f" use ofscraper --action {','.join(other)} instead"
        )
    # an --action download given is kept, and not given twice
    action = [] if actions else ["--action", "download"]
    return [*action, *_users(creators), *options]


# live_tui has no --live-watch: it watches unless it's told to check once
_NOT_LIVE_TUI = {"--tui", "--live-watch"}


def _live(options_argv):
    flags = {"--once", "--tui"}
    if "--tui" in split(_program(), options_argv, flags)[1]:
        # live_tui's own --once (also --live) checks once
        creators, options, _given = split(_live_tui(), options_argv, {"--tui"})
        if "--live-watch" in options and ("--once" in options or "--live" in options):
            raise VerbError("--once / --live doesn't go with --live-watch")
        return ["live_tui", *_users(creators), *(o for o in options if o not in _NOT_LIVE_TUI)]
    creators, options, _given = split(_program(), options_argv, flags)
    once = "--once" in options
    options = [o for o in options if o not in flags]
    if once and "--live-watch" in options:
        raise VerbError("--once doesn't go with --live-watch")
    if "--live" in options or "--live-watch" in options:
        mode = []
    else:
        mode = ["--live" if once else "--live-watch"]
    return [*mode, *_users(creators), *options]


def _watch(options_argv):
    extra_flags = {"--tui", "--once"}
    # Accept --areas as a short alias for --watch-areas
    normalized = []
    words = iter(options_argv)
    for word in words:
        if word == "--":
            # creators only from here
            normalized.extend([word, *words])
        elif word == "--areas":
            normalized.append("--watch-areas")
        elif word.startswith("--areas="):
            normalized.append("--watch-areas=" + word.split("=", 1)[1])
        else:
            normalized.append(word)
    pre_options = split(_program(), normalized, extra_flags)[1]
    if "--once" in pre_options or "--live" in pre_options:
        raise VerbError("--once / --live doesn't go with watch; use ofscraper live --once instead")
    use_tui = "--tui" in pre_options
    cmd = _live_tui() if use_tui else _program()
    creators, options, given = split(cmd, normalized, extra_flags)
    options = [o for o in options if o not in extra_flags | (_NOT_LIVE_TUI if use_tui else set())]
    actions = {a.lower() for v in given.get("actions", []) for a in re.split(r"[,\s]+", v) if a}
    other_actions = sorted(actions - {"download"})
    if other_actions:
        raise VerbError(f"--action {','.join(other_actions)} doesn't go with watch")
    raw_areas = given.get("watch_areas") or []
    areas = {
        part.strip().lower()
        for val in raw_areas
        for part in re.split(r"[,\s]+", val)
        if part.strip()
    }
    if not areas:
        areas = {"posts", "messages", "live"}
        options = ["--watch-areas", "posts,messages,live", *options]
    given_users = [
        part.strip()
        for val in given.get("usernames", [])
        for part in re.split(r"[,\s]+", val)
        if part.strip()
    ]
    explicit_users = [*creators, *given_users]
    want_all = (not explicit_users) or any(c.strip().lower() in {"all", "*"} for c in explicit_users)
    dl_targets = []
    if not given.get("download_new") and ({"posts", "messages", "timeline"} & areas):
        if want_all:
            dl_targets = ["--download-new", "all"]
        else:
            dl_targets = ["--download-new", ",".join(explicit_users)]
    user_flags = []
    if want_all:
        if not any(u.lower() in {"all", "*"} for u in given_users):
            user_flags = ["-u", "ALL"]
    elif creators:
        user_flags = _users(creators)
    if use_tui:
        return ["live_tui", *user_flags, *dl_targets, *options]
    mode = [] if "--live-watch" in options else ["--live-watch"]
    return [*mode, *user_flags, *dl_targets, *options]


def command_line(verb, argv):
    """the usual command line for ``ofscraper VERB ARGV``. Raises VerbError
    for options that contradict the verb."""
    return {"download": _download, "live": _live, "watch": _watch}[verb](list(argv))


def main(verb, argv, start, lead=()):
    """``ofscraper [LEAD] VERB ARGV``; lead is the global options given before the
    verb. start() runs the scraper from sys.argv. Returns an exit code, or
    what start returns."""
    argv = list(argv)
    if "-h" in argv or "--help" in argv:
        print(USAGE[verb])
        return 0
    try:
        resolved = [*lead, *command_line(verb, argv)]
    except VerbError as e:
        print(f"ofscraper {verb}: {e}", file=sys.stderr)
        return USAGE_ERROR
    saved = sys.argv
    # the run, and the processes it starts, read their options from sys.argv
    sys.argv = [saved[0], *resolved]
    try:
        return start()
    finally:
        sys.argv = saved
