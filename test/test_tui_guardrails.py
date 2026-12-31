"""Preventative TUI & config-upgrade guardrails for regressions seen in 3.20.0–3.20.3.

Covers:
- Initial focus on mount without manual ``.focus()`` (#1422)
- Painted geometry (``content_size.height > 0``, ``region.area > 0``, viewport visibility) (#1425)
- End-to-end ``ChoiceModal`` value/label contract on callers (#1415)
- Persisted 3.20.0 ``config.json`` upgrade behavior (#1414/#1423)
"""

from __future__ import annotations

import asyncio

import pytest
from textual.containers import VerticalScroll
from textual.widgets import Static

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.utils.config.data as config_data
import ofscraper.utils.config.schema as config_schema
from ofscraper.tui.app import HomeScreen, OFScraperApp
from ofscraper.tui.run_builder import RunBuilderApp, RunBuilderScreen
from ofscraper.tui.run_config import CreatorRow
from ofscraper.tui.settings_editor import SettingsEditorApp, SettingsEditorScreen
from ofscraper.tui.settings_model import AuthSummary, builtin_default_config
from ofscraper.tui.state import AUTH_OK, StatusSnapshot
from ofscraper.tui.tools_screen import ToolsDiagnosticsApp, ToolsDiagnosticsScreen
from ofscraper.tui.watch_screen import WatchApp, WatchScreen


def _snapshot() -> StatusSnapshot:
    return StatusSnapshot(
        site="OnlyFans",
        profile="main_profile",
        db_backend="SQLite",
        version="3.20.3",
        auth_status="Configured",
        auth_level=AUTH_OK,
    )


def _auth_summary() -> AuthSummary:
    return AuthSummary(
        site="OnlyFans",
        site_key="onlyfans",
        profile="main_profile",
        default_profile="main_profile",
        profiles=("main_profile", "alt_profile"),
        auth_file="auth.json",
        present=True,
        status_label="Configured",
        auth_level=AUTH_OK,
        masked_fields=(("sess", "abcd...wxyz"), ("auth_id", "1234...5678")),
    )


def _creators() -> list[CreatorRow]:
    return [
        CreatorRow(username="a_creator", active=True, price=0.0, lists=("VIP",)),
        CreatorRow(username="b_paid", active=True, price=9.99, renewal=True, lists=()),
    ]


