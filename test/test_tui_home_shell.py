"""End-to-end Textual Pilot tests for the Phase 5 Unified Home Shell (`OFScraperApp`)."""

from __future__ import annotations

import asyncio
import itertools
import contextlib

import pytest
from textual.widgets import OptionList, Static

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.commands.check as check_cmd
import ofscraper.commands.check_menu as check_menu
import ofscraper.prompts.prompts as prompts
import ofscraper.utils.args.globals as global_args
import ofscraper.utils.checkers as checkers
import ofscraper.utils.menu as menu
import ofscraper.utils.settings as settings
from ofscraper.classes.table.sections.table import DataTableExtended
from ofscraper.tui.app import HelpModal, HomeScreen, OFScraperApp, ShellAction
from ofscraper.tui.run_builder import RunBuilderResult, RunBuilderScreen
from ofscraper.tui.run_config import CreatorRow, RunConfig
from ofscraper.tui.settings_editor import SettingsEditorScreen
from ofscraper.tui.settings_model import AuthSummary, builtin_default_config
from ofscraper.tui.state import AUTH_OK, AUTH_WARN, StatusSnapshot
from ofscraper.tui.tools_screen import ToolsDiagnosticsScreen
from ofscraper.utils.args.main import AutoDotDict
from ofscraper.utils.args.parse.commands.main import program


def _make_state(*, auth_present: bool = True):
    state = {
        "site": "OnlyFans",
        "site_key": "onlyfans",
        "site_scope": None,
        "profile": "main_profile",
        "profiles": ("main_profile", "alt_profile"),
        "auth_present": auth_present,
        "load_calls": 0,
    }

    def snapshot_loader() -> StatusSnapshot:
        return StatusSnapshot(
            site=state["site"],
            profile=state["profile"],
            db_backend="SQLite",
            version="3.20.0",
            dist_name="ofscraper",
            auth_status="Configured" if state["auth_present"] else "Missing",
            auth_level=AUTH_OK if state["auth_present"] else AUTH_WARN,
        )

    def auth_loader() -> AuthSummary:
        return AuthSummary(
            site=state["site"],
            site_key=state["site_key"],
            profile=state["profile"],
            default_profile="main_profile",
            profiles=state["profiles"],
            auth_file="~/.config/ofscraper/main_profile/auth.json",
            present=state["auth_present"],
            status_label="Configured" if state["auth_present"] else "Missing",
            auth_level=AUTH_OK if state["auth_present"] else AUTH_WARN,
            masked_fields=(("sess", "abcd...wxyz"),),
        )

    def switch_site(site_key: str, scope: str = "session") -> None:
        state["site_key"] = site_key
        state["site_scope"] = scope
        state["site"] = "Fansly" if site_key == "fansly" else "OnlyFans"

    def switch_profile(name: str) -> None:
        state["profile"] = name

    def creators_loader() -> list[CreatorRow]:
        state["load_calls"] += 1
        prefix = f"{state['site_key']}_{state['profile']}"
        return [CreatorRow(username=f"{prefix}_creator", active=True, price=0.0)]

    return state, snapshot_loader, auth_loader, switch_site, switch_profile, creators_loader


def test_home_shell_routes_missing_auth_to_auth_tab_without_prompts(monkeypatch):
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state(
        auth_present=False
    )

    def _forbid(*_a, **_k):
        raise AssertionError("InquirerPy prompt must never run inside Textual")

    monkeypatch.setattr(prompts, "main_prompt", _forbid)

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            settings_kwargs={
                "config_loader": builtin_default_config,
                "config_saver": lambda _c: None,
                "env": {},
            },
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click("#nav_scrape")
            await pilot.pause()
            assert isinstance(app.screen, SettingsEditorScreen)
            await pilot.press("escape")
            await pilot.pause()
            await pilot.press("q")
            await pilot.pause()
        assert app.return_value == ShellAction(kind="quit")

    asyncio.run(_exercise())


def test_home_shell_opens_in_scrape_and_escape_shows_the_launcher():
    state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert isinstance(app.screen, RunBuilderScreen)
            assert app.screen.current_config().mode == "scrape"
            assert app.screen.query_one("#rb_creator_table", DataTableExtended).row_count == 1
            assert state["load_calls"] == 1
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, HomeScreen)
            # the 1-6 hotkeys still open each workspace
            await pilot.press("1")
            await pilot.pause()
            assert isinstance(app.screen, RunBuilderScreen)
            assert state["load_calls"] == 1  # the creators are kept
            await pilot.press("escape")
            await pilot.pause()
            await pilot.press("q")
            await pilot.pause()
        assert app.return_value == ShellAction(kind="quit")

    asyncio.run(_exercise())


