"""These modules import on their own, in a fresh interpreter, and importing
ofscraper does not parse the importing program's command line (#245)."""

import io
import os
import pathlib
import subprocess
import sys
from types import SimpleNamespace

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.args.globals as global_args
import ofscraper.utils.console as console
import ofscraper.utils.settings as settings

ROOT = pathlib.Path(__file__).resolve().parent.parent

IMPORT_SCRIPT = """
import sys
sys.argv = ["host_program", *sys.argv[1:]]
import ofscraper.__main__
import ofscraper.utils.args.globals as global_args
print("imported, args parsed:", global_args.args is not None)
"""


@pytest.mark.slow
@pytest.mark.parametrize(
    "module",
    [
        "ofscraper.classes.of.media",
        "ofscraper.classes.of.posts",
        "ofscraper.scripts.naming_script",
        "ofscraper.managers.manager",
        "ofscraper.utils.console",
        "ofscraper.utils.logs.logs",
        "ofscraper.utils.live.updater",
        "ofscraper.db.operations_.wrapper",
        "ofscraper.commands.scraper.actions.download.managers.downloadmanager",
        "ofscraper.tui",
        "ofscraper.tui.guard",
        "ofscraper.tui.state",
        "ofscraper.tui.monitor_state",
        "ofscraper.tui.run_config",
        "ofscraper.tui.settings_model",
        "ofscraper.tui.tools_model",
    ],
)
def test_module_imports_cold(module):
    extra = (
        "; assert 'textual' not in sys.modules, 'textual was imported eagerly'"
        if module.startswith("ofscraper.tui")
        else ""
    )
    code = f"import sys; sys.path.insert(0, {str(ROOT)!r}); import {module}{extra}"
    result = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=ROOT
    )
    assert result.returncode == 0, result.stderr[-2000:]


@pytest.mark.slow
@pytest.mark.parametrize("argv", [["--port", "8080"], ["--help"]])
def test_import_with_another_programs_arguments_does_not_exit(argv):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"}
    out = subprocess.run(
        [sys.executable, "-c", IMPORT_SCRIPT, *argv],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stdout + out.stderr
    assert "imported, args parsed: False" in out.stdout
    assert "Usage" not in out.stdout + out.stderr


def _console(monkeypatch):
    """A fresh shared console, made the way the app makes it, printing to a buffer."""
    monkeypatch.setattr(console, "shared_console", None)
    con = console.get_shared_console()
    buf = io.StringIO()
    con.file = buf
    return con, buf


def _args(output="NORMAL", no_rich=False):
    return SimpleNamespace(output_level=output, no_rich=no_rich)


@pytest.mark.parametrize(
    "output,no_rich,quiet",
    [
        ("NORMAL", False, False),
        ("DEBUG", False, False),
        ("LOW", False, True),
        ("OFF", False, True),
        ("PROMPT", False, True),
        ("NORMAL", True, True),
    ],
)
def test_quiet_follows_the_output_options(monkeypatch, output, no_rich, quiet):
    monkeypatch.setattr(settings, "get_args", lambda copy=False: _args(output, no_rich))
    con, buf = _console(monkeypatch)
    con.print("hello")
    assert con.quiet is quiet
    assert ("hello" in buf.getvalue()) is not quiet


def test_quiet_follows_options_set_later_through_update_args(monkeypatch):
    monkeypatch.setattr(global_args, "args", _args("NORMAL"))
    monkeypatch.setattr(settings, "setup_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(settings, "settings", settings.settings)
    con, buf = _console(monkeypatch)
    con.print("before")
    settings.update_args(_args("LOW"))
    con.print("hidden")
    settings.update_args(_args("NORMAL"))
    con.print("after")
    assert buf.getvalue().split() == ["before", "after"]


def test_assigning_quiet_overrides_the_options(monkeypatch):
    monkeypatch.setattr(settings, "get_args", lambda copy=False: _args("NORMAL"))
    con, buf = _console(monkeypatch)
    con.quiet = True
    con.print("hidden")
    assert con.quiet is True
    assert buf.getvalue() == ""
