"""Tests for running offline tools as ``ofscraper <tool>``."""

import json
import os
import pathlib
import subprocess
import sys

import click
import pytest

import ofscraper.__main__ as entrypoint
import ofscraper.commands.run as run_cmd
import ofscraper.commands.tools as tools
import ofscraper.utils.args.parse.commands.main as main_cmd

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("tool_name", sorted(tools.TOOLS))
def test_every_tool_in_table_imports(tool_name):
    loader, summary = tools.TOOLS[tool_name]
    assert summary
    fn = loader()
    assert callable(fn)


@pytest.mark.parametrize("tool_name", sorted(tools.TOOLS))
def test_tool_name_routes_to_module_main_with_remaining_args(monkeypatch, tool_name):
    received = {}
    load_called = False

    def fake_main(argv=None):
        received["argv"] = argv
        received["prog"] = sys.argv[0]
        return 7

    def fake_load():
        nonlocal load_called
        load_called = True

    monkeypatch.setitem(tools.TOOLS, tool_name, (lambda: fake_main, "summary"))
    monkeypatch.setattr(entrypoint.load, "main", fake_load)

    saved_argv = list(sys.argv)
    code = entrypoint.main([tool_name, "--flag", "value"])
    assert code == 7
    assert received == {"argv": ["--flag", "value"], "prog": f"ofscraper {tool_name}"}
    assert not load_called
    assert sys.argv == saved_argv


def _record_tool(monkeypatch, tool_name, received):
    def fake_main(argv=None):
        received.append({"tool": tool_name, "argv": argv, "prog": sys.argv[0]})
        return 7

    monkeypatch.setitem(tools.TOOLS, tool_name, (lambda: fake_main, "summary"))


@pytest.mark.parametrize("short_name", sorted(tools.DB_TOOLS))
def test_db_tool_runs_the_same_tool_as_its_old_name(monkeypatch, short_name):
    received = []
    load_called = []
    for name in tools.TOOLS:
        _record_tool(monkeypatch, name, received)
    monkeypatch.setattr(entrypoint.load, "main", lambda: load_called.append(True))

    saved_argv = list(sys.argv)
    old_name = tools.DB_TOOLS[short_name]
    assert entrypoint.main(["db", short_name, "--flag", "value"]) == 7
    assert entrypoint.main([old_name, "--flag", "value"]) == 7

    new, old = received
    assert new == {"tool": old_name, "argv": ["--flag", "value"], "prog": f"ofscraper db {short_name}"}
    assert old == {"tool": old_name, "argv": ["--flag", "value"], "prog": f"ofscraper {old_name}"}
    assert load_called == []
    assert sys.argv == saved_argv


@pytest.mark.parametrize(
    "argv",
    [["db", short] for short in sorted(tools.DB_TOOLS)] + [[old] for old in sorted(tools.DB_TOOLS.values())],
    ids=" ".join,
)
def test_usage_line_names_the_command_as_typed(monkeypatch, capsys, argv):
    monkeypatch.setattr(entrypoint.load, "main", lambda: pytest.fail("normal startup ran"))
    with pytest.raises(SystemExit) as exc:
        entrypoint.main([*argv, "--help"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith(f"usage: ofscraper {' '.join(argv)} ")


@pytest.mark.parametrize(
    "module, usage",
    [("verify", "ofscraper verify"), ("rename_to_format", "ofscraper rename_to_format")],
)
def test_usage_line_run_as_a_module_keeps_the_old_name(monkeypatch, capsys, module, usage):
    main = tools.TOOLS[module][0]()
    monkeypatch.setattr(sys, "argv", [f"{module}.py"])
    with pytest.raises(SystemExit):
        main(["--help"])
    assert capsys.readouterr().out.startswith(f"usage: {usage} ")


def test_db_tools_cover_every_offline_tool_but_the_setup_checks():
    assert set(tools.DB_TOOLS.values()) == set(tools.TOOLS) - {"doctor", "health"}


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--help"],
        ["db"],
        ["db", "--help"],
        # an option value that happens to be a tool name is still the db query
        ["db", "-u", "verify"],
        ["db", "--username", "move", "--export", "verify"],
        ["--profile", "x", "stash_sync"],
        ["--profile", "x", "db", "verify"],
        # only the short names live under db
        ["db", "move_creator_files"],
        ["db", "doctor"],
        # a --config before something that isn't run is a normal start
        ["--config", "x"],
        ["--config", "x", "-u", "run"],
    ],
)
def test_non_tool_first_arg_reaches_load_main(monkeypatch, argv):
    called = []
    received = []
    for name in tools.TOOLS:
        _record_tool(monkeypatch, name, received)
    monkeypatch.setattr(entrypoint.load, "main", lambda: called.append(True))
    result = entrypoint.main(argv)
    assert result is None
    assert called == [True]
    assert received == []


