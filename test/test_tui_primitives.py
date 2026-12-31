"""Tests for shared Textual TUI shell primitives in ``ofscraper.tui``."""

from __future__ import annotations

import asyncio

import pytest
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, OptionList, Select, Static
from textual.widgets._select import SelectOverlay

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.tui.arrow_keys as arrow_keys
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.tui import (
    StatusSnapshot,
    TuiUnavailableError,
    can_run_tui,
    classic_menu_requested,
    collect_status_snapshot,
    require_tui,
    tui_unavailable_reason,
)
from ofscraper.tui.arrow_keys import ArrowKeysApp
from ofscraper.tui.state import AUTH_ERR, AUTH_OK, AUTH_UNKNOWN, AUTH_WARN
from ofscraper.tui.theme import SHARED_TUI_CSS
from ofscraper.tui.widgets import (
    ChoiceModal,
    ConfirmModal,
    SiteSwitchModal,
    StatusBar,
    TextInputModal,
)


class _PrimitivesHostApp(App):
    CSS = SHARED_TUI_CSS

    def __init__(self, snapshot: StatusSnapshot) -> None:
        super().__init__()
        self._snapshot = snapshot
        self.modal_result: object = "__unset__"

    def compose(self) -> ComposeResult:
        yield StatusBar(self._snapshot)


def _sample_snapshot(**overrides) -> StatusSnapshot:
    defaults = {
        "site": "OnlyFans",
        "profile": "main_profile",
        "db_backend": "SQLite",
        "version": "3.20.0",
        "dist_name": "ofscraper",
        "auth_status": "OK",
        "auth_level": AUTH_OK,
    }
    defaults.update(overrides)
    return StatusSnapshot(**defaults)


# --- Guard & availability tests ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", False),
        ("0", False),
        ("false", False),
        ("no", False),
        ("1", True),
        ("true", True),
        ("YES", True),
        ("on", True),
        (" on ", True),
    ],
)
def test_classic_menu_requested(monkeypatch, raw, expected):
    from ofscraper.utils.of_env import get_all_configs

    monkeypatch.setenv("OFSC_CLASSIC_MENU", raw)
    get_all_configs(forced=True)
    try:
        assert classic_menu_requested() is expected
        assert of_env.getattr("CLASSIC_MENU") is expected
    finally:
        monkeypatch.delenv("OFSC_CLASSIC_MENU")
        get_all_configs(forced=True)


def test_guard_blocks_when_non_tty_or_flags_set():
    assert can_run_tui(
        no_rich=False,
        no_live_screen=False,
        classic_menu=False,
        stdin_tty=True,
        stdout_tty=True,
    )
    assert (
        tui_unavailable_reason(
            no_rich=False,
            no_live_screen=False,
            classic_menu=False,
            stdin_tty=True,
            stdout_tty=True,
        )
        is None
    )

    assert "OFSC_CLASSIC_MENU" in (
        tui_unavailable_reason(
            no_rich=False,
            no_live_screen=False,
            classic_menu=True,
            stdin_tty=True,
            stdout_tty=True,
        )
        or ""
    )
    assert "--no-rich" in (
        tui_unavailable_reason(
            no_rich=True,
            no_live_screen=False,
            classic_menu=False,
            stdin_tty=True,
            stdout_tty=True,
        )
        or ""
    )
    assert "--no-live-screen" in (
        tui_unavailable_reason(
            no_rich=False,
            no_live_screen=True,
            classic_menu=False,
            stdin_tty=True,
            stdout_tty=True,
        )
        or ""
    )
    assert "stdin" in (
        tui_unavailable_reason(
            no_rich=False,
            no_live_screen=False,
            classic_menu=False,
            stdin_tty=False,
            stdout_tty=True,
        )
        or ""
    )
    assert "stdout" in (
        tui_unavailable_reason(
            no_rich=False,
            no_live_screen=False,
            classic_menu=False,
            stdin_tty=True,
            stdout_tty=False,
        )
        or ""
    )


def test_require_tui_raises_with_feature_name():
    with pytest.raises(TuiUnavailableError, match="Run Builder.*--no-rich"):
        require_tui(
            "Run Builder",
            no_rich=True,
            no_live_screen=False,
            classic_menu=False,
            stdin_tty=True,
            stdout_tty=True,
        )


