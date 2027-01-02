"""Tests for the frozen-binary smoke check (``ofscraper.utils.bundle_smoke``)."""

from __future__ import annotations

import pathlib
import subprocess
import sys

import ofscraper.__main__ as entry
import ofscraper.utils.bundle_smoke as bundle_smoke
import ofscraper.utils.console as console_mod
import ofscraper.utils.events as events_mod
import ofscraper.utils.logs.logger as logger_mod

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_bundle_smoke_is_cold_import_safe():
    code = (
        f"import sys; sys.path.insert(0, {str(ROOT)!r}); "
        "import ofscraper.utils.bundle_smoke; "
        "assert 'textual' not in sys.modules; "
        "assert 'cryptography' not in sys.modules; "
        "assert 'curl_cffi' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]


def test_bundle_smoke_passes_end_to_end(monkeypatch, capsys):
    monkeypatch.setattr(events_mod, "_subscribers", {})
    monkeypatch.setattr(logger_mod, "add_widget", lambda *a, **k: None)
    monkeypatch.setattr(logger_mod, "remove_widget", lambda *a, **k: None)
    shared = console_mod.get_shared_console()
    was_quiet = shared.quiet
    try:
        assert bundle_smoke.run() == 0
    finally:
        shared.quiet = was_quiet
    out = capsys.readouterr().out
    assert "ok: textual.widgets" in out
    assert "ok: mount SettingsEditorScreen" in out
    assert "ok: mount LiveStreamApp" in out
    assert "Bundle smoke test passed." in out


def test_bundle_smoke_reports_missing_native_module(monkeypatch, capsys):
    monkeypatch.setattr(bundle_smoke, "NATIVE_MODULES", ("ofscraper._definitely_missing_native_ext",))
    monkeypatch.setattr(bundle_smoke, "_check_textual_widgets", lambda _f: None)
    monkeypatch.setattr(bundle_smoke, "_check_tui_screens", lambda _f: None)
    assert bundle_smoke.run() == 1
    err = capsys.readouterr().err
    assert "FAIL: import ofscraper._definitely_missing_native_ext" in err
    assert "Bundle smoke test failed (1 error(s))" in err


def test_main_dispatches_bundle_smoke_env(monkeypatch):
    called: list[bool] = []
    monkeypatch.setenv("OFSC_BUNDLE_SMOKE", "1")
    monkeypatch.setattr(bundle_smoke, "run", lambda: called.append(True) or 0)
    assert entry.main([]) == 0
    assert called == [True]


def test_bundle_smoke_doesnt_start_the_doctor(monkeypatch):
    """Its thread would still run while the screen is taken down."""
    import ofscraper.tui.tools_screen as tools_screen

    checks = []
    monkeypatch.setattr(events_mod, "_subscribers", {})
    monkeypatch.setattr(
        tools_screen, "run_doctor_checks", lambda online: checks.append(online) or ([], "")
    )
    real_mount = bundle_smoke._mount_app_headless

    async def mount(app):
        if isinstance(app, tools_screen.ToolsDiagnosticsApp):
            await real_mount(app)

    monkeypatch.setattr(bundle_smoke, "_mount_app_headless", mount)
    failures = []
    bundle_smoke._check_tui_screens(failures)
    assert failures == []
    assert checks == []
