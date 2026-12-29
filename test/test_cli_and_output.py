"""CLI usage errors, exit status, quiet output, URL logging, and temp/resource cleanup."""

# ----------------------------------------------------------------------
# From test_cli_usage_errors.py
# ----------------------------------------------------------------------

import sys

import pytest

import ofscraper.utils.args.main as args_main


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--action", "download", "--bogus-flag"], "No such option"),
        (["--action", "download", "--after", "13/01/2021"], "isn't a date"),
        (["--after", "abc"], "isn't a date"),
        (["--before", "3 lightyears ago"], "isn't a date"),
        (["--length-min", "abc"], "'abc' isn't a length in whole seconds"),
        # a size humanfriendly can't read was a traceback
        (["--size-min", "abc"], "Invalid value for '-sm' / '--size-min': 'abc' isn't a size"),
        (["--size-max", "ten"], "'ten' isn't a size"),
        (["--download-limit", "fast"], "'fast' isn't a size"),
        (["db", "--size-min", "abc"], "'abc' isn't a size"),
        # --set: an unknown key, a value of the wrong type
        (["--set", "download_options.nfoo=true"], "did you mean download_options.nfo?"),
        (["--set", "downlaod_options.nfo=true"], "isn't a config.json setting"),
        (["--set", "download_options.nfo"], "isn't section.key=value"),
        (["--set", "download_options.nfo=maybe"], "download_options.nfo: 'maybe' isn't true or false"),
        (["--set", "performance_options.download_sems=many"], "isn't a whole number"),
        (["--set", "content_filter_options.file_size_max=huge"], "'huge' isn't a size"),
        (["--set", "type_options.messages=[1]"], "isn't a JSON object"),
        (["--set", "advanced_options.database_url=x"], "set OFSC_DATABASE_URL"),
        (["manual", "--set", "download_options.nfoo=1"], "did you mean download_options.nfo?"),
    ],
)
def test_usage_error_prints_a_message_and_exits_2(monkeypatch, capsys, argv, message):
    # a mistake on the command line gets click's usage message, not a traceback
    monkeypatch.setattr(sys, "argv", ["OF-Scraper", *argv])
    with pytest.raises(SystemExit) as exit_info:
        args_main.parse_args()
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert "Usage:" in err
    assert message in err


# ----------------------------------------------------------------------
# --help lists the everyday options; --help-all lists every option.
# ----------------------------------------------------------------------

EVERYDAY_FLAGS = [
    "--action", "--usernames", "--posts", "--media-type", "--date", "--size",
    "--site", "--profile", "--config", "--dry-run", "--daemon", "--live",
    "--live-watch", "--nfo", "--block-ads", "--set", "--log", "--output", "--no-live-screen",
    "--version", "-h, --help ", "--help-all",
]


def _help_output(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["OF-Scraper", *argv])
    with pytest.raises(SystemExit) as exit_info:
        args_main.parse_args()
    assert exit_info.value.code in (None, 0)
    return capsys.readouterr().out


def _visible_flags(command):
    """Every option the command shows in its help, by its first long name."""
    import click

    return [
        next((o for o in p.opts if o.startswith("--")), p.opts[0])
        for p in command.params
        if isinstance(p, click.Option) and not p.hidden
    ]


def test_help_lists_only_everyday_options_and_points_to_help_all(monkeypatch, capsys):
    out = _help_output(monkeypatch, capsys, "--help")
    for flag in EVERYDAY_FLAGS:
        assert flag in out, flag
    for flag in ("--promo-price-min", "--naming-script", "--key-mode", "--textlength"):
        assert flag not in out, flag
    assert "ofscraper --help-all" in out
    # quick start and everyday commands come first, before options
    assert "Quick start:" in out
    assert out.index("Commands:") < out.index("What to scrape:")
    for command in ("download [CREATORS...]", "live [CREATORS...]", "run NAME", "manual", "check AREA", "db [TOOL]"):
        assert command in out, command
    assert "live_tui" not in out and "Database tools" not in out
    # one canonical name per option: older spellings are only in --help-all
    assert "-u, --usernames NAMES" in out and "--username," not in out
    # --date covers --after and --before
    assert "--date" in out and "--after" not in out and "--before" not in out
    assert out.count("\n") < _help_output(monkeypatch, capsys, "--help-all").count("\n") / 4


def test_help_all_lists_every_option(monkeypatch, capsys):
    out = _help_output(monkeypatch, capsys, "--help-all")
    flags = _visible_flags(args_main.main.program)
    assert len(flags) > 100
    for flag in flags:
        assert flag in out, flag
    assert "Database tools" in out
    assert "--username, --users, --user" in out  # every spelling


