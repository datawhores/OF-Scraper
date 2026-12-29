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


def test_run_warns_about_a_flag_a_preset_cant_turn_off(monkeypatch, tmp_path, capsys):
    config = write_presets(tmp_path, {"daily": {"nfo": False, "mass_msg": False}})

    code, seen = run_preset(monkeypatch, ["daily", "--config", str(config)])

    assert code is None
    assert seen["params"]["nfo"] is False
    err = capsys.readouterr().err
    assert '"nfo": false can\'t turn this flag off' in err
    assert "mass_msg" not in err  # --mass-skip turns it off

    assert run_preset(monkeypatch, ["--list", "--config", str(config)])[0] == 0
    assert 'warning: preset "daily": "nfo": false can\'t turn this flag off' in capsys.readouterr().out


@pytest.mark.parametrize(
    "lead",
    [["--config", "{path}"], ["--config={path}"], ["-cg", "{path}"]],
    ids=["--config X", "--config=X", "-cg X"],
)
def test_run_reads_a_config_given_before_run(monkeypatch, tmp_path, lead):
    config = write_presets(tmp_path, {"daily": DAILY})
    lead = [word.replace("{path}", str(config)) for word in lead]

    code, seen = run_preset(monkeypatch, ["daily", "-u", "a_creator"], before=lead)

    assert code is None
    assert seen["params"]["config"] == str(config)
    assert seen["params"]["nfo"] is True
    assert seen["params"]["usernames"] == ["a_creator"]