@pytest.mark.parametrize("size", [(120, 36), (100, 30), (80, 24), (160, 45)])
def test_home_arrow_keys_move_along_the_card_row(size):
    # right from card 5 went to the screen's scroll container (no highlight:
    # the selection seemed to vanish) or to a footer button further down
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
        )
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, HomeScreen)
            app.screen.query_one("#nav_tools").focus()
            # focusing it scrolls it into view on a small screen, after the
            # next refresh: let that come before waiting for the scroll
            await pilot.pause()
            await pilot.wait_for_scheduled_animations()
            await pilot.press("right")
            await pilot.pause()
            assert app.focused.id == "nav_settings"
            await pilot.press("left", "left")
            await pilot.pause()
            assert app.focused.id == "nav_manual"

            await pilot.press("q")
            await pilot.pause()

    asyncio.run(_exercise())


def test_home_launcher_arrow_keys_follow_the_card_grid_to_the_footer():
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, HomeScreen)
            app.screen.query_one("#nav_scrape").focus()
            await pilot.pause()
            start = app.focused.region

            await pilot.press("right")
            await pilot.pause()
            assert app.focused.id.startswith("nav_")
            assert app.focused.region.x > start.x and app.focused.region.y == start.y

            await pilot.press("left", "down")
            await pilot.pause()
            assert app.focused.id.startswith("nav_")
            assert app.focused.region.y > start.y and app.focused.region.x == start.x

            for _ in range(10):
                await pilot.press("down")
            await pilot.pause()
            assert app.focused.id.startswith("home_btn_")

            await pilot.press("q")
            await pilot.pause()

    asyncio.run(_exercise())


def test_home_footer_keys_are_not_covered():
    # Textual pins "^p palette" to the footer's right edge, drawn over the
    # last key ("q Quit" showed as "q Qu")
    from textual.widgets._footer import FooterKey

    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, HomeScreen)
            keys = [key for key in app.screen.query(FooterKey) if key.region.area]
            assert "quit_shell" in {key.action for key in keys}
            for key in keys:
                assert key.region.right <= app.size.width, key.action
            for one, other in itertools.combinations(keys, 2):
                assert not one.region.overlaps(other.region), (one.action, other.action)

            await pilot.press("q")
            await pilot.pause()

    asyncio.run(_exercise())


@pytest.mark.parametrize("size", [(120, 40), (150, 45), (200, 50), (80, 30)])
def test_home_cards_in_a_row_are_the_same_height(size):
    # each card was as tall as its own description: a one-line one
    # (Livestreams) was shorter than the two-line ones beside it
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
        )
        async with app.run_test(size=size) as pilot:
            await app.workers.wait_for_complete()
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, HomeScreen)
            rows: dict[int, set[int]] = {}
            for card in app.screen.query(".home_card"):
                rows.setdefault(card.region.y, set()).add(card.region.height)
            assert len(rows) > 1
            for y, heights in rows.items():
                assert len(heights) == 1, (y, heights)

            await pilot.press("q")
            await pilot.pause()

    asyncio.run(_exercise())