def test_options_left_out_of_help_still_parse():
    params, _ = args_main.main.program.main(
        args=["--promo-price-min", "5", "--textlength", "40"],
        standalone_mode=False,
        prog_name="OF-Scraper",
    )
    assert params["promo_price_min"] == 5
    assert params["textlength"] == 40
    assert "help_all" not in params


# options that only mirror a config.json key: --set reaches the same setting,
# so plain --help leaves them out; they still work and --help-all lists them
CONFIG_MIRRORS = [
    ("--private-key", "k.pem", "private_key", "k.pem"),
    ("--client-id", "c.bin", "client_id", "c.bin"),
    ("--dynamic-rules", "digital", "dynamic_rules", "digital"),
    ("--space-replacer", "_", "space_replacer", "_"),
    ("--text-length", "40", "textlength", 40),
    ("--textlength", "40", "textlength", 40),
    ("--text-type", "word", "text_type", "word"),
    ("--after-action-script", "a.sh", "after_action_script", "a.sh"),
    ("--naming-script", "a.sh", "naming_script", "a.sh"),
    ("--post-script", "a.sh", "post_script", "a.sh"),
    ("--alert-script", "a.sh", "alert_script", "a.sh"),
    ("--after-download-script", "a.sh", "after_download_script", "a.sh"),
    ("--skip-download-script", "a.sh", "skip_download_script", "a.sh"),
]


def test_config_mirrors_parse_and_show_only_in_help_all(monkeypatch, capsys):
    help_out = _help_output(monkeypatch, capsys, "--help")
    help_all = _help_output(monkeypatch, capsys, "--help-all")
    for flag, value, dest, expected in CONFIG_MIRRORS:
        params, _ = args_main.main.program.main(
            args=[flag, value], standalone_mode=False, prog_name="OF-Scraper"
        )
        assert params[dest] == expected, flag
        assert flag not in help_out, flag
        assert flag in help_all, flag


def test_subcommand_help_still_lists_all_its_options(monkeypatch, capsys):
    out = _help_output(monkeypatch, capsys, "manual", "--help")
    manual = args_main.main.program.commands["manual"]
    for flag in _visible_flags(manual):
        assert flag in out, flag
    assert "--help-all" not in out


@pytest.mark.parametrize("value", [True, False])
def test_a_bool_is_not_a_size(value):
    # bool is an int subclass: True would have been a size of 1 byte
    import click

    from ofscraper.utils.args.types.size import SizeType

    with pytest.raises(click.BadParameter, match="isn't a size"):
        SizeType().convert(value, None, None)
    assert SizeType().convert(2048, None, None) == 2048


# ----------------------------------------------------------------------
# From test_output_level_quiet.py
# --output LOW and --output PROMPT make the console quiet (#255).
#
# low_output() read args.output, but the option is stored as output_level, so
# the check never matched and only --no-rich made the console quiet. These
# tests go through the real command-line parse.
# ----------------------------------------------------------------------

import io
import sys

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.args.globals as global_args
import ofscraper.utils.console as console
from ofscraper.utils.args.accessors.output import low_output


def _parsed(monkeypatch, argv):
    """Parse argv the way the app does on its first settings read."""
    monkeypatch.setattr(sys, "argv", ["ofscraper", *argv])
    monkeypatch.setattr(global_args, "args", None)


def test_command_line_can_be_parsed_twice(monkeypatch):
    monkeypatch.setattr(global_args, "args", None)
    monkeypatch.setattr(sys, "argv", ["ofscraper", "--output", "LOW"])
    assert args_main.parse_args().output_level == "LOW"
    monkeypatch.setattr(sys, "argv", ["ofscraper", "--output", "NORMAL"])
    assert args_main.parse_args().output_level == "NORMAL"


def _console(monkeypatch):
    monkeypatch.setattr(console, "shared_console", None)
    con = console.get_shared_console()
    buf = io.StringIO()
    con.file = buf
    return con, buf


@pytest.mark.parametrize(
    "argv,quiet",
    [
        (["--output", "LOW"], True),
        (["--output", "PROMPT"], True),
        (["-p", "low"], True),  # the short form, lower case
        (["--output", "NORMAL"], False),
        (["--output", "DEBUG"], False),
        ([], False),  # the default is NORMAL
        (["--no-rich"], True),
    ],
)
def test_output_option_sets_console_quiet(monkeypatch, argv, quiet):
    _parsed(monkeypatch, argv)
    con, buf = _console(monkeypatch)
    con.print("hello")
    assert low_output() is quiet
    assert con.quiet is quiet
    assert ("hello" in buf.getvalue()) is not quiet


