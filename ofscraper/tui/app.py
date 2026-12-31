"""Unified Textual Home Shell (`OFScraperApp`) for interactive `ofscraper` sessions.

Import this module lazily when launching the TUI so ``textual`` is never loaded
during cold CLI imports.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import ModalScreen, Screen
from textual.widgets import Button, Static

from ofscraper.tui.arrow_keys import ArrowKeysApp
from ofscraper.tui.errors import LogCrashesMixin
from ofscraper.tui.guard import require_tui
from ofscraper.tui.run_builder import (
    RUN_BUILDER_CSS,
    RunBuilderResult,
    RunBuilderScreen,
)
from ofscraper.tui.run_config import CreatorRow, RunConfig
from ofscraper.tui.settings_editor import SETTINGS_EDITOR_CSS, SettingsEditorScreen
from ofscraper.tui.settings_model import AuthSummary, auth_ready, collect_auth_summary
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot
from ofscraper.tui.theme import COMPACT_WIDTH
from ofscraper.tui.tools_screen import TOOLS_SCREEN_CSS, ToolsDiagnosticsScreen
from ofscraper.tui.watch_config import WatchConfig, default_watch_config
from ofscraper.tui.watch_screen import WATCH_SCREEN_CSS, WatchScreen
from ofscraper.tui.widgets import (
    ChoiceModal,
    ResponsiveFooter,
    SiteSwitchModal,
    StatusBar,
)

HOME_SHELL_CSS = (
    RUN_BUILDER_CSS
    + "\n"
    + SETTINGS_EDITOR_CSS
    + "\n"
    + TOOLS_SCREEN_CSS
    + "\n"
    + WATCH_SCREEN_CSS
    + """
#home_root {
    height: 1fr;
    width: 100%;
    padding: 1 2;
    layout: vertical;
}

#home_ascii_banner {
    height: auto;
    width: 100%;
    color: $primary;
    text-style: bold;
    margin-bottom: 1;
}

#home_ascii_banner.-hidden {
    display: none;
}

#home_title {
    height: auto;
    text-style: bold;
    color: $primary;
    margin-bottom: 1;
}

#home_subtitle {
    height: auto;
    color: $text-muted;
    margin-bottom: 1;
}

#home_banner {
    height: auto;
    padding: 0 1;
    margin-bottom: 1;
    background: $panel;
    color: $accent;
}

#home_banner.-hidden {
    display: none;
}

#home_banner.-error {
    background: $error 25%;
    color: $error;
}

#home_nav_grid {
    grid-size: 3 2;
    grid-gutter: 1 2;
    height: auto;
    width: 100%;
    margin-bottom: 1;
}

#home_nav_grid.-compact {
    grid-size: 2 3;
    grid-gutter: 1 1;
}

#home_nav_grid.-compact .home_card {
    min-height: 3;
    padding: 0 1;
}

#home_nav_grid.-compact .home_card_desc {
    display: none;
}

.home_card {
    /* fill the grid cell: the row is as tall as its tallest card, and a
       card with a shorter description would otherwise be shorter */
    height: 100%;
    min-height: 5;
    padding: 1;
    border: solid $panel;
    background: $surface;
    layout: vertical;
}

.home_card_desc {
    height: auto;
    color: $text-muted;
    margin-top: 1;
}

.home_card:focus-within {
    border: solid $primary;
}

.home_card Button {
    width: 100%;
}

/* the only blue button is the one the arrow keys are on */
.home_card Button:focus, #home_footer_bar Button:focus {
    background: $primary;
    color: $button-color-foreground;
    text-style: bold;
}

#home_footer_bar {
    height: auto;
    width: 100%;
    padding: 0 2;
    border-top: solid $panel;
    background: $surface;
    layout: horizontal;
}

#home_footer_bar.-narrow {
    layout: grid;
    grid-size: 3;
    grid-gutter: 0 1;
    padding: 1 2;
}

#home_footer_bar Button {
    min-width: 6;
    margin: 1 1 1 0;
}

