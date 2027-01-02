"""In-process smoke check run inside built PyInstaller executables in CI.

Triggered only when ``OFSC_BUNDLE_SMOKE=1`` is set. Exercises the two runtime
surfaces that offline ``--help`` checks never touch:

1. Native extensions (``cryptography``, ``curl_cffi``, ``live_agora``) whose
   DLLs/shared libraries can be silently dropped by PyInstaller (e.g.
   ``python3t.dll`` on Windows with Python 3.15).
2. Textual's dynamically imported widget modules (``textual.widgets.__all__``)
   and headless mounting of every primary TUI screen (catching missing lazy
   modules such as ``textual.widgets._tab_pane``).

All heavy imports are performed inside functions via ``importlib`` so this
module stays cold-import-safe and does not accidentally act as a static
PyInstaller hook for the lazy modules it is meant to verify.
"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import sys
from collections.abc import Callable
from typing import Any

NATIVE_MODULES: tuple[str, ...] = (
    "cryptography.hazmat.primitives.asymmetric.ec",
    "curl_cffi.requests",
    "ofscraper.sites.onlyfans.live_agora",
)


def _check_native_modules(failures: list[str]) -> None:
    for mod_name in NATIVE_MODULES:
        try:
            importlib.import_module(mod_name)
            print(f"ok: import {mod_name}", flush=True)
        except (ImportError, OSError, RuntimeError) as exc:
            failures.append(f"import {mod_name}: {type(exc).__name__}: {exc}")
            print(f"FAIL: import {mod_name}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


def _check_textual_widgets(failures: list[str]) -> None:
    try:
        widgets_mod = importlib.import_module("textual.widgets")
    except (ImportError, OSError, RuntimeError) as exc:
        failures.append(f"import textual.widgets: {type(exc).__name__}: {exc}")
        print(f"FAIL: import textual.widgets: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return

    missing: list[str] = []
    for name in getattr(widgets_mod, "__all__", ()):
        try:
            getattr(widgets_mod, name)
        except (ImportError, AttributeError, OSError, RuntimeError) as exc:
            missing.append(f"{name} ({type(exc).__name__}: {exc})")
    if missing:
        detail = ", ".join(missing)
        failures.append(f"textual.widgets lazy imports: {detail}")
        print(f"FAIL: textual.widgets lazy imports: {detail}", file=sys.stderr, flush=True)
    else:
        count = len(getattr(widgets_mod, "__all__", ()))
        print(f"ok: textual.widgets ({count} widgets)", flush=True)


async def _mount_app_headless(app) -> None:
    async with app.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        if app.screen.region.area <= 0:
            raise RuntimeError(f"{type(app.screen).__name__} mounted with empty region")
        live_thread = getattr(app, "_live_thread", None)
        if live_thread is not None:
            live_thread.stop(timeout=5)


async def _idle_live_runner(watch, stop) -> None:
    if watch and stop is not None:
        await stop.wait()


def _check_tui_screens(failures: list[str]) -> None:
    from ofscraper.tui.run_config import CreatorRow
    from ofscraper.tui.settings_model import AuthSummary, builtin_default_config
    from ofscraper.tui.state import AUTH_OK, StatusSnapshot

    snapshot = StatusSnapshot(
        site="OnlyFans",
        profile="main_profile",
        db_backend="SQLite",
        version="smoke",
        auth_status="Configured",
        auth_level=AUTH_OK,
    )
    auth_summary = AuthSummary(
        site="OnlyFans",
        site_key="onlyfans",
        profile="main_profile",
        default_profile="main_profile",
        profiles=("main_profile",),
        auth_file="auth.json",
        present=True,
        status_label="Configured",
        auth_level=AUTH_OK,
        masked_fields=(("sess", "abcd...wxyz"),),
    )
    creators = [CreatorRow(username="a_creator", active=True, price=0.0, lists=("VIP",))]

    def _build_home():
        mod = importlib.import_module("ofscraper.tui.app")
        return mod.OFScraperApp(
            snapshot_loader=lambda: snapshot,
            creators_loader=lambda: creators,
            auth_loader=lambda: auth_summary,
            site_switcher=lambda *_a, **_kw: None,
            profile_switcher=lambda *_a, **_kw: None,
            start_workspace=None,
            update_checker=None,
        )

    def _build_run_builder():
        mod = importlib.import_module("ofscraper.tui.run_builder")
        return mod.RunBuilderApp(creators, snapshot=snapshot)

    def _build_settings():
        mod = importlib.import_module("ofscraper.tui.settings_editor")
        return mod.SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=snapshot,
            config_loader=builtin_default_config,
            config_saver=lambda _cfg: None,
            auth_loader=lambda: auth_summary,
            connection_tester=lambda _online: [],
            env={},
        )

    def _build_tools():
        mod = importlib.import_module("ofscraper.tui.tools_screen")
        # the doctor's thread would still run while the screen is taken down
        return mod.ToolsDiagnosticsApp(snapshot=snapshot, auto_run_doctor=False)

    def _build_live():
        mod = importlib.import_module("ofscraper.classes.live_tui.app")
        return mod.LiveStreamApp(watch=True, runner=_idle_live_runner)

    screens: list[tuple[str, Callable[[], Any]]] = [
        ("HomeScreen", _build_home),
        ("RunBuilderScreen", _build_run_builder),
        ("SettingsEditorScreen", _build_settings),
        ("ToolsDiagnosticsScreen", _build_tools),
        ("LiveStreamApp", _build_live),
    ]

    # Forward-compatible: also exercise WatchScreen once merged.
    if importlib.util.find_spec("ofscraper.tui.watch_screen") is not None:

        def _build_watch():
            mod = importlib.import_module("ofscraper.tui.watch_screen")
            return mod.WatchApp(creators, snapshot=snapshot)

        screens.append(("WatchScreen", _build_watch))

    for label, builder in screens:
        try:
            app = builder()
            asyncio.run(_mount_app_headless(app))
            print(f"ok: mount {label}", flush=True)
        except (ImportError, OSError, RuntimeError, AttributeError, LookupError) as exc:
            failures.append(f"mount {label}: {type(exc).__name__}: {exc}")
            print(f"FAIL: mount {label}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)


def run() -> int:
    """Run all bundle smoke checks and return 0 on success or 1 on any failure."""
    failures: list[str] = []
    _check_native_modules(failures)
    _check_textual_widgets(failures)
    _check_tui_screens(failures)
    if failures:
        print(f"Bundle smoke test failed ({len(failures)} error(s)):", file=sys.stderr)
        for item in failures:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("Bundle smoke test passed.", flush=True)
    return 0