def test_collect_status_snapshot_reads_active_state(monkeypatch):
    import ofscraper.db.postgres as postgres
    import ofscraper.sites as sites
    import ofscraper.utils.profiles.data as profile_data

    monkeypatch.setattr(sites, "site_name", lambda *a, **k: "Fansly")
    monkeypatch.setattr(profile_data, "get_active_profile", lambda: "alt_profile")
    monkeypatch.setattr(postgres, "enabled", lambda: True)
    monkeypatch.setattr(postgres, "describe", lambda: "localhost/ofscraper")

    snap = collect_status_snapshot(auth_status="Valid", auth_level=AUTH_OK)
    assert snap.site == "Fansly"
    assert snap.profile == "alt_profile"
    assert snap.db_backend == "PostgreSQL (localhost/ofscraper)"
    assert snap.auth_status == "Valid"
    assert "Fansly" in snap.full_text()
    assert "alt_profile" in snap.compact_text()


def test_of_env_registers_classic_menu_default():
    assert of_env.getattr("CLASSIC_MENU") is False


# --- StatusBar widget tests ---


def test_status_bar_renders_full_and_compact_and_updates():
    async def _run():
        snap = _sample_snapshot()
        app = _PrimitivesHostApp(snap)
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            bar = app.query_one(StatusBar)
            assert not bar.is_compact
            left = str(bar.query_one("#ofsc_status_left", Static).render())
            auth = bar.query_one("#ofsc_status_auth", Static)
            right = str(bar.query_one("#ofsc_status_right", Static).render())

            assert "OnlyFans" in left
            assert "main_profile" in left
            assert "SQLite" in left
            assert auth.has_class("ofsc_pill_ok")
            assert "3.20.0" in right

            bar.update_snapshot(
                _sample_snapshot(
                    site="Fansly",
                    auth_status="Expired",
                    auth_level=AUTH_ERR,
                )
            )
            await pilot.pause()
            assert "Fansly" in str(bar.query_one("#ofsc_status_left", Static).render())
            assert auth.has_class("ofsc_pill_err")
            assert not auth.has_class("ofsc_pill_ok")

        # Narrow terminal switches to compact mode automatically
        compact_app = _PrimitivesHostApp(_sample_snapshot(auth_level=AUTH_WARN))
        async with compact_app.run_test(size=(60, 20)) as pilot:
            await pilot.pause()
            bar = compact_app.query_one(StatusBar)
            assert bar.is_compact
            assert bar.has_class("-compact")
            assert bar.query_one("#ofsc_status_auth", Static).has_class("ofsc_pill_warn")
            assert "SQLite" not in str(bar.query_one("#ofsc_status_left", Static).render())

    asyncio.run(_run())


# --- Modal dialog tests ---


def test_confirm_modal_confirm_and_cancel():
    async def _run():
        app = _PrimitivesHostApp(_sample_snapshot(auth_level=AUTH_UNKNOWN))
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()

            def _capture(value: bool | None) -> None:
                app.modal_result = value

            app.push_screen(ConfirmModal("Apply changes?", "Move 3 files?"), _capture)
            await pilot.pause()
            await pilot.press("y")
            await pilot.pause()
            assert app.modal_result is True

            app.modal_result = "__unset__"
            app.push_screen(
                ConfirmModal("Delete?", "Cannot undo.", destructive=True), _capture
            )
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert app.modal_result is False

    asyncio.run(_run())


def test_text_input_modal_validation_and_submit():
    async def _run():
        app = _PrimitivesHostApp(_sample_snapshot())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()

            def _capture(value: str | None) -> None:
                app.modal_result = value

            def _non_empty(val: str) -> str | None:
                return "Name is required" if not val.strip() else None

            app.push_screen(
                TextInputModal("Save preset", "Enter a name:", validator=_non_empty),
                _capture,
            )
            await pilot.pause()

            # Empty submit shows error and keeps modal open
            await pilot.press("enter")
            await pilot.pause()
            assert app.modal_result == "__unset__"
            err = app.screen.query_one("#modal_error", Static)
            assert not err.has_class("-hidden")
            assert "Name is required" in str(err.render())

            # Typing a valid value submits cleanly
            inp = app.screen.query_one("#modal_input", Input)
            inp.value = "daily"
            await pilot.press("enter")
            await pilot.pause()
            assert app.modal_result == "daily"

            # Escape cancels with None
            app.modal_result = "__unset__"
            app.push_screen(TextInputModal("Save preset"), _capture)
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert app.modal_result is None

    asyncio.run(_run())