#home_footer_bar.-narrow Button {
    width: 100%;
    margin: 0;
}
"""
)


_WORKSPACE_ASCII_BANNER = "\n".join(
    [
        r" _______  _______         _______  _______  _______  _______  _______  _______  _______",
        r"(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )",
        r"| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|",
        r"| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|",
        r"| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)",
        r"| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (",
        r"| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__",
        r"(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/",
    ]
)


@dataclass(frozen=True, slots=True)
class ShellAction:
    """Action handed back to ``menu.main_menu_action`` when leaving the TUI shell."""

    kind: str  # "run" | "check" | "live" | "watch" | "quit"
    run_result: RunBuilderResult | None = None
    watch_config: WatchConfig | None = None


class HelpModal(ModalScreen[None]):
    """Global keybindings reference modal."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "close", "Close", show=False),
        Binding("q", "close", "Close", show=False),
        Binding("?", "close", "Close", show=False),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="ofsc_modal_box"):
            yield Static("OF-Scraper Keyboard Shortcuts", classes="ofsc_modal_title")
            yield Static(
                "Global:\n"
                "  1-6     Open Scrape, Check Mode, Watch, Manual, Tools, Settings\n"
                "  s       Switch active site (session or profile default)\n"
                "  p       Switch active profile\n"
                "  r       Refresh creators list\n"
                "  Arrows  Move between buttons and fields (Tab works too)\n"
                "  ?       Show / hide this help dialog\n"
                "  q / Esc Go back / quit\n\n"
                "Screens:\n"
                "  /       Focus search box (Run Builder & Settings)\n"
                "  Space   Toggle creator selection (Run Builder)\n"
                "  Ctrl+R  Start run (Run Builder)\n"
                "  Ctrl+S  Save settings (Settings Editor)",
                classes="ofsc_modal_message",
            )
            with Horizontal(classes="ofsc_modal_actions"):
                yield Button("Close", id="modal_close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "modal_close":
            self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


def _invalidate_model_cache(*, clear_areas: bool = True) -> None:
    import ofscraper.managers.manager as manager

    mm = manager.Manager.current_model_manager
    mm._all_subs_dict = {}
    mm.clear_scrape_queues()
    mm._ticked_on_cancel = []
    if clear_areas:
        import ofscraper.utils.actions as actions

        actions.remove_post_area()
        actions.remove_download_area()
        actions.remove_like_area()


def _format_site_scope(site_key: str, scope: str) -> str:
    site_label = {"onlyfans": "OnlyFans", "fansly": "Fansly"}.get(
        site_key, site_key.title()
    )
    scope_label = "this session" if scope == "session" else "profile default"
    return f"{site_label} ({scope_label})"


def _default_switch_site(site_key: str, scope: str = "session") -> None:
    import ofscraper.sites as sites
    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.settings as settings

    if scope == "profile":
        sites.write_profile_site(common_paths.get_profile_path(), site_key)
    sites.set_active_site(site_key)
    settings.update_settings()
    _invalidate_model_cache(clear_areas=True)


def _default_switch_profile(profile_name: str) -> None:
    import ofscraper.managers.manager as manager
    import ofscraper.sites as sites
    import ofscraper.utils.settings as settings

    manager.Manager.profile_manager.switch_profile(profile_name, permanent=False)
    sites.clear_session_site()
    settings.update_settings()
    _invalidate_model_cache(clear_areas=True)


class HomeScreen(Screen[ShellAction]):
    """Top-level workspace launcher with async creator loading and site/profile cache invalidation."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("1", "open_scrape", "Scrape"),
        Binding("2", "open_check", "Check"),
        Binding("3", "open_live", "Watch"),
        Binding("4", "open_manual", "Manual"),
        Binding("5", "open_tools", "Tools"),
        Binding("6", "open_settings", "Settings"),
        Binding("r", "refresh_creators", "Refresh"),
        Binding("s", "switch_site", "Site"),
        Binding("p", "switch_profile", "Profile"),
        Binding("?", "show_help", "Help"),
        Binding("q", "quit_shell", "Quit"),
        Binding("escape", "quit_shell", "Quit", show=False),
    ]

    def __init__(
        self,
        *,
        snapshot_loader: Callable[[], StatusSnapshot] = collect_status_snapshot,
        creators_loader: Callable[[], Sequence[CreatorRow]] | None = None,
        auth_loader: Callable[[], AuthSummary] = collect_auth_summary,
        site_switcher: Callable[..., None] = _default_switch_site,
        profile_switcher: Callable[[str], None] = _default_switch_profile,
        initial_banner: str = "",
        initial_banner_error: bool = False,
        run_builder_kwargs: dict[str, Any] | None = None,
        settings_kwargs: dict[str, Any] | None = None,
        tools_kwargs: dict[str, Any] | None = None,
        start_workspace: str | None = "scrape",
        update_checker: Callable[[], tuple[str, str] | None] | None = None,
        cached_creators_loader: Callable[[], Sequence[CreatorRow] | None] | None = None,
        cached_creators_saver: Callable[[Sequence[CreatorRow]], None] | None = None,
    ) -> None:
        """``start_workspace="scrape"`` opens the Run Builder over the launcher
        when the shell starts (with auth set up); Esc returns to the launcher.
        ``"auth"`` opens Auth & Profiles over it, for a login that was rejected.
        ``None`` starts on the launcher."""
        super().__init__()
        self._start_workspace = start_workspace
        self._snapshot_loader = snapshot_loader
        self._creators_loader = creators_loader or (lambda: ())
        self._auth_loader = auth_loader
        self._site_switcher = site_switcher
        self._profile_switcher = profile_switcher
        self._initial_banner = initial_banner
        self._initial_banner_error = initial_banner_error
        self._run_builder_kwargs = dict(run_builder_kwargs or {})
        self._settings_kwargs = dict(settings_kwargs or {})
        self._tools_kwargs = dict(tools_kwargs or {})
        self._update_checker = update_checker
        self._cached_creators_loader = cached_creators_loader
        self._cached_creators_saver = cached_creators_saver

        self._cached_creators: list[CreatorRow] | None = None
        self._active_run_builder: RunBuilderScreen | None = None
        self._active_watch_screen: WatchScreen | None = None

    def compose(self) -> ComposeResult:
        yield StatusBar(self._snapshot_loader())

        # not focusable: the arrows would scroll it instead of moving between buttons
        with VerticalScroll(id="home_root", can_focus=False):
            yield Static(_WORKSPACE_ASCII_BANNER, id="home_ascii_banner", markup=False)
            yield Static("OF-Scraper Workspace", id="home_title")
            yield Static("Choose a workspace.", id="home_subtitle")
            banner_cls = "-error" if self._initial_banner_error else ""
            if not self._initial_banner:
                banner_cls = "-hidden"
            yield Static(self._initial_banner, id="home_banner", classes=banner_cls)
            with Grid(id="home_nav_grid"):
                with Vertical(classes="home_card"):
                    yield Button("1. Scrape", id="nav_scrape", compact=True)
                    yield Static("Pick actions, areas, filters, and creators.", classes="home_card_desc")
                with Vertical(classes="home_card"):
                    yield Button("2. Check Mode", id="nav_check", compact=True)
                    yield Static("Check posts, messages, stories, or purchased items.", classes="home_card_desc")
                with Vertical(classes="home_card"):
                    yield Button("3. Watch", id="nav_live", compact=True)
                    yield Static("Watch creators for new posts, messages, and livestreams.", classes="home_card_desc")
                with Vertical(classes="home_card"):
                    yield Button("4. Manual URLs", id="nav_manual", compact=True)
                    yield Static("Paste OnlyFans or Fansly URLs and download directly.", classes="home_card_desc")
                with Vertical(classes="home_card"):
                    yield Button("5. Tools & Doctor", id="nav_tools", compact=True)
                    yield Static("Doctor checks, Verify Library, OF-DL import.", classes="home_card_desc")
                with Vertical(classes="home_card"):
                    yield Button("6. Settings & Auth", id="nav_settings", compact=True)
                    yield Static("Config, file naming preview, auth & profiles.", classes="home_card_desc")

        with Horizontal(id="home_footer_bar"):
            yield Button("Refresh", id="home_btn_refresh", compact=True)
            yield Button("Switch Site", id="home_btn_site", compact=True)
            yield Button("Switch Profile", id="home_btn_profile", compact=True)
            yield Button("Help", id="home_btn_help", compact=True)
            yield Button("Quit", id="home_btn_quit", compact=True)

        yield ResponsiveFooter()

    def on_mount(self) -> None:
        width = self.size.width or (self.app.size.width if self.app else COMPACT_WIDTH)
        height = self.size.height or (self.app.size.height if self.app else 0)
        self._sync_compact(width, height)
        if self._update_checker is not None:
            self._check_for_update()
        if self._start_workspace in ("scrape", "auth"):
            self.call_after_refresh(self._open_start_workspace)

    @work(thread=True)
    def _check_for_update(self) -> None:
        checker = self._update_checker
        if checker is None:
            return
        try:
            result = checker()
        except (OSError, ValueError, RuntimeError, KeyError):
            return
        if not result:
            return
        new_version, url = result
        self.app.call_from_thread(self._show_update_notice, new_version, url)

    def _show_update_notice(self, new_version: str, url: str) -> None:
        if not self.is_attached:
            return
        msg = f"New version of OF-Scraper available: {new_version} — {url}"
        if not self._initial_banner_error and not self._initial_banner:
            self._set_banner(msg, error=False)
        self.app.notify(msg, title="Update Available", severity="information", timeout=10)

    def _open_start_workspace(self) -> None:
        if self._start_workspace == "auth":
            self.notify(self._initial_banner, severity="error", markup=False)
            self._open_auth()
            return
        # without auth, the launcher stays up: Scrape would only send the
        # user to Settings & Auth
        ready, _summary = self._auth_is_ready()
        if not ready:
            return
        if self._initial_banner:
            # the banner is on the launcher, under the Run Builder
            self.notify(
                self._initial_banner,
                severity="error" if self._initial_banner_error else "information",
            )
        self.action_open_scrape()

    def on_resize(self, event: Resize) -> None:
        self._sync_compact(event.size.width, event.size.height)

    def _sync_compact(self, width: int, height: int = 0) -> None:
        grid = self.query_one("#home_nav_grid", Grid)
        grid.set_class(0 < width < COMPACT_WIDTH, "-compact")
        self.query_one("#home_footer_bar").set_class(0 < width < 70, "-narrow")
        hide_ascii = (0 < width < 96) or (0 < height < 30)
        self.query_one("#home_ascii_banner").set_class(hide_ascii, "-hidden")

    def _set_banner(self, message: str, *, error: bool = False) -> None:
        banner = self.query_one("#home_banner", Static)
        banner.update(message)
        banner.set_class(not bool(message), "-hidden")
        banner.set_class(error, "-error")

    def _refresh_status_bar(self) -> None:
        bar = self.query_one("#ofsc_status_bar", StatusBar)
        bar.update_snapshot(self._snapshot_loader())

    def _auth_is_ready(self) -> tuple[bool, AuthSummary]:
        summary = self._auth_loader()
        ready = auth_ready(summary)
        return ready, summary

    # --- Async creator loading (never blocks UI thread or starts InquirerPy/Rich Live) ---

    def _open_auth(self) -> None:
        def _on_closed(_saved: bool | None) -> None:
            if self._start_workspace == "auth":
                self._set_banner("")  # it said why this page opened
            self._refresh_status_bar()

        self.app.push_screen(
            SettingsEditorScreen(
                initial_tab="tab_auth",
                snapshot=self._snapshot_loader(),
                auth_loader=self._auth_loader,
                **self._settings_kwargs,
            ),
            _on_closed,
        )

    def _send_to_auth_unless_ready(self) -> tuple[bool, AuthSummary]:
        """(ready, summary); when auth isn't ready, says so and opens Auth & Profiles"""
        ready, summary = self._auth_is_ready()
        if not ready:
            self.notify(
                f"Auth for {summary.site} ({summary.profile}) is {summary.status_label}; "
                "opening Auth & Profiles.",
                severity="warning",
            )
            self._open_auth()
        return ready, summary

    def _load_stale_creators(self) -> list[CreatorRow]:
        if self._cached_creators_loader is None:
            return []
        try:
            rows = self._cached_creators_loader()
        except (OSError, ValueError):
            return []
        return list(rows) if rows else []

    def _open_run_builder(self, *, initial_config: RunConfig | None = None) -> None:
        ready, summary = self._send_to_auth_unless_ready()
        if not ready:
            return

        is_fansly = summary.site_key == "fansly"
        initial = (
            list(self._cached_creators)
            if self._cached_creators is not None
            else self._load_stale_creators()
        )
        screen = RunBuilderScreen(
            initial,
            initial_config=initial_config,
            snapshot=self._snapshot_loader(),
            is_fansly=is_fansly,
            loading=not initial and self._cached_creators is None,
            site_switch_callback=self.action_switch_site,
            profile_switch_callback=self.action_switch_profile,
            **self._run_builder_kwargs,
        )
        self._active_run_builder = screen

        def _on_done(result: RunBuilderResult | None) -> None:
            self._active_run_builder = None
            if result is not None:
                self.dismiss(ShellAction(kind="run", run_result=result))

        self.app.push_screen(screen, _on_done)
        if self._cached_creators is None:
            self._fetch_creators_worker()

    @work(thread=True, exclusive=True, group="creators")
    def _fetch_creators_worker(self) -> None:
        import ofscraper.utils.events as events

        def _on_progress(*, loaded: int = 0, total: int = 0) -> None:
            self.app.call_from_thread(self._update_creators_progress, loaded, total)

        events.subscribe("creators_progress", _on_progress)
        try:
            rows = list(self._creators_loader())
        except SystemExit as exc:  # the login was rejected and no one can be asked
            self.app.call_from_thread(self._finish_creators_load, None, f"the run stopped (exit code {exc.code})")
            return
        except Exception as exc:  # noqa: BLE001 - shown on the screen; raising here would end the whole TUI
            self.app.call_from_thread(self._finish_creators_load, None, f"{type(exc).__name__}: {exc}")
            return
        finally:
            events.unsubscribe("creators_progress", _on_progress)
        self.app.call_from_thread(self._finish_creators_load, rows, None)

    def _update_creators_progress(self, loaded: int, total: int) -> None:
        if not self.is_attached:
            return
        for active in (self._active_run_builder, self._active_watch_screen):
            if active is not None and active.is_attached and hasattr(active, "set_load_progress"):
                active.set_load_progress(loaded, total)

    def _finish_creators_load(
        self,
        rows: list[CreatorRow] | None,
        error: str | None,
    ) -> None:
        if not self.is_attached:
            return
        if error is not None or rows is None:
            self._set_banner("")
            for active in (self._active_run_builder, self._active_watch_screen):
                if active is not None and active.is_attached:
                    active.set_loading(False)
            self.notify(f"Could not load creators: {error}", severity="error")
            return
        self._cached_creators = rows
        if self._cached_creators_saver is not None:
            try:
                self._cached_creators_saver(rows)
            except (OSError, ValueError):
                pass
        noun = "creator" if len(rows) == 1 else "creators"
        self._set_banner(f"Loaded {len(rows)} {noun}.")
        for active in (self._active_run_builder, self._active_watch_screen):
            if active is not None and active.is_attached:
                active.set_creators(rows)

    def action_refresh_creators(self) -> None:
        self._cached_creators = None
        ready, summary = self._auth_is_ready()
        if not ready:
            self._set_banner(
                f"Cannot refresh creators: auth is {summary.status_label}.",
                error=True,
            )
            return
        self._set_banner("Refreshing creators...")
        self._fetch_creators_worker()

    # --- Navigation actions ---

    def action_open_scrape(self) -> None:
        self._open_run_builder(initial_config=RunConfig(mode="scrape"))

    def action_open_check(self) -> None:
        ready, summary = self._auth_is_ready()
        if ready and summary.site_key == "fansly":
            self.notify("Check tables are OnlyFans-only.", severity="warning")
            return
        self._open_run_builder(initial_config=RunConfig(mode="check", check_area="posts"))

    def action_open_live(self) -> None:
        ready, summary = self._send_to_auth_unless_ready()
        if not ready:
            return
        is_fansly = summary.site_key == "fansly"
        initial = (
            list(self._cached_creators)
            if self._cached_creators is not None
            else self._load_stale_creators()
        )
        screen = WatchScreen(
            initial,
            initial_config=default_watch_config(),
            snapshot=self._snapshot_loader(),
            is_fansly=is_fansly,
            loading=not initial and self._cached_creators is None,
        )
        self._active_watch_screen = screen

        def _on_done(cfg: WatchConfig | None) -> None:
            self._active_watch_screen = None
            if cfg is not None:
                self.dismiss(ShellAction(kind="watch", watch_config=cfg))

        self.app.push_screen(screen, _on_done)
        if self._cached_creators is None:
            self._fetch_creators_worker()

    action_open_watch = action_open_live

    def action_open_manual(self) -> None:
        self.app.push_screen(
            ToolsDiagnosticsScreen(
                initial_tab="tab_manual",
                snapshot=self._snapshot_loader(),
                **self._tools_kwargs,
            )
        )

    def action_open_tools(self) -> None:
        self.app.push_screen(
            ToolsDiagnosticsScreen(
                initial_tab="tab_doctor",
                snapshot=self._snapshot_loader(),
                open_auth_callback=lambda: self.app.push_screen(
                    SettingsEditorScreen(
                        initial_tab="tab_auth",
                        snapshot=self._snapshot_loader(),
                        auth_loader=self._auth_loader,
                        **self._settings_kwargs,
                    )
                ),
                **self._tools_kwargs,
            )
        )

    def action_open_settings(self) -> None:
        def _on_closed(_saved: bool | None) -> None:
            self._cached_creators = None
            self._refresh_status_bar()

        self.app.push_screen(
            SettingsEditorScreen(
                initial_tab="tab_general",
                snapshot=self._snapshot_loader(),
                auth_loader=self._auth_loader,
                **self._settings_kwargs,
            ),
            _on_closed,
        )

    def _sync_active_run_builder_after_switch(self) -> None:
        ready, summary = self._auth_is_ready()
        snapshot = self._snapshot_loader()
        is_fansly = summary.site_key == "fansly"
        needs_fetch = False
        for active in (self._active_run_builder, self._active_watch_screen):
            if active is None or not active.is_attached:
                continue
            active.update_context(snapshot, is_fansly=is_fansly)
            active.set_creators([])
            if ready:
                active.set_loading(True)
                needs_fetch = True
        if needs_fetch:
            self._fetch_creators_worker()

    def action_switch_site(self) -> None:
        summary = self._auth_loader()

        def _on_chosen(selection: tuple[str, str] | None) -> None:
            if not selection:
                return
            site_key, scope = selection
            try:
                self._site_switcher(site_key, scope)
            except TypeError:
                self._site_switcher(site_key)
            self._cached_creators = None
            self._refresh_status_bar()
            self._sync_active_run_builder_after_switch()
            self.notify(f"Switched active site to {_format_site_scope(site_key, scope)}.")

        self.app.push_screen(
            SiteSwitchModal(current_site=summary.site_key),
            _on_chosen,
        )

    def action_switch_profile(self) -> None:
        summary = self._auth_loader()
        choices = [(p, p) for p in summary.profiles]

        def _on_chosen(profile_name: str | None) -> None:
            if not profile_name:
                return
            self._profile_switcher(profile_name)
            self._cached_creators = None
            self._refresh_status_bar()
            self._sync_active_run_builder_after_switch()
            self.notify(f"Switched active profile to {profile_name}.")

        self.app.push_screen(
            ChoiceModal(
                "Switch Active Profile",
                choices,
                current=summary.profile,
            ),
            _on_chosen,
        )

    def action_show_help(self) -> None:
        self.app.push_screen(HelpModal())

    def action_quit_shell(self) -> None:
        self.dismiss(ShellAction(kind="quit"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "nav_scrape":
            self.action_open_scrape()
        elif bid == "nav_check":
            self.action_open_check()
        elif bid == "nav_live":
            self.action_open_live()
        elif bid == "nav_manual":
            self.action_open_manual()
        elif bid == "nav_tools":
            self.action_open_tools()
        elif bid == "nav_settings":
            self.action_open_settings()
        elif bid == "home_btn_refresh":
            self.action_refresh_creators()
        elif bid == "home_btn_site":
            self.action_switch_site()
        elif bid == "home_btn_profile":
            self.action_switch_profile()
        elif bid == "home_btn_help":
            self.action_show_help()
        elif bid == "home_btn_quit":
            self.action_quit_shell()


class OFScraperApp(LogCrashesMixin, ArrowKeysApp, App[ShellAction | None]):
    """Unified Textual application shell for ``ofscraper`` with no arguments."""

    CSS = HOME_SHELL_CSS
    TITLE = "OF-Scraper"
    BINDINGS: ClassVar[list[Binding]] = [
        Binding("?", "toggle_help", "Help", show=False),
    ]

    def __init__(self, **home_kwargs: Any) -> None:
        super().__init__()
        self._home_kwargs = home_kwargs

    def on_mount(self) -> None:
        self.push_screen(HomeScreen(**self._home_kwargs), self.exit)

    def action_toggle_help(self) -> None:
        if isinstance(self.screen, HelpModal):
            self.screen.dismiss(None)
        else:
            self.push_screen(HelpModal())


def launch_home_shell(**kwargs: Any) -> ShellAction | None:
    """Launch the unified OF-Scraper TUI shell and return the chosen :class:`ShellAction`."""
    require_tui("OF-Scraper Home Shell")
    if "update_checker" not in kwargs:
        import ofscraper.utils.logs.logs as logs

        kwargs["update_checker"] = logs.fetch_newer_version
    app = OFScraperApp(**kwargs)
    return app.run()