def test_home_shell_navigates_embedded_screens_async_creators_and_cache_invalidation():
    state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            settings_kwargs={
                "config_loader": builtin_default_config,
                "config_saver": lambda _c: None,
                "env": {},
            },
            tools_kwargs={"auto_run_doctor": False},
            start_workspace=None,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert isinstance(app.screen, HomeScreen)

            # Open Tools screen (5) and Escape back
            await pilot.click("#nav_tools")
            await pilot.pause()
            assert isinstance(app.screen, ToolsDiagnosticsScreen)
            await pilot.press("escape")
            await pilot.pause()

            # Open Manual URLs screen (4) and Escape back
            await pilot.click("#nav_manual")
            await pilot.pause()
            assert isinstance(app.screen, ToolsDiagnosticsScreen)
            await pilot.press("escape")
            await pilot.pause()

            # Open Settings & Auth screen (6) and Escape back
            await pilot.click("#nav_settings")
            await pilot.pause()
            assert isinstance(app.screen, SettingsEditorScreen)
            await pilot.press("escape")
            await pilot.pause()

            # Global hotkey '?' opens HelpModal
            await pilot.press("?")
            await pilot.pause()
            assert isinstance(app.screen, HelpModal)
            await pilot.press("escape")
            await pilot.pause()

            # Open Scrape -> loads creators asynchronously in worker
            await pilot.click("#nav_scrape")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert isinstance(app.screen, RunBuilderScreen)
            assert state["load_calls"] == 1
            table = app.screen.query_one("#rb_creator_table", DataTableExtended)
            assert table.row_count == 1
            await pilot.click("#rb_btn_cancel")
            await pilot.pause()

            # Switch site ('s') via SiteSwitchModal -> invalidates cached creators
            await pilot.press("s")
            await pilot.pause()
            opt_list = app.screen.query_one("#modal_choices", OptionList)
            opt_list.highlighted = 3  # fansly:profile
            opt_list.action_select()
            await pilot.pause()
            assert state["site_key"] == "fansly"
            assert state["site_scope"] == "profile"
            assert "Fansly" in str(app.screen.query_one("#ofsc_status_left", Static).render())

            # Switch profile ('p') -> invalidates cached creators too
            await pilot.press("p")
            await pilot.pause()
            opt_list = app.screen.query_one("#modal_choices", OptionList)
            opt_list.highlighted = 1
            opt_list.action_select()
            await pilot.pause()
            assert state["profile"] == "alt_profile"

            # Open Scrape again -> reloads creators for fansly + alt_profile
            await pilot.click("#nav_scrape")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert state["load_calls"] == 2
            await pilot.click("#rb_sel_all")
            await pilot.click("#rb_btn_run")
            await pilot.pause()

        assert isinstance(app.return_value, ShellAction)
        assert app.return_value.kind == "run"
        assert app.return_value.run_result is not None
        assert app.return_value.run_result.config.usernames == ("fansly_alt_profile_creator",)

    asyncio.run(_exercise())


def test_home_shell_check_mode_launches_check_table_without_inquirerpy(monkeypatch):
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _pick_check():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            start_workspace=None,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click("#nav_check")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert isinstance(app.screen, RunBuilderScreen)
            assert app.screen.current_config().mode == "check"
            await pilot.click("#rb_sel_all")
            await pilot.click("#rb_btn_run")
            await pilot.pause()
        return app.return_value

    shell_action = asyncio.run(_pick_check())
    assert shell_action is not None
    assert shell_action.kind == "run"
    assert shell_action.run_result is not None
    assert shell_action.run_result.config.mode == "check"

    # Execute through menu._execute_run_builder_result -> uses check_table_session directly, never InquirerPy
    def _forbid(*_a, **_k):
        raise AssertionError("InquirerPy prompt must not be called for TUI check mode")

    monkeypatch.setattr(prompts, "check_table_prompt", _forbid)
    opened: list[tuple[str, list[str]]] = []

    @contextlib.contextmanager
    def _fake_session(command, usernames):
        opened.append((command, list(usernames)))
        yield

    monkeypatch.setattr(check_menu, "check_table_session", _fake_session)
    monkeypatch.setattr(check_cmd, "reset_table_data", lambda: None)
    monkeypatch.setattr(check_cmd, "checker", lambda menu=False: None)

    menu._execute_run_builder_result(object(), shell_action.run_result)
    assert opened == [("post_check", ["onlyfans_main_profile_creator"])]


def test_home_shell_live_quit_and_compact_layout():
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _check_action(button_id: str, expected_kind: str, size=(120, 36)):
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            start_workspace=None,
        )
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            if size[0] < 80:
                assert app.screen.query_one("#home_nav_grid").has_class("-compact")
            await pilot.click(button_id)
            await pilot.pause()
        assert app.return_value == ShellAction(kind=expected_kind)

    asyncio.run(_check_action("#home_btn_quit", "quit", size=(72, 22)))

    async def _check_watch_flow() -> None:
        from ofscraper.tui.watch_screen import WatchScreen

        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            start_workspace=None,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.click("#nav_live")
            await pilot.pause()
            assert isinstance(app.screen, WatchScreen)
            await pilot.click("#watch_btn_start")
            await pilot.pause()
        assert app.return_value is not None
        assert app.return_value.kind == "watch"
        assert app.return_value.watch_config is not None
        assert app.return_value.watch_config.creator_scope == "all"

    asyncio.run(_check_watch_flow())