def test_output_off_is_quiet(monkeypatch):
    # OFF isn't one of --output's choices, but low_output() treats it as
    # quiet; parse NORMAL, then set the stored value to OFF
    _parsed(monkeypatch, [])
    con, buf = _console(monkeypatch)
    con.print("before")
    global_args.args.output_level = "OFF"
    con.print("hidden")
    assert con.quiet is True
    assert buf.getvalue().split() == ["before"]

# ----------------------------------------------------------------------
# From test_run_exit_status.py
# ----------------------------------------------------------------------

import logging

import pytest

import ofscraper.main.open.run as run


def _fail():
    raise RuntimeError("simulated failure")


@pytest.fixture
def no_profiles(monkeypatch):
    """run.main() reads --profiles from the command line. Give it no profiles
    rather than parsing pytest's own arguments, so these tests don't depend
    on an earlier test having parsed the command line already."""
    import types

    import ofscraper.utils.settings as settings

    monkeypatch.setattr(
        settings, "get_args", lambda *a, **k: types.SimpleNamespace(profiles=[])
    )


@pytest.mark.usefixtures("no_profiles")
def test_failed_run_exits_with_status_1_and_logs_the_error(monkeypatch):
    monkeypatch.setattr(run, "start_manager", _fail)
    monkeypatch.setattr(run.exit_manager, "shutdown", lambda: None)
    records = []
    handler = logging.Handler(level=logging.ERROR)
    handler.emit = records.append
    logger = logging.getLogger("shared")
    logger.addHandler(handler)
    try:
        with pytest.raises(SystemExit) as exit_info:
            run.main()
    finally:
        logger.removeHandler(handler)
    assert exit_info.value.code == 1
    assert any("simulated failure" in r.getMessage() for r in records)


@pytest.mark.usefixtures("no_profiles")
def test_successful_run_exits_0(monkeypatch):
    monkeypatch.setattr(run, "check_database", lambda: None)
    monkeypatch.setattr(run, "start_manager", lambda: None)
    with pytest.raises(SystemExit) as exit_info:
        run.main()
    assert exit_info.value.code == 0


def test_exit_status_most_severe_wins_regardless_of_order():
    import ofscraper.main.close.exit_status as exit_status

    ordered = [
        exit_status.OK,
        exit_status.USAGE,
        exit_status.PARTIAL,
        exit_status.UNAVAILABLE,
        exit_status.AUTH,
        exit_status.CONFIG,
        exit_status.ERROR,
        exit_status.INTERRUPTED,
    ]
    try:
        for i, low in enumerate(ordered):
            for high in ordered[i + 1 :]:
                exit_status.reset()
                exit_status.record(low)
                exit_status.record(high)
                assert exit_status.code() == int(high)

                exit_status.reset()
                exit_status.record(high)
                exit_status.record(low)
                assert exit_status.code() == int(high)
    finally:
        exit_status.reset()


@pytest.mark.usefixtures("no_profiles")
def test_run_main_exit_codes(monkeypatch):
    import ofscraper.commands.utils.command as command_mod
    import ofscraper.data.posts.post as post_mod
    import ofscraper.db.postgres as postgres
    import ofscraper.main.close.exit_status as exit_status
    import ofscraper.main.close.final.final as final_mod
    import ofscraper.managers.stats as stats_mod

    monkeypatch.setattr(run, "check_database", lambda: None)
    monkeypatch.setattr(run.exit_manager, "shutdown", lambda: None)
    monkeypatch.setattr(run.exit_manager, "forcedShutDown", lambda: None)
    monkeypatch.setattr(
        run.console, "get_shared_console", lambda: SimpleNamespace(print=lambda *a, **k: None)
    )

    # creator failure -> 4
    monkeypatch.setattr(
        run,
        "start_manager",
        lambda: command_mod.log_user_failure("a_creator", RuntimeError("boom")),
    )
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.PARTIAL

    # area failure -> 4
    monkeypatch.setattr(
        post_mod,
        "log",
        SimpleNamespace(warning=lambda *a: None, traceback_=lambda *a: None),
    )
    monkeypatch.setattr(
        run,
        "start_manager",
        lambda: post_mod.log_area_failure("a_creator", "Timeline", RuntimeError("boom")),
    )
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.PARTIAL

    # download failure via final_action + StatsManager -> 4
    sm = stats_mod.StatsManager()
    dl = sm._get_stat_obj("a_creator", "download")
    dl.failed_count = 1
    monkeypatch.setattr(final_mod, "final_script", lambda *a: None)
    monkeypatch.setattr(final_mod, "printEndValues", lambda: None)
    monkeypatch.setattr(
        final_mod.manager,
        "Manager",
        SimpleNamespace(stats_manager=sm, _stats_manager=sm),
    )
    monkeypatch.setattr(run, "start_manager", final_mod.final_action)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.PARTIAL

    # skipped files only -> 0
    sm_clean = stats_mod.StatsManager()
    dl_clean = sm_clean._get_stat_obj("a_creator", "download")
    dl_clean.skipped_count = 5
    monkeypatch.setattr(
        final_mod.manager,
        "Manager",
        SimpleNamespace(stats_manager=sm_clean, _stats_manager=sm_clean),
    )
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.OK

    # auth failure -> 3
    def auth_fail():
        raise SystemExit(exit_status.AUTH)

    monkeypatch.setattr(run, "start_manager", auth_fail)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.AUTH

    # maintenance -> 5
    def maintenance():
        raise SystemExit(exit_status.UNAVAILABLE)

    monkeypatch.setattr(run, "start_manager", maintenance)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.UNAVAILABLE

    # database configuration error -> 6
    def db_down():
        raise postgres.PostgresUnavailable("db unreachable")

    monkeypatch.setattr(run, "start_manager", db_down)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.CONFIG

    # KeyboardInterrupt -> 130
    def interrupt():
        raise KeyboardInterrupt

    monkeypatch.setattr(run, "start_manager", interrupt)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.INTERRUPTED