def test_choosing_a_theme_applies_and_saves_it(monkeypatch):
    saved = []
    monkeypatch.setattr(arrow_keys, "_load_saved_theme", lambda: None)
    monkeypatch.setattr(arrow_keys, "_save_theme", saved.append)

    class _ThemeApp(ArrowKeysApp):
        CSS = SHARED_TUI_CSS

    async def _run():
        app = _ThemeApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.press("t")
            await pilot.pause()
            themes = app.screen.query_one("#modal_choices", OptionList)
            # the list opens on the theme in use
            assert themes.highlighted == sorted(app.available_themes).index(app.theme)
            themes.highlighted = sorted(app.available_themes).index("dracula")
            await pilot.press("enter")
            await pilot.pause()
            assert app.theme == "dracula"
            assert saved == ["dracula"]

    asyncio.run(_run())


def test_choice_modal_highlights_current_and_selects():
    async def _run():
        app = _PrimitivesHostApp(_sample_snapshot())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()

            def _capture(value: str | None) -> None:
                app.modal_result = value

            choices = [("onlyfans", "OnlyFans"), ("fansly", "Fansly")]
            app.push_screen(
                ChoiceModal("Switch Site", choices, current="fansly"),
                _capture,
            )
            await pilot.pause()

            option_list = app.screen.query_one("#modal_choices", OptionList)
            assert option_list.highlighted == 1

            # Press enter to select highlighted option
            await pilot.press("enter")
            await pilot.pause()
            assert app.modal_result == "fansly"

            # Escape returns None
            app.modal_result = "__unset__"
            app.push_screen(ChoiceModal("Switch Site", choices), _capture)
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            assert app.modal_result is None

    asyncio.run(_run())


def test_site_switch_modal_returns_site_and_scope():
    async def _run():
        app = _PrimitivesHostApp(_sample_snapshot())
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()

            def _capture(value: tuple[str, str] | None) -> None:
                app.modal_result = value

            app.push_screen(SiteSwitchModal(current_site="onlyfans"), _capture)
            await pilot.pause()
            option_list = app.screen.query_one("#modal_choices", OptionList)
            # Defaults to opposite site (fansly:session, index 2)
            assert option_list.highlighted == 2
            option_list.highlighted = 3  # fansly:profile
            option_list.action_select()
            await pilot.pause()
            assert app.modal_result == ("fansly", "profile")

    asyncio.run(_run())


# --- Arrow-key navigation ---


class _ArrowGridApp(ArrowKeysApp, App[None]):
    CSS = "Horizontal { height: 3; } Button { width: 12; }"

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Button("A", id="a")
            yield Button("B", id="b")
        with Horizontal():
            yield Button("C", id="c")
            yield Button("D", id="d")
        yield Input(id="text")
        yield OptionList("one", "two", id="opts")


def test_arrow_keys_move_between_controls_by_position():
    async def _run():
        app = _ArrowGridApp()
        async with app.run_test(size=(60, 20)) as pilot:
            app.query_one("#a").focus()
            await pilot.pause()
            steps = [("up", "a"), ("right", "b"), ("down", "d"), ("left", "c"), ("up", "a")]
            for key, expected in steps:
                await pilot.press(key)
                await pilot.pause()
                assert app.focused.id == expected, key

    asyncio.run(_run())


def test_arrow_keys_leave_controls_that_use_them_alone():
    async def _run():
        app = _ArrowGridApp()
        async with app.run_test(size=(60, 20)) as pilot:
            text = app.query_one("#text", Input)
            text.focus()
            await pilot.press("x", "y", "left")
            await pilot.pause()
            # left moves the text box's cursor, not the focus
            assert app.focused is text
            assert text.cursor_position == 1

            await pilot.press("down")
            await pilot.pause()
            opts = app.query_one("#opts", OptionList)
            assert app.focused is opts
            highlighted = opts.highlighted
            await pilot.press("down")
            await pilot.pause()
            # down moves the list's highlight, not the focus
            assert app.focused is opts
            assert opts.highlighted != highlighted

    asyncio.run(_run())