def test_menu_home_shell_loop_dispatches_actions_and_restores_args(monkeypatch):
    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    base_args = AutoDotDict(parsed, command=command)
    monkeypatch.setattr(global_args, "args", base_args)
    monkeypatch.setattr(settings, "settings", {})

    from ofscraper.tui.watch_config import WatchConfig

    actions = [
        ShellAction(kind="live"),
        ShellAction(
            kind="watch",
            watch_config=WatchConfig(
                creator_scope="selected",
                usernames=("a_creator",),
                watch_posts=True,
                watch_messages=False,
                watch_live=False,
                mediatypes=("Videos",),
            ),
        ),
        ShellAction(
            kind="run",
            run_result=RunBuilderResult(
                config=RunConfig(
                    mode="scrape",
                    actions=("download",),
                    areas=("Timeline",),
                    usernames=("a_creator",),
                    nfo=True,
                ),
                dry_run=False,
            ),
        ),
        ShellAction(kind="quit"),
    ]
    monkeypatch.setattr(
        "ofscraper.tui.app.launch_home_shell",
        lambda **kwargs: actions.pop(0),
    )

    events: list[str] = []
    monkeypatch.setattr(menu, "run_livestreams", lambda: events.append("live"))
    monkeypatch.setattr(
        menu,
        "run_watch",
        lambda cfg: events.append(f"watch:{','.join(cfg.usernames)}:{','.join(cfg.selected_areas)}"),
    )

    class _FakeScraperManager:
        def runner(self, menu: bool = False, prebuilt: bool = False):
            current = settings.get_args()
            events.append(f"run:{','.join(current.usernames)}:nfo={current.nfo}:prebuilt={prebuilt}")

    assert menu.run_home_shell_loop(_FakeScraperManager()) is True
    assert events == ["live", "watch:a_creator:posts", "run:a_creator:nfo=True:prebuilt=True"]
    assert settings.get_args().usernames == []
    assert settings.get_args().nfo is None


def test_a_rejected_login_opens_the_login_page():
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            settings_kwargs={"config_loader": builtin_default_config, "config_saver": lambda _c: None, "env": {}},
            initial_banner="OnlyFans didn't accept the saved login. Log in again.",
            initial_banner_error=True,
            start_workspace="auth",
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await pilot.pause()
            assert isinstance(app.screen, SettingsEditorScreen)
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, HomeScreen)
            assert app.screen.query_one("#home_banner").has_class("-hidden")

    asyncio.run(_exercise())


def test_the_main_page_comes_back_after_a_failed_login_check(monkeypatch):
    opened = []
    errors = [checkers.LoginNeeded("log in again"), checkers.AuthCheckUnavailable("timed out")]

    def shell(**kwargs):
        opened.append((kwargs["start_workspace"], kwargs["initial_banner"], kwargs["initial_banner_error"]))
        return ShellAction(kind="live" if errors else "quit")

    def fails():
        raise errors.pop(0)

    monkeypatch.setattr("ofscraper.tui.app.launch_home_shell", shell)
    monkeypatch.setattr(menu, "run_livestreams", fails)
    assert menu.run_home_shell_loop(object()) is True
    usual = opened[0][0]  # the page the settings choose
    assert usual != "auth"
    assert opened == [(usual, "", False), ("auth", "log in again", True), (usual, "timed out", True)]


def test_the_main_page_leaves_the_login_check_to_the_dashboard(monkeypatch):
    checked, opened = [], []
    monkeypatch.setattr(checkers, "check_auth", lambda **kw: checked.append(kw))
    monkeypatch.setattr(menu.tui, "can_run_tui", lambda: True)

    def dashboard(watch, menu=False, login_check=None):
        opened.append(list(checked))
        login_check()

    monkeypatch.setattr("ofscraper.sites.fansly.live.run_blocking", dashboard)
    menu.run_livestreams()
    assert opened == [[]]
    assert checked == [{"include_main_menu": True}]


def test_run_watch_restores_args_on_success_and_error(monkeypatch):
    from ofscraper.tui.watch_config import WatchConfig

    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    base_args = AutoDotDict(parsed, command=command)
    monkeypatch.setattr(global_args, "args", base_args)
    monkeypatch.setattr(settings, "settings", {})
    monkeypatch.setattr("ofscraper.utils.checkers.check_auth", lambda **_kw: None)

    seen_args = []

    def fake_run_blocking(watch: bool, menu: bool = False):
        cur = settings.get_args()
        seen_args.append((watch, menu, cur.watch_areas, list(cur.download_new), list(cur.mediatypes)))

    monkeypatch.setattr("ofscraper.sites.fansly.live.run_blocking", fake_run_blocking)
    cfg = WatchConfig(
        creator_scope="selected",
        usernames=("a_creator",),
        watch_posts=True,
        watch_messages=False,
        watch_live=False,
        mediatypes=("Videos",),
    )
    menu.run_watch(cfg)
    assert seen_args == [(True, True, ("posts",), ["a_creator"], ["Videos"])]
    assert settings.get_args().watch_areas is None
    assert settings.get_args().download_new == []

    def failing_run_blocking(watch: bool, menu: bool = False):
        raise RuntimeError("boom")

    monkeypatch.setattr("ofscraper.sites.fansly.live.run_blocking", failing_run_blocking)
    with pytest.raises(RuntimeError, match="boom"):
        menu.run_watch(cfg)
    assert settings.get_args().watch_areas is None
    assert settings.get_args().download_new == []