def test_auth_fail_and_unreadable_auth_exit_3(monkeypatch):
    import ofscraper.main.close.exit_status as exit_status
    import ofscraper.sites.fansly.auth as fansly_auth
    import ofscraper.utils.auth.file as auth_file
    import ofscraper.utils.auth.make as auth_make

    monkeypatch.setattr(
        auth_make.settings, "get_settings", lambda: SimpleNamespace(auth_fail=True)
    )
    with pytest.raises(SystemExit) as exc:
        auth_make.make_auth()
    assert exc.value.code == exit_status.AUTH

    with pytest.raises(SystemExit) as exc:
        fansly_auth.make_auth()
    assert exc.value.code == exit_status.AUTH

    monkeypatch.setattr(
        auth_file.auth_dict,
        "get_auth_dict",
        lambda: (_ for _ in ()).throw(FileNotFoundError("missing")),
    )
    monkeypatch.setattr(auth_file.auth_error, "handle_auth_errors", lambda e: "quit")
    with pytest.raises(SystemExit) as exc:
        auth_file.read_auth()
    assert exc.value.code == exit_status.AUTH


def test_rejected_login_without_a_console_exits_3(monkeypatch, tmp_path):
    # a scheduled run or a --profiles child: no one can answer the Auth Menu,
    # so the run ends with "login failed", not the generic error
    import ofscraper.data.api.init as init
    import ofscraper.main.close.exit_status as exit_status
    import ofscraper.sites.fansly.auth as fansly_auth
    import ofscraper.utils.checkers as checkers
    import ofscraper.utils.interactive as interactive

    monkeypatch.setattr(run, "check_database", lambda: None)
    monkeypatch.setattr(run.exit_manager, "shutdown", lambda: None)
    monkeypatch.setattr(interactive, "is_interactive", lambda: False)
    monkeypatch.setattr(init, "auth_status", lambda: ("DOWN", None))
    monkeypatch.setattr(checkers.auth_file, "read_auth", lambda: {})
    monkeypatch.setattr(
        checkers.make.settings, "get_settings", lambda: SimpleNamespace(auth_fail=False, anon=False)
    )
    monkeypatch.setattr(checkers.make.common_paths, "get_auth_file", lambda: tmp_path / "auth.json")
    monkeypatch.setattr(fansly_auth, "auth_path", lambda: tmp_path / "fansly_auth.json")
    monkeypatch.setattr(run, "start_manager", checkers.check_auth)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.AUTH

    monkeypatch.setattr(checkers.sites, "is_fansly", lambda: True)
    monkeypatch.setattr(fansly_auth, "load", lambda: {})
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.AUTH


def test_unreadable_config_in_load_exits_6(monkeypatch):
    import ofscraper.main.close.exit_status as exit_status
    import ofscraper.main.open.load as load

    def bad_config():
        raise ValueError("broken config")

    monkeypatch.setattr(load, "systemSet", lambda: None)
    monkeypatch.setattr(load, "settings_loader", lambda: None)
    monkeypatch.setattr(load, "setdate", lambda: None)
    monkeypatch.setattr(load, "readConfig", bad_config)
    with pytest.raises(SystemExit) as exc:
        load.main()
    assert exc.value.code == exit_status.CONFIG


def test_malformed_config_json_exits_6(monkeypatch, tmp_path):
    # the real loader: settings are read before readConfig(), and they open
    # config.json first
    import ofscraper.main.close.exit_status as exit_status
    import ofscraper.main.open.load as load
    import ofscraper.utils.config.config as config_
    import ofscraper.utils.settings as settings

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    config_dir = tmp_path / ".config" / "ofscraper"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(settings, "settings", {})
    monkeypatch.setattr(config_, "config", None)
    monkeypatch.setattr(load, "systemSet", lambda: None)
    with pytest.raises(SystemExit) as exc:
        load.main()
    assert exc.value.code == exit_status.CONFIG


