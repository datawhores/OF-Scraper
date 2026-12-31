import contextlib
import logging

import httpx
import pytest

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.utils.logs.logs as logs


class _Response:
    def __init__(self, version):
        self._version = version

    def json(self):
        return {"info": {"version": self._version, "project_url": "https://example.invalid"}}


@pytest.mark.parametrize(
    "pypi,current,newer",
    [
        ("3.14.7", "3.14.7+g705a2180", False),
        # a fork build ahead of PyPI is not out of date
        ("3.14.7", "3.15.0+g705a2180", False),
        ("3.14.7", "3.15.0", False),
        ("3.14.8", "3.14.7+g705a2180", True),
        ("3.15.1", "3.15.0+g705a2180", True),
        ("4.0", "3.15.0", True),
    ],
)
def test_update_check(monkeypatch, caplog, pypi, current, newer):
    monkeypatch.setattr(logs, "__version__", current)
    monkeypatch.setattr(
        logs.sessionmanager.BareSession,
        "get_bare_session",
        lambda **kwargs: contextlib.nullcontext(_Response(pypi)),
    )
    with caplog.at_level(logging.INFO, logger="shared"):
        logs.print_latest_version()
    assert ("New version of OF-Scraper available" in caplog.text) is newer
    if not newer:
        assert any(r.levelname == "INFO" and "OF-Scraper up to date" in r.getMessage() for r in caplog.records)
        assert not any(r.levelname == "WARNING" and "up to date" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("dist_name", ["ofscraper-community", "ofscraper"])
def test_update_check_asks_pypi_for_the_installed_project(monkeypatch, dist_name):
    # an 'ofscraper' install (published by datawhores/OF-Scraper) is told about
    # 'ofscraper' releases, not 'ofscraper-community' ones
    urls = []

    def fake_session(**kwargs):
        urls.append(kwargs["url"])
        return contextlib.nullcontext(_Response("3.14.7"))

    monkeypatch.setattr(logs, "__version__", "3.15.0")
    monkeypatch.setattr(logs, "__dist_name__", dist_name)
    monkeypatch.setattr(logs.sessionmanager.BareSession, "get_bare_session", fake_session)
    logs.print_latest_version()
    assert urls == [f"https://pypi.org/pypi/{dist_name}/json"]


def test_update_check_failure_does_not_stop_the_run(monkeypatch, caplog):
    # before the first release PyPI answers 404; offline, the request fails
    request = httpx.Request("GET", "https://pypi.org/pypi/ofscraper-community/json")

    def not_found(**kwargs):
        raise httpx.HTTPStatusError(
            "404 Not Found", request=request, response=httpx.Response(404, request=request)
        )

    monkeypatch.setattr(logs, "__version__", "3.15.0")
    monkeypatch.setattr(logs.sessionmanager.BareSession, "get_bare_session", not_found)
    with caplog.at_level(logging.WARNING, logger="shared"):
        logs.print_latest_version()
    assert "new version" not in caplog.text.lower()
    assert "New version of OF-Scraper available" not in caplog.text


def test_print_start_values_does_not_block_on_network(monkeypatch):
    import threading

    started = threading.Event()
    release = threading.Event()

    def slow_notices():
        started.set()
        release.wait(timeout=5)

    monkeypatch.setattr(logs, "print_system_log", lambda *a, **k: None)
    monkeypatch.setattr(logs, "print_args", lambda: None)
    monkeypatch.setattr(logs, "print_config", lambda: None)
    monkeypatch.setattr(logs, "_check_online_notices", slow_notices)

    logs.printStartValues()
    assert started.wait(timeout=2)
    release.set()


def test_startup_banner_prints_on_tty_and_stays_quiet_for_help_or_json(monkeypatch, capsys):
    import sys

    import ofscraper.__main__ as main_mod
    from ofscraper.managers.manager import mainManager

    monkeypatch.setattr(main_mod, "_banner_printed", False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    main_mod._print_startup_banner([])
    out = capsys.readouterr().out
    assert "Starting OF-Scraper" in out
    assert "_______" in out
    assert main_mod._banner_printed is True

    # mainManager.print_name() skips printing a duplicate banner
    printed = []
    monkeypatch.setattr(
        "ofscraper.managers.manager.console.get_shared_console",
        lambda: type("_C", (), {"print": lambda self, *a, **k: printed.append(a)})(),
    )
    mainManager().print_name()
    assert printed == []

    main_mod._print_startup_banner(["--help"])
    assert capsys.readouterr().out == ""

    main_mod._print_startup_banner(["--list"])
    assert capsys.readouterr().out == ""

    main_mod._print_startup_banner(["--dry-run-json=out.json"])
    assert capsys.readouterr().out == ""

    # `ofscraper run --list` must not print the startup banner before run_preset handles it
    import ofscraper.commands.run as run_preset

    monkeypatch.setattr(run_preset, "main", lambda argv, start=None: 0)
    monkeypatch.setattr(main_mod, "_banner_printed", False)
    assert main_mod.main(["run", "--list"]) == 0
    assert capsys.readouterr().out == ""
    assert main_mod._banner_printed is False

    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    main_mod._print_startup_banner([])
    assert capsys.readouterr().out == ""


def test_check_online_notices_suppresses_closed_stream_error(monkeypatch):
    events = []

    def fail_network():
        events.append(("fail_network", None))
        raise RuntimeError("offline")

    def closed_debug(*args, **kwargs):
        events.append(("closed_debug", args[0] if args else None))
        raise ValueError("I/O operation on closed file")

    monkeypatch.setattr(logs, "print_start_message", lambda: None)
    monkeypatch.setattr(logs, "print_latest_version", fail_network)
    monkeypatch.setattr(logging.getLogger("shared"), "debug", closed_debug)
    logs._check_online_notices()
    assert [name for name, _ in events] == ["fail_network", "closed_debug"]
    assert "offline" in str(events[1][1])