@pytest.mark.slow
@pytest.mark.parametrize("tool_name", sorted(tools.TOOLS) + [f"db {name}" for name in sorted(tools.DB_TOOLS)])
def test_tool_help_in_empty_home_creates_nothing(tmp_path, tool_name):
    empty_home = tmp_path / "home"
    empty_home.mkdir()
    env = {
        **os.environ,
        "HOME": str(empty_home),
        "USERPROFILE": str(empty_home),
        "PYTHONPATH": str(ROOT),
        # unreachable PostgreSQL URL: normal startup would try to connect and fail
        "OFSC_DATABASE_URL": "postgresql://user:pass@127.0.0.1:1/nonexistent",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "ofscraper", *tool_name.split(), "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert f"usage: ofscraper {tool_name}" in proc.stdout
    assert list(empty_home.iterdir()) == []


def test_main_help_lists_offline_tools():
    assert main_cmd.program.epilog is not None
    assert "ofscraper db <tool>" in main_cmd.program.epilog
    for name in [*tools.DB_TOOLS, "doctor", "health"]:
        assert name in main_cmd.program.epilog


# --- ofscraper run <preset> -------------------------------------------------

DAILY = {
    "actions": ["download"],
    "posts": ["timeline", "messages"],
    "mediatype": ["videos", "images"],
    "block_ads": True,
    "nfo": True,
    "mass_msg": True,
}


def write_presets(tmp_path, presets):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"presets": presets}), encoding="utf-8")
    return path


def run_preset(monkeypatch, argv, before=()):
    """ofscraper run ARGV; the normal start is replaced by a parse of the
    command line it is given, as the start makes it"""
    seen = {}

    def fake_load():
        seen["argv"] = list(sys.argv[1:])
        params, _name = main_cmd.program(
            standalone_mode=False, prog_name="OF-Scraper", args=sys.argv[1:]
        )
        seen["params"] = params

    monkeypatch.setattr(entrypoint.load, "main", fake_load)
    saved_argv = list(sys.argv)
    code = entrypoint.main([*before, "run", *argv])
    assert sys.argv == saved_argv
    return code, seen


def test_run_preset_gives_the_run_its_options(monkeypatch, tmp_path):
    config = write_presets(tmp_path, {"daily": DAILY})

    code, seen = run_preset(monkeypatch, ["daily", "--config", str(config), "-u", "a_creator"])

    assert code is None
    params = seen["params"]
    assert params["actions"] == ["download"]
    assert sorted(params["posts"]) == ["Messages", "Timeline"]
    assert sorted(params["mediatypes"]) == ["Images", "Videos"]
    assert params["block_ads"] is True
    assert params["nfo"] is True
    assert params["mass_msg"] is True
    assert params["usernames"] == ["a_creator"]
    assert params["config"] == str(config)


def test_run_options_after_the_preset_win(monkeypatch, tmp_path):
    config = write_presets(tmp_path, {"daily": DAILY})

    _code, seen = run_preset(
        monkeypatch,
        ["daily", "--config", str(config), "-o", "archived", "--mass-skip", "--dry-run"],
    )

    params = seen["params"]
    assert params["posts"] == ["Archived"]
    assert params["mass_msg"] is False
    assert params["dry_run"] is True
    assert sorted(params["mediatypes"]) == ["Images", "Videos"]