def test_corrupt_fansly_auth_file_exits_3(monkeypatch, tmp_path):
    import ofscraper.main.close.exit_status as exit_status
    import ofscraper.sites.fansly.auth as fansly_auth

    for text in ("{not json", "[1, 2]"):
        path = tmp_path / "fansly_auth.json"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(fansly_auth, "auth_path", lambda p=path: p)
        with pytest.raises(SystemExit) as exc:
            fansly_auth.load()
        assert exc.value.code == exit_status.AUTH
        path.unlink()


@pytest.mark.usefixtures("no_profiles")
def test_ctrl_c_during_error_shutdown_exits_130(monkeypatch):
    import ofscraper.main.close.exit_status as exit_status

    def interrupted_shutdown():
        raise KeyboardInterrupt

    monkeypatch.setattr(run, "check_database", lambda: None)
    monkeypatch.setattr(run, "start_manager", _fail)
    monkeypatch.setattr(run.exit_manager, "shutdown", interrupted_shutdown)
    monkeypatch.setattr(run.exit_manager, "forcedShutDown", lambda: None)
    with pytest.raises(SystemExit) as exc:
        run.main()
    assert exc.value.code == exit_status.INTERRUPTED


def test_daemon_pass_logs_outcome_and_resets_status(monkeypatch, caplog):
    import queue
    import ofscraper.commands.scraper.scraper as scraper
    import ofscraper.main.close.exit_status as exit_status

    class TwoPassQueue(queue.Queue):
        def get(self, *args, **kwargs):
            if self.empty():
                raise KeyboardInterrupt
            return super().get(*args, **kwargs)

    pass_num = 0

    def runner():
        nonlocal pass_num
        pass_num += 1
        if pass_num == 1:
            exit_status.record(exit_status.PARTIAL)

    jobs = TwoPassQueue()
    monkeypatch.setattr(scraper, "jobqueue", jobs)
    monkeypatch.setattr(scraper.exit, "sigterm_as_keyboard_interrupt", lambda: None)
    monkeypatch.setattr(scraper.checkers, "check_auth", lambda: None)
    monkeypatch.setattr(scraper, "scraperManager", lambda: SimpleNamespace(runner=runner))
    monkeypatch.setattr(
        scraper.settings, "get_settings", lambda: SimpleNamespace(output_level="NORMAL")
    )
    monkeypatch.setattr(
        scraper.manager,
        "Manager",
        SimpleNamespace(current_model_manager=SimpleNamespace(sync_models=lambda: None)),
    )
    monkeypatch.setattr(scraper.actions, "select_areas", lambda: None)
    monkeypatch.setattr(scraper, "set_schedule", lambda fn, **kw: jobs.put(fn))
    monkeypatch.setattr(scraper.live, "watch_enabled", lambda: False)
    monkeypatch.setattr(scraper.action_prompts, "restore_session_args", lambda: None)

    with caplog.at_level(logging.INFO, logger="shared"):
        with pytest.raises(KeyboardInterrupt):
            scraper.daemon_process()

    assert "Daemon pass finished with status 4 (partial)" in caplog.text
    assert "Daemon pass finished with status 0 (ok)" in caplog.text
    assert exit_status.code() == exit_status.OK


@pytest.mark.usefixtures("no_profiles")
def test_keyboard_interrupt_in_run_exits_130(monkeypatch):
    def interrupt():
        raise KeyboardInterrupt

    shutdowns = []
    monkeypatch.setattr(run, "check_database", lambda: None)
    monkeypatch.setattr(run, "start_manager", interrupt)
    monkeypatch.setattr(run.exit_manager.time, "sleep", lambda s: None)
    # the ordinary shutdown, which closes the logs: the Discord handler sends
    # what it has queued (the "stopped" summary) as it closes
    monkeypatch.setattr(run.exit_manager.close_log, "gracefulClose", lambda: shutdowns.append("logs"))
    monkeypatch.setattr(run.exit_manager, "forcedShutDown", lambda: shutdowns.append("forced"))
    monkeypatch.setattr(
        run.console, "get_shared_console", lambda: SimpleNamespace(print=lambda *a, **k: None)
    )
    with pytest.raises(SystemExit) as exit_info:
        run.main()
    assert exit_info.value.code == 130
    assert shutdowns == ["logs"]