class _ScrollFormApp(ArrowKeysApp, App[None]):
    CSS = """
    #top_bar { height: 3; }
    #form_scroll { height: 1fr; }
    #form_scroll Input { height: 3; }
    #bottom_bar { height: 3; dock: bottom; }
    Button { width: 12; }
    """

    def compose(self) -> ComposeResult:
        with Horizontal(id="top_bar"):
            yield Button("Top A", id="top_a")
            yield Button("Top B", id="top_b")
        with VerticalScroll(id="form_scroll"):
            for i in range(6):
                yield Input(id=f"f{i}")
        with Horizontal(id="bottom_bar"):
            yield Button("Save", id="save")
            yield Button("Close", id="close")


def test_arrow_down_in_vertical_scroll_visits_offscreen_fields_before_bottom_bar():
    async def _run():
        app = _ScrollFormApp()
        async with app.run_test(size=(60, 15)) as pilot:
            await pilot.pause()
            app.query_one("#f0").focus()
            await pilot.pause()
            for expected in ("f1", "f2", "f3", "f4", "f5"):
                await pilot.press("down")
                await pilot.pause()
                assert app.focused.id == expected, expected
            # Only after the last form field does Down reach the docked bottom bar
            await pilot.press("down")
            await pilot.pause()
            assert app.focused.id in ("save", "close")

            # Walking back up visits every form field again before reaching the top bar
            await pilot.press("up")
            await pilot.pause()
            assert app.focused.id == "f5"
            for expected in ("f4", "f3", "f2", "f1", "f0"):
                await pilot.press("up")
                await pilot.pause()
                assert app.focused.id == expected, expected
            await pilot.press("up")
            await pilot.pause()
            assert app.focused.id in ("top_a", "top_b")

    asyncio.run(_run())


def test_arrow_up_down_do_not_move_sideways_along_top_or_bottom_button_rows():
    async def _run():
        app = _ScrollFormApp()
        async with app.run_test(size=(60, 15)) as pilot:
            await pilot.pause()
            # Top row: Up from second button must stay put, not step left to #top_a
            app.query_one("#top_b").focus()
            await pilot.pause()
            await pilot.press("up")
            await pilot.pause()
            assert app.focused.id == "top_b"

            # Bottom row: Down from first button must stay put, not step right to #close
            app.query_one("#save").focus()
            await pilot.pause()
            await pilot.press("down")
            await pilot.pause()
            assert app.focused.id == "save"

            # Left/Right still move along the horizontal row
            await pilot.press("right")
            await pilot.pause()
            assert app.focused.id == "close"
            await pilot.press("down")
            await pilot.pause()
            assert app.focused.id == "close"

    asyncio.run(_run())


class _SelectRowApp(ArrowKeysApp, App[None]):
    CSS = "Horizontal { height: 3; } Button { width: 12; } Select { width: 20; }"

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield Button("Left", id="left")
            yield Select([("One", "1"), ("Two", "2"), ("Three", "3")], value="1", id="sel")
            yield Button("Right", id="right")


def test_arrow_left_right_do_not_close_open_select_overlay():
    async def _run():
        app = _SelectRowApp()
        async with app.run_test(size=(60, 15)) as pilot:
            await pilot.pause()
            sel = app.query_one("#sel", Select)
            sel.focus()
            await pilot.pause()

            await pilot.press("enter")
            await pilot.pause()
            assert sel.expanded
            assert isinstance(app.focused, SelectOverlay)

            await pilot.press("left")
            await pilot.pause()
            assert sel.expanded
            assert isinstance(app.focused, SelectOverlay)

            await pilot.press("right")
            await pilot.pause()
            assert sel.expanded
            assert isinstance(app.focused, SelectOverlay)

            # Selecting an option still works and closes the overlay cleanly
            await pilot.press("down", "enter")
            await pilot.pause()
            assert not sel.expanded
            assert sel.value == "2"
            assert app.focused is sel

            # Once closed, Left/Right move to neighboring buttons
            await pilot.press("left")
            await pilot.pause()
            assert app.focused.id == "left"
            await pilot.press("right", "right")
            await pilot.pause()
            assert app.focused.id == "right"

    asyncio.run(_run())