@pytest.mark.parametrize("size", [(80, 24), (120, 36)])
def test_primary_screens_mount_with_valid_focus_and_non_empty_geometry(size):
    async def _exercise():
        # HomeScreen: opens on an interactive nav button (never VerticalScroll), all 6 buttons visible
        home_app = OFScraperApp(
            snapshot_loader=_snapshot,
            creators_loader=_creators,
            auth_loader=_auth_summary,
            site_switcher=lambda *_a, **_kw: None,
            profile_switcher=lambda *_a, **_kw: None,
            start_workspace=None,
            update_checker=None,
        )
        async with home_app.run_test(size=size) as pilot:
            await pilot.pause()
            assert isinstance(home_app.screen, HomeScreen)
            assert home_app.focused is not None
            assert not isinstance(home_app.focused, VerticalScroll)
            assert home_app.focused.id == "nav_scrape"
            buttons = list(home_app.screen.query("#home_nav_grid Button"))
            assert len(buttons) == 6
            assert all(b.region.area > 0 for b in buttons)

        # RunBuilderScreen: table and command preview have painted non-zero height
        rb_app = RunBuilderApp(_creators(), snapshot=_snapshot())
        async with rb_app.run_test(size=size) as pilot:
            await pilot.pause()
            assert isinstance(rb_app.screen, RunBuilderScreen)
            assert rb_app.focused is not None
            assert not isinstance(rb_app.focused, VerticalScroll)
            assert rb_app.screen.query_one("#rb_creator_table").region.area > 0
            assert rb_app.screen.query_one("#rb_cmd_preview", Static).content_size.height > 0

        # SettingsEditorScreen: auth fields and Test Connection results render with non-zero height
        conn_results = [
            {"status": "PASS", "check": "OnlyFans login", "detail": "logged in"},
            {"status": "WARN", "check": "ffmpeg", "detail": "not found"},
        ]
        se_app = SettingsEditorApp(
            initial_tab="tab_auth",
            snapshot=_snapshot(),
            config_loader=builtin_default_config,
            config_saver=lambda _cfg: None,
            auth_loader=_auth_summary,
            connection_tester=lambda _online: conn_results,
            env={},
        )
        async with se_app.run_test(size=size) as pilot:
            await pilot.pause()
            assert isinstance(se_app.screen, SettingsEditorScreen)
            assert se_app.screen.query_one("#se_auth_fields", Static).content_size.height > 0
            se_app.screen._start_test_connection()
            await se_app.workers.wait_for_complete()
            await pilot.pause()
            box = se_app.screen.query_one("#se_conn_results", Static)
            assert box.content_size.height >= len(conn_results)
            assert box.region.area > 0
            assert se_app.screen.find_widget(box).visible_region.contains(*box.content_region.offset)

        # ToolsDiagnosticsScreen: mounts cleanly with non-empty layout
        td_app = ToolsDiagnosticsApp(snapshot=_snapshot())
        async with td_app.run_test(size=size) as pilot:
            await pilot.pause()
            assert isinstance(td_app.screen, ToolsDiagnosticsScreen)
            assert td_app.screen.region.area > 0
            assert not isinstance(td_app.focused, VerticalScroll)

        # WatchScreen: mounts with valid focus and non-empty table/preview geometry
        watch_app = WatchApp(_creators(), snapshot=_snapshot())
        async with watch_app.run_test(size=size) as pilot:
            await pilot.pause()
            assert isinstance(watch_app.screen, WatchScreen)
            assert watch_app.focused is not None
            assert not isinstance(watch_app.focused, VerticalScroll)
            assert watch_app.screen.region.area > 0
            assert watch_app.screen.query_one("#watch_creator_table").region.area > 0
            assert watch_app.screen.query_one("#watch_cli_preview", Static).content_size.height > 0

    asyncio.run(_exercise())


def test_home_profile_choice_modal_returns_profile_value():
    """Verify HomeScreen's ChoiceModal passes (value, label) in the right order."""
    switched: list[str] = []

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=_snapshot,
            creators_loader=_creators,
            auth_loader=_auth_summary,
            site_switcher=lambda *_a, **_kw: None,
            profile_switcher=switched.append,
            start_workspace=None,
            update_checker=None,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.press("p")
            await pilot.pause()
            await pilot.press("down", "enter")
            await pilot.pause()

    asyncio.run(_exercise())
    assert switched == ["alt_profile"]


def test_upgrade_from_3_20_0_persisted_config_resets_start_page_and_preserves_user_choices():
    """A config.json written by 3.20.0 (with start_in_scrape: true) must upgrade cleanly."""
    persisted_3200 = config_schema.get_current_config_schema({})
    persisted_3200["advanced_options"].pop("open_in_scrape", None)
    persisted_3200["advanced_options"]["start_in_scrape"] = True
    persisted_3200["advanced_options"]["remove_hash_match"] = "off"
    persisted_3200["file_options"]["filename_collision"] = "overwrite"

    assert config_data.get_open_in_scrape(config=persisted_3200) is False
    assert config_data.get_hash(config=persisted_3200) == "off"
    assert config_data.get_filename_collision(config=persisted_3200) == "overwrite"

    upgraded = config_schema.get_current_config_schema(persisted_3200)
    assert upgraded["advanced_options"]["open_in_scrape"] is False
    assert "start_in_scrape" not in upgraded["advanced_options"]
    assert upgraded["advanced_options"]["remove_hash_match"] == "off"
    assert upgraded["file_options"]["filename_collision"] == "overwrite"