@pytest.mark.usefixtures("no_profiles")
def test_second_ctrl_c_during_shutdown_skips_to_the_forced_shutdown(monkeypatch):
    import signal

    def interrupt():
        raise KeyboardInterrupt

    steps = []

    def slow_close():
        steps.append("logs")
        signal.raise_signal(signal.SIGINT)  # the second Ctrl+C
        steps.append("logs closed")

    old = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        monkeypatch.setattr(run, "check_database", lambda: None)
        monkeypatch.setattr(run, "start_manager", interrupt)
        monkeypatch.setattr(run.exit_manager.time, "sleep", lambda s: None)
        monkeypatch.setattr(run.exit_manager.close_log, "gracefulClose", slow_close)
        monkeypatch.setattr(run.exit_manager, "forcedShutDown", lambda: steps.append("forced"))
        monkeypatch.setattr(
            run.console, "get_shared_console", lambda: SimpleNamespace(print=lambda *a, **k: None)
        )
        with pytest.raises(SystemExit) as exit_info:
            run.main()
    finally:
        signal.signal(signal.SIGINT, old)
    assert exit_info.value.code == 130
    # the second Ctrl+C stops the ordinary shutdown instead of waiting for it
    assert steps == ["logs", "forced"]


@pytest.mark.usefixtures("no_profiles")
def test_sigterm_interrupt_in_run_exits_0(monkeypatch):
    def sigterm():
        raise run.exit_context.SigtermInterrupt

    shutdowns = []
    monkeypatch.setattr(run, "check_database", lambda: None)
    monkeypatch.setattr(run, "start_manager", sigterm)
    monkeypatch.setattr(run.exit_manager.time, "sleep", lambda s: None)
    monkeypatch.setattr(run.exit_manager.close_log, "gracefulClose", lambda: shutdowns.append("logs"))
    monkeypatch.setattr(run.exit_manager, "forcedShutDown", lambda: shutdowns.append("forced"))
    monkeypatch.setattr(
        run.console, "get_shared_console", lambda: SimpleNamespace(print=lambda *a, **k: None)
    )
    run.main()
    assert shutdowns == ["logs"]


def test_startup_error_in_load_exits_1(monkeypatch):
    import ofscraper.main.open.load as load

    def boom():
        raise RuntimeError("startup failed")

    monkeypatch.setattr(load, "systemSet", lambda: None)
    monkeypatch.setattr(load, "settings_loader", lambda: None)
    monkeypatch.setattr(load, "setdate", lambda: None)
    monkeypatch.setattr(load, "readConfig", lambda: None)
    monkeypatch.setattr(load, "setLogger", boom)
    with pytest.raises(SystemExit) as exit_info:
        load.main()
    assert exit_info.value.code == 1

# ----------------------------------------------------------------------
# From test_url_log.py
# ----------------------------------------------------------------------

from types import SimpleNamespace

import ofscraper.commands.scraper.actions.utils.log as log_utils


def _media(url, filename):
    return SimpleNamespace(url=url, mpd=None, filename=filename)


def test_filename_with_regex_characters_is_hidden():
    # a profile header uploaded as "Untitled design (7).png": Media.filename
    # strips the trailing ")", leaving an unbalanced "(" at position 16
    url = "https://public.onlyfans.com/files/a/ab/abc/123/Untitled design (7).png"
    logged = log_utils.get_url_log(_media(url, "Untitled design (7"))
    assert "Untitled design (7" not in logged and "{hidden}" in logged


def test_ordinary_filename_is_hidden():
    url = "https://cdn2.onlyfans.com/files/a/ab/abc/1000x1800_cb46.jpeg"
    logged = log_utils.get_url_log(_media(url, "1000x1800_cb46"))
    assert "1000x1800_cb46" not in logged

# ----------------------------------------------------------------------
# From test_batch_tempfile_cleanup_env.py
# OFSC_BATCH_TEMPFILE_CLEANUP accepts "true" like the other flags (#184).
# ----------------------------------------------------------------------

import pytest

from ofscraper.utils.of_env.values.path.general import load_general_paths_config


@pytest.mark.parametrize(
    "value,expected",
    [("true", True), ("True", True), ("TRUE", True), ("1", True),
     ("false", False), ("0", False), ("", False)],
)
def test_batch_tempfile_cleanup_flag(monkeypatch, value, expected):
    monkeypatch.setenv("OFSC_BATCH_TEMPFILE_CLEANUP", value)
    assert load_general_paths_config()["BATCH_TEMPFILE_CLEANUP"] is expected


def test_batch_tempfile_cleanup_defaults_to_off(monkeypatch):
    monkeypatch.delenv("OFSC_BATCH_TEMPFILE_CLEANUP", raising=False)
    assert load_general_paths_config()["BATCH_TEMPFILE_CLEANUP"] is False