def test_run_set_beats_the_preset_for_the_same_setting(monkeypatch, tmp_path):
    preset = {
        "space_replacer": "-",
        "text_type": "word",
        "set": ["download_options.nfo=false", "file_options.date=YYYY"],
    }
    config = write_presets(tmp_path, {"daily": preset})

    _code, seen = run_preset(
        monkeypatch,
        ["daily", "--config", str(config), "--set", "file_options.space_replacer=_",
         "--set", "download_options.nfo=true"],
    )

    params = seen["params"]
    # the preset's --space-replacer gives way to the --set of its key
    assert params["space_replacer"] is None
    assert params["text_type"] == "word"
    # the preset's --set values come first, so a later one for a key wins
    assert params["config_set"] == [
        ("download_options.nfo", False),
        ("file_options.date", "YYYY"),
        ("file_options.space_replacer", "_"),
        ("download_options.nfo", True),
    ]


@pytest.mark.parametrize(
    ("key", "kept", "dropped"),
    [
        ("content_filter_options.file_size_max", "size_min", "size_max"),
        ("content_filter_options.file_size_min", "size_max", "size_min"),
    ],
)
def test_run_set_replaces_one_end_of_a_preset_range_and_keeps_the_other(monkeypatch, tmp_path, key, kept, dropped):
    config = write_presets(tmp_path, {"daily": {"size": "10MB..500MB"}})
    _code, alone = run_preset(monkeypatch, ["daily", "--config", str(config)])

    _code, seen = run_preset(monkeypatch, ["daily", "--config", str(config), "--set", f"{key}=1GB"])

    params = seen["params"]
    # the --set value is used for its end, not the preset's
    assert params[dropped] is None
    # the preset's other end still applies
    assert params[kept] == alone["params"][kept]


def test_every_config_mirror_names_an_option():
    import ofscraper.utils.config.overrides as overrides

    names = {p.name for p in main_cmd.program.params}
    known = overrides.defaults()
    for path, mirrored in overrides.MIRRORS.items():
        assert path in known, path
        assert set(mirrored) <= names, path


def test_run_unknown_preset_names_the_ones_there_are(monkeypatch, tmp_path, capsys):
    config = write_presets(tmp_path, {"daily": DAILY, "weekly": {"nfo": True}})

    code, seen = run_preset(monkeypatch, ["dialy", "--config", str(config)])

    assert code == 2
    assert seen == {}
    err = capsys.readouterr().err
    assert "dialy" in err and "daily" in err and "weekly" in err


def test_run_unknown_key_in_a_preset_is_named(monkeypatch, tmp_path, capsys):
    config = write_presets(tmp_path, {"daily": {"posts": ["timeline"], "post_areas": ["x"]}})

    code, seen = run_preset(monkeypatch, ["daily", "--config", str(config)])

    assert code == 2
    assert seen == {}
    err = capsys.readouterr().err
    assert "post_areas" in err and "daily" in err


def test_run_list_prints_the_presets(monkeypatch, tmp_path, capsys):
    config = write_presets(tmp_path, {"daily": DAILY, "weekly": {"nfo": True}})

    code, seen = run_preset(monkeypatch, ["--list", "--config", str(config)])

    assert code == 0
    assert seen == {}
    out = capsys.readouterr().out
    assert "daily" in out and "weekly" in out and "--block-ads" in out


def test_run_config_in_a_preset_is_refused_and_profile_is_not(monkeypatch, tmp_path, capsys):
    other = tmp_path / "other.json"
    config = write_presets(
        tmp_path, {"elsewhere": {"config": str(other)}, "second": {"profile": "second_profile"}}
    )

    code, seen = run_preset(monkeypatch, ["elsewhere", "--config", str(config)])

    assert code == 2
    assert seen == {}
    err = capsys.readouterr().err
    assert '"config" can\'t be set in a preset' in err and "--config on the command line" in err

    code, seen = run_preset(monkeypatch, ["second", "--config", str(config)])
    assert code is None
    assert seen["params"]["profile"] == "second_profile"