@pytest.mark.parametrize(
    "error",
    [
        KeyError("data"),  # an API reply without the expected key
        SystemExit(3),  # the login was rejected and no one can be asked
        LookupError("no such list"),
    ],
)
def test_a_failed_creator_load_shows_an_error_and_keeps_the_shell_open(error):
    state, snap_loader, auth_loader, switch_site, switch_profile, _ = _make_state()

    def failing_loader():
        state["load_calls"] += 1
        raise error

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=failing_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            settings_kwargs={
                "config_loader": builtin_default_config,
                "config_saver": lambda _c: None,
                "env": {},
            },
            tools_kwargs={"auto_run_doctor": False},
            start_workspace="scrape",
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert state["load_calls"] == 1
            assert app.is_running
            assert any("Could not load creators" in n.message for n in app._notifications)

    asyncio.run(_exercise())


def test_home_shell_shows_update_banner_and_toast_when_newer_version_available():
    _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            start_workspace=None,
            update_checker=lambda: ("3.20.0", "https://pypi.org/project/ofscraper/"),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            banner = app.screen.query_one("#home_banner", Static)
            assert not banner.has_class("-hidden")
            assert "3.20.0" in str(banner.render())
            assert any("3.20.0" in n.message for n in app._notifications)

    asyncio.run(_exercise())


def test_home_shell_shows_cached_creators_immediately_then_refreshes_and_saves():
    import threading

    _state, snap_loader, auth_loader, switch_site, switch_profile, _ = _make_state()
    stale = [CreatorRow(username="cached_creator", active=True, price=0.0)]
    fresh = [
        CreatorRow(username="cached_creator", active=True, price=0.0),
        CreatorRow(username="new_creator", active=False, price=9.99),
    ]
    release = threading.Event()
    saved: list[list[CreatorRow]] = []

    def slow_loader():
        release.wait(timeout=5)
        return fresh

    async def _exercise():
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=slow_loader,
            cached_creators_loader=lambda: stale,
            cached_creators_saver=lambda rows: saved.append(list(rows)),
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert isinstance(app.screen, RunBuilderScreen)
            # Stale cached row is visible immediately while the live fetch is still blocked
            table = app.screen.query_one("#rb_creator_table", DataTableExtended)
            assert table.row_count == 1
            release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert table.row_count == 2
            assert saved == [fresh]

    asyncio.run(_exercise())


@pytest.mark.parametrize("size", [(120, 30), (150, 45), (100, 24), (70, 20)])
def test_the_arrow_keys_work_as_soon_as_the_main_page_opens(size):
    async def _exercise():
        _state, snap_loader, auth_loader, switch_site, switch_profile, creators_loader = _make_state()
        app = OFScraperApp(
            snapshot_loader=snap_loader,
            creators_loader=creators_loader,
            auth_loader=auth_loader,
            site_switcher=switch_site,
            profile_switcher=switch_profile,
            start_workspace="home",
        )
        async with app.run_test(size=size) as pilot:
            await pilot.pause(0.2)
            nav = list(app.screen.query("#home_nav_grid Button"))

            def selected():
                """The focused button, which must be the only one that stands out."""
                stands_out = [b for b in nav if b.styles.background != nav_plain]
                assert stands_out == [app.focused]
                return app.focused.id

            nav_plain = nav[-1].styles.background
            assert selected() == "nav_scrape"
            await pilot.press("right")
            assert selected() == "nav_check"
            await pilot.press("left", "down")
            assert selected() in ("nav_live", "nav_manual")  # 2 or 3 columns
            # a click beside the buttons keeps the selection
            await pilot.click("#home_footer_bar", offset=(1, 0))
            await pilot.press("up")
            assert selected() == "nav_scrape"

    asyncio.run(_exercise())