# ----------------------------------------------------------------------
# From test_temp_cleanup_prefix.py
# temp_cleanup() removes temp_ files by name, not by full path.
# ----------------------------------------------------------------------

from types import SimpleNamespace

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.paths.paths as paths


def _run_cleanup(monkeypatch, root):
    real_getattr = paths.of_env.getattr

    def fake_getattr(key, *args, **kwargs):
        if key == "BATCH_TEMPFILE_CLEANUP":
            return True
        return real_getattr(key, *args, **kwargs)

    monkeypatch.setattr(paths.of_env, "getattr", fake_getattr)
    monkeypatch.setattr(
        paths.settings, "get_settings", lambda: SimpleNamespace(auto_resume=False)
    )
    folder = None if root is None else str(root)
    monkeypatch.setattr(paths.data, "get_TempDir", lambda *a, **k: folder)
    paths.temp_cleanup()


def test_blank_temp_folder_skips_cleanup(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    marker = tmp_path / "temp_unrelated"
    marker.touch()
    for root in ("", "   ", None, "."):
        _run_cleanup(monkeypatch, root)
        assert marker.exists()


def test_cleanup_does_not_collapse_a_missing_folder(monkeypatch, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    marker = project / "temp_unrelated"
    marker.touch()

    _run_cleanup(monkeypatch, project / "missing" / "..")

    assert marker.exists()


def test_cleanup_refuses_parent_traversal_before_resolution(monkeypatch, tmp_path):
    # Windows can normalize the parent component even with strict resolution.
    child = tmp_path / "downloads"
    child.mkdir()
    marker = tmp_path / "temp_unrelated"
    marker.touch()

    _run_cleanup(monkeypatch, child / "..")

    assert marker.exists()


def test_cleanup_preserves_system_temp_but_accepts_its_subfolders(monkeypatch, tmp_path):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    child = tmp_path / "downloads"
    child.mkdir()
    marker = tmp_path / "unrelated.part"
    marker.touch()
    own = child / "video.part"
    own.touch()

    _run_cleanup(monkeypatch, tmp_path)
    assert marker.exists() and own.exists()
    _run_cleanup(monkeypatch, child)
    assert marker.exists() and not own.exists()


def test_cleanup_never_scans_files_or_filesystem_roots(monkeypatch, tmp_path):
    path = tmp_path / "file"
    path.touch()
    # Even a regression must not attempt a real scan of the filesystem.
    monkeypatch.setattr(type(path), "glob", lambda *a, **k: pytest.fail("unexpected scan"))
    _run_cleanup(monkeypatch, path)
    _run_cleanup(monkeypatch, path.anchor)


def test_cleanup_skips_ancestors_of_working_directory(monkeypatch, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    marker = tmp_path / "unrelated.part"
    marker.touch()

    _run_cleanup(monkeypatch, "..")

    assert marker.exists()


def test_cleanup_skips_aliased_home_and_its_parents(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(home, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    monkeypatch.setenv("HOME", str(alias))
    monkeypatch.setenv("USERPROFILE", str(alias))
    marker = home / "unrelated.part"
    marker.touch()

    for root in (home, alias, tmp_path):
        _run_cleanup(monkeypatch, root)
        assert marker.exists()


def test_removes_temp_prefixed_files(monkeypatch, tmp_path):
    sub = tmp_path / "creator" / "Videos"
    sub.mkdir(parents=True)
    temp_top = tmp_path / "temp_123.mp4"
    temp_nested = sub / "temp_456.mp4"
    part = sub / "video.mp4.part"
    for f in (temp_top, temp_nested, part):
        f.write_bytes(b"x")

    _run_cleanup(monkeypatch, tmp_path)

    assert not temp_top.exists()
    assert not temp_nested.exists()
    assert not part.exists()


def test_keeps_other_files_and_folders(monkeypatch, tmp_path):
    # A folder named temp_ is left alone, and so is a file inside it or
    # with temp_ in the middle of its name.
    temp_dir = tmp_path / "temp_folder"
    temp_dir.mkdir()
    inside = temp_dir / "keep.mp4"
    middle = tmp_path / "my_temp_clip.mp4"
    done = tmp_path / "finished.mp4"
    for f in (inside, middle, done):
        f.write_bytes(b"x")

    _run_cleanup(monkeypatch, tmp_path)

    assert temp_dir.is_dir()
    assert inside.exists()
    assert middle.exists()
    assert done.exists()

# ----------------------------------------------------------------------
# From test_resource_cleanup.py
# ----------------------------------------------------------------------

import logging
import logging.handlers
import queue
import threading
from types import SimpleNamespace

import diskcache

import ofscraper.utils.cache.cache as cache_mod
import ofscraper.utils.logs.close as close_mod
import ofscraper.utils.logs.other as other_logs


def test_cache_get_on_worker_thread_closes_its_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_mod.settings, "get_settings", lambda: SimpleNamespace(cached_disabled=False))
    monkeypatch.setattr(cache_mod.common_paths, "getcachepath", lambda: str(tmp_path))
    monkeypatch.setattr(cache_mod.data, "get_cache_mode", lambda: diskcache.Disk)
    monkeypatch.setattr(cache_mod, "cache", None)
    cache_mod.set("k", "v")
    left_open = []

    def worker():
        assert cache_mod.get("k") == "v"
        left_open.append(getattr(cache_mod.cache._local, "con", None))

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert left_open == [None]
    cache_mod.close()


def test_graceful_close_closes_log_files(tmp_path, monkeypatch):
    fh = logging.FileHandler(tmp_path / "x.log", encoding="utf-8")
    q = queue.Queue()
    listener = logging.handlers.QueueListener(q, fh)
    listener.start()
    monkeypatch.setattr(other_logs, "log_queue_listener", listener, raising=False)
    shared = logging.getLogger("shared")
    qh = logging.handlers.QueueHandler(q)
    shared.addHandler(qh)
    close_mod.gracefulClose()
    assert fh.stream is None  # FileHandler.close() drops the stream
    assert shared.handlers == []


# ----------------------------------------------------------------------
# Startup POSIX open-file limit (RLIMIT_NOFILE)
# ----------------------------------------------------------------------


def _fake_resource(soft, hard, fail_above=None):
    calls = []
    infinity = 2**63 - 1

    def getrlimit(kind):
        assert kind == 7
        return (soft, hard)

    def setrlimit(kind, limits):
        assert kind == 7
        calls.append(limits)
        if fail_above is not None and limits[0] > fail_above:
            raise ValueError("current limit exceeds maximum limit")

    return (
        SimpleNamespace(
            RLIMIT_NOFILE=7,
            RLIM_INFINITY=infinity,
            getrlimit=getrlimit,
            setrlimit=setrlimit,
        ),
        calls,
    )


def test_raise_open_file_limit_bumps_macos_default_to_target(monkeypatch):
    import ofscraper.utils.system.system as system_mod

    fake_res, calls = _fake_resource(256, 2**63 - 1)
    monkeypatch.setattr(system_mod, "resource", fake_res, raising=False)
    assert system_mod.raise_open_file_limit(4096) == 4096
    assert calls == [(4096, fake_res.RLIM_INFINITY)]


def test_raise_open_file_limit_clamps_to_finite_hard_limit(monkeypatch):
    import ofscraper.utils.system.system as system_mod

    fake_res, calls = _fake_resource(256, 1024)
    monkeypatch.setattr(system_mod, "resource", fake_res, raising=False)
    assert system_mod.raise_open_file_limit(4096) == 1024
    assert calls == [(1024, 1024)]


def test_raise_open_file_limit_never_lowers_existing_soft_limit(monkeypatch):
    import ofscraper.utils.system.system as system_mod

    fake_res, calls = _fake_resource(8192, 65536)
    monkeypatch.setattr(system_mod, "resource", fake_res, raising=False)
    assert system_mod.raise_open_file_limit(4096) == 8192
    assert calls == []


def test_raise_open_file_limit_falls_back_and_never_raises(monkeypatch):
    import ofscraper.utils.system.system as system_mod

    fake_res, calls = _fake_resource(256, 2**63 - 1, fail_above=1024)
    monkeypatch.setattr(system_mod, "resource", fake_res, raising=False)
    assert system_mod.raise_open_file_limit(4096) == 1024
    assert calls == [(4096, fake_res.RLIM_INFINITY), (1024, fake_res.RLIM_INFINITY)]

    blocked_res, blocked_calls = _fake_resource(256, 2**63 - 1, fail_above=0)
    monkeypatch.setattr(system_mod, "resource", blocked_res, raising=False)
    assert system_mod.raise_open_file_limit(4096) == 256
    assert len(blocked_calls) == 2


def test_raise_open_file_limit_noops_without_resource_module(monkeypatch):
    import ofscraper.utils.system.system as system_mod

    monkeypatch.setattr(system_mod, "resource", None, raising=False)
    assert system_mod.raise_open_file_limit(4096) is None


def test_system_set_raises_open_file_limit(monkeypatch):
    import ofscraper.main.open.load as load

    called = []
    monkeypatch.setattr(load.system, "setName", lambda: None)
    monkeypatch.setattr(load.system, "set_eventloop", lambda: None)
    monkeypatch.setattr(
        load.system, "raise_open_file_limit", lambda: called.append(True), raising=False
    )
    monkeypatch.setattr(load.platform, "system", lambda: "Darwin")
    load.systemSet()
    assert called == [True]