@pytest.mark.parametrize("presets", [{}, None], ids=["empty", "missing"])
def test_run_empty_presets_act_as_missing_ones(monkeypatch, tmp_path, capsys, presets):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({} if presets is None else {"presets": presets}), encoding="utf-8")
    monkeypatch.setenv("OFSC_PRESETS", '{"daily": {"nfo": true}}')

    assert run_preset(monkeypatch, ["--list", "--config", str(path)]) == (0, {})
    assert capsys.readouterr().out.startswith("No presets.")

    assert run_preset(monkeypatch, ["daily", "--config", str(path)]) == (2, {})
    assert 'no preset named "daily" in config.json (presets: none)' in capsys.readouterr().err


class RangeOption(click.Option):
    """a range option such as --size, which fills a pair of options"""

    def __init__(self, *args, fills=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fills = fills


def range_program():
    return click.Command(
        "OF-Scraper",
        params=[
            click.Option(["--size-min", "size_min"]),
            click.Option(["--size-max", "size_max"]),
            RangeOption(["--size", "size"], fills=("size_min", "size_max")),
            click.Option(["--nfo", "nfo"], is_flag=True),
        ],
    )


@pytest.mark.parametrize(
    ("preset", "extra", "expected"),
    [
        ({"size_min": "10MB", "nfo": True}, ["--size", "50MB..1GB"], ["--nfo", "--size", "50MB..1GB"]),
        ({"size": "50MB..1GB", "nfo": True}, ["--size-min", "10MB"], ["--nfo", "--size-min", "10MB"]),
        ({"size_max": "1GB"}, ["--size-min", "10MB"], ["--size-min", "10MB"]),
    ],
    ids=["preset pair, range given", "preset range, pair given", "one of the pair given"],
)
def test_run_a_range_and_the_pair_it_fills_replace_each_other(monkeypatch, preset, extra, expected):
    monkeypatch.setattr(run_cmd, "_program", range_program)

    assert run_cmd.resolve("daily", {"daily": preset}, extra) == expected


@pytest.mark.parametrize(
    ("preset", "extra", "expected"),
    [
        ({"size_min": "10MB"}, ["--size", "50MB..1GB"], (50_000_000, 1_000_000_000)),
        ({"size": "1MB..2MB"}, ["--size-min", "5MB"], (5_000_000, None)),
    ],
    ids=["preset pair, range given", "preset range, pair given"],
)
def test_run_a_range_replaces_the_preset_on_the_real_program(preset, extra, expected):
    # the real --size range and the preset's size_min don't clash: the
    # options after the preset's name win
    from ofscraper.utils.args.parse.commands.main import program

    argv = run_cmd.resolve("daily", {"daily": {"actions": ["download"], **preset}}, extra)
    ctx = program.make_context("OF-Scraper", argv)
    assert (ctx.params["size_min"], ctx.params["size_max"]) == expected
    assert ctx.params["actions"] == ["download"]


def test_run_preset_keys_may_use_dashes(monkeypatch, tmp_path):
    config = write_presets(tmp_path, {"daily": {"block-ads": True, "mass-msg": False}})

    code, seen = run_preset(monkeypatch, ["daily", "--config", str(config)])

    assert code is None
    assert seen["params"]["block_ads"] is True
    assert seen["params"]["mass_msg"] is False


def test_run_turns_off_a_flag_config_json_turns_on(monkeypatch, tmp_path, capsys):
    config = write_presets(tmp_path, {"daily": {"nfo": False, "block_ads": False, "mass_msg": False}})

    code, seen = run_preset(monkeypatch, ["daily", "--config", str(config)])

    assert code is None
    # false gives --no-nfo and --no-block-ads, which beat config.json
    assert seen["params"]["nfo"] is False and seen["params"]["block_ads"] is False
    assert "--no-nfo" in seen["argv"] and "--no-block-ads" in seen["argv"]
    assert "warning" not in capsys.readouterr().err


def test_run_accepts_secondary_flag_names_in_presets(monkeypatch, tmp_path):
    config = write_presets(tmp_path, {"daily": {"truncate": True, "no-nfo": True}})

    code, seen = run_preset(monkeypatch, ["daily", "--config", str(config)])

    assert code is None
    assert seen["params"]["original"] is False
    assert seen["params"]["nfo"] is False
    assert "--truncate" in seen["argv"] and "--no-nfo" in seen["argv"]

    # CLI flag overrides the preset's secondary flag key
    code, seen = run_preset(monkeypatch, ["daily", "--config", str(config), "--original"])
    assert code is None
    assert seen["params"]["original"] is True
    assert "--truncate" not in seen["argv"]


def test_run_still_warns_about_remaining_one_way_config_flags(monkeypatch, tmp_path, capsys):
    config = write_presets(tmp_path, {"daily": {"no_auto_resume": False, "dry_run": False}})

    code, _ = run_preset(monkeypatch, ["daily", "--config", str(config)])

    assert code is None
    err = capsys.readouterr().err
    assert '"no_auto_resume": false can\'t turn this flag off' in err
    assert "dry_run" not in err

    assert run_preset(monkeypatch, ["--list", "--config", str(config)])[0] == 0
    assert 'warning: preset "daily": "no_auto_resume": false can\'t turn this flag off' in capsys.readouterr().out


@pytest.mark.parametrize(
    "lead",
    [["--config", "{path}"], ["--config={path}"], ["-cg", "{path}"], ["-r", "alt", "--config", "{path}"]],
    ids=["--config X", "--config=X", "-cg X", "-r alt --config X"],
)
def test_run_reads_a_config_given_before_run(monkeypatch, tmp_path, lead):
    config = write_presets(tmp_path, {"daily": DAILY})
    lead = [word.replace("{path}", str(config)) for word in lead]

    code, seen = run_preset(monkeypatch, ["daily", "-u", "a_creator"], before=lead)

    assert code is None
    assert seen["params"]["config"] == str(config)
    assert seen["params"]["nfo"] is True
    assert seen["params"]["usernames"] == ["a_creator"]


def test_the_options_before_a_verb_are_the_global_ones_that_take_a_value():
    from ofscraper.utils.args.parse.commands.main import program

    global_options = {
        flag
        for param in program.params
        if getattr(getattr(param, "group", None), "title", None) == "Program Options" and not param.is_flag
        for flag in param.opts
    }
    assert set(entrypoint.LEADING) == global_options

# --- ofscraper download / live / manual [NAMES...] ----------------------------


def _comparable(value):
    # list options are read through a set, so their order varies
    if isinstance(value, list) and all(isinstance(i, str) for i in value):
        return sorted(value)
    # a default date such as --before's is the time of the parse
    if hasattr(value, "shift"):
        return value.date()
    return value


def _same_order(params):
    return {k: _comparable(v) for k, v in params.items()}


def parse_as_started(argv):
    """(params, command name) of the run ofscraper ARGV starts; None when
    no run starts. The start is replaced by a parse of the command line it
    is given, as the start makes it."""
    import ofscraper.utils.args.main  # noqa: F401  registers the commands

    seen = []

    def fake_load():
        params, name = main_cmd.program(standalone_mode=False, prog_name="OF-Scraper", args=sys.argv[1:])
        seen.append((_same_order(params), name))

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(entrypoint.load, "main", fake_load)
        # as typed: the normal start reads sys.argv
        mp.setattr(sys, "argv", ["ofscraper", *argv])
        code = entrypoint.main()
        assert sys.argv == ["ofscraper", *argv]
    assert code is None or not seen
    return seen[0] if seen else code


@pytest.mark.parametrize(
    ("new", "old"),
    [
        ("download a_creator b_creator -mt videos", "--action download -u a_creator,b_creator -mt videos"),
        ("download -mt videos a_creator -o messages b_creator", "--action download -u a_creator,b_creator -mt videos -o messages"),
        ("download a_creator -u b_creator", "--action download -u a_creator,b_creator"),
        ("download a_creator --action download", "--action download -u a_creator"),
        ("download", "--action download"),
        ("download -- a_creator", "--action download -u a_creator"),
        # one-letter options run together or with the value attached, as click reads them
        ("download a_creator -eo timeline", "--action download -u a_creator -e -o timeline"),
        ("download a_creator -otimeline b_creator", "--action download -u a_creator,b_creator -o timeline"),
        ("--config x.json download a_creator", "--config x.json --action download -u a_creator"),
        # every global option before the verb, not only --config
        ("--profile alt download a_creator", "--profile alt --action download -u a_creator"),
        ("--site fansly -r alt live a_creator", "--site fansly -r alt --live-watch -u a_creator"),
        ("-r alt --config=x.json download a_creator", "-r alt --config x.json --action download -u a_creator"),
        ("download a_creator --config=x.json", "--config x.json --action download -u a_creator"),
        ("live a_creator", "--live-watch -u a_creator"),
        ("live", "--live-watch"),
        ("live --once a_creator", "--live -u a_creator"),
        ("live a_creator --live-interval 30 b_creator", "--live-watch --live-interval 30 -u a_creator,b_creator"),
        ("live --tui a_creator", "live_tui -u a_creator"),
        ("live a_creator --tui --once", "live_tui --once -u a_creator"),
        ("-cg x.json live --tui a_creator", "-cg x.json live_tui -u a_creator"),
        ("manual https://onlyfans.com/1/a_creator 2", "manual -u https://onlyfans.com/1/a_creator,2"),
        ("manual 1 -u 2", "manual -u 1,2"),
    ],
)
def test_verb_parses_as_the_long_form(new, old):
    started = parse_as_started(new.split())
    assert started == parse_as_started(old.split())
    assert isinstance(started, tuple)


@pytest.mark.parametrize(
    "argv",
    [
        "-u download",
        "-u live",
        "-u live --action download",
        "--config x.json -u live",
        "-u run",
        "-u manual",
    ],
)
def test_a_creator_named_like_a_verb_is_a_normal_run(argv):
    params, name = parse_as_started(argv.split())
    assert name == "OF-Scraper"
    assert params["usernames"] == [argv.split()[argv.split().index("-u") + 1]]
    assert params["live_watch"] is False


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        ("download a_creator --action like", "--action like doesn't go with download"),
        ("download a_creator -a download,unlike", "--action unlike doesn't go with download"),
        ("download a_creator -alike", "--action like doesn't go with download"),
        ("download a_creator -ealike", "--action like doesn't go with download"),
        ("live --once --live-watch a_creator", "--once doesn't go with --live-watch"),
    ],
)
def test_verb_refuses_options_that_contradict_it(capsys, argv, error):
    assert parse_as_started(argv.split()) == 2
    assert error in capsys.readouterr().err


@pytest.mark.parametrize("verb", ["download", "live"])
def test_verb_help_prints_its_usage_without_starting(capsys, verb):
    assert parse_as_started([verb, "a_creator", "--help"]) == 0
    assert capsys.readouterr().out.startswith(f"usage: ofscraper {verb} [CREATORS...]")


def test_manual_still_needs_a_url():
    with pytest.raises(click.UsageError):
        parse_as_started(["manual"])


@pytest.mark.parametrize(
    ("new", "old"),
    [
        ("db query -u a_creator", "db -u a_creator"),
        ("db query", "db"),
        ("--profile alt db query --export x.csv", "--profile alt db --export x.csv"),
    ],
)
def test_db_query_is_the_db_command_by_its_own_name(new, old):
    started = parse_as_started(new.split())
    assert started == parse_as_started(old.split())
    assert isinstance(started, tuple)


def test_db_unknown_tool_suggests_close_match_and_lists_tools():
    with pytest.raises(click.UsageError) as exc:
        parse_as_started(["db", "verfy"])
    msg = str(exc.value)
    assert "Unknown db tool 'verfy'" in msg
    assert "Did you mean 'verify'?" in msg
    assert "query" in msg and "verify" in msg


def test_db_trailing_query_is_rejected():
    with pytest.raises(click.UsageError):
        parse_as_started(["db", "-u", "a_creator", "query"])


def test_main_help_lists_the_verbs():
    for line in ("ofscraper download [CREATORS...]", "ofscraper live [CREATORS...]", "ofscraper manual [URLS...]"):
        assert line in main_cmd.program.epilog
