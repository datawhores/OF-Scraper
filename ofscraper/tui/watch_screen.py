"""Dedicated Watch TUI screen for monitoring new posts, messages, and livestreams.

Import this module lazily when launching the TUI so ``textual`` is never loaded
during cold CLI imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any, ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Resize
from textual.screen import Screen
from textual.widgets import Button, Checkbox, DataTable, Input, Select, Static

from ofscraper.classes.table.sections.table import DataTableExtended
from ofscraper.tui.arrow_keys import ArrowKeysApp
from ofscraper.tui.errors import LogCrashesMixin
from ofscraper.tui.guard import require_tui
from ofscraper.tui.run_config import (
    MEDIATYPE_CHOICES,
    CreatorFilterState,
    CreatorRow,
    filter_and_sort_creators,
)
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot
from ofscraper.tui.theme import COMPACT_WIDTH, SHARED_TUI_CSS
from ofscraper.tui.watch_config import (
    WatchConfig,
    build_watch_cli_command,
    default_watch_config,
    validate_watch_config,
)
from ofscraper.tui.widgets import ResponsiveFooter, StatusBar

WATCH_SCREEN_CSS = (
    SHARED_TUI_CSS
    + """
#watch_root {
    height: 1fr;
    width: 100%;
    layout: vertical;
}

#watch_body {
    height: 1fr;
    width: 100%;
    layout: horizontal;
}

#watch_body.-compact {
    layout: vertical;
}

#watch_left_pane {
    width: 44;
    min-width: 32;
    max-width: 50;
    height: 1fr;
    padding: 0 1;
    border-right: solid $panel;
}

#watch_body.-compact #watch_left_pane {
    width: 100%;
    max-width: 100%;
    height: auto;
    border-right: none;
    border-bottom: solid $panel;
}

#watch_right_pane {
    width: 1fr;
    height: 1fr;
    padding: 0 1;
    layout: vertical;
}

.watch_section_title {
    color: $primary;
    text-style: bold;
    margin-top: 1;
    margin-bottom: 0;
}

.watch_hint {
    color: $text-muted;
    margin-bottom: 1;
}

.watch_row {
    height: auto;
    width: 100%;
    align-vertical: middle;
}

.watch_row Checkbox {
    margin-right: 1;
}

/* their own height, not a share of the space left: the pane scrolls instead */
#watch_mediatypes_box,
#watch_live_options_box,
#watch_mark_read_box {
    height: auto;
}

#watch_mediatypes_box Checkbox {
    border: none;
    padding: 0;
    margin: 0 2 0 0;
}

.watch_row Button {
    margin-right: 1;
}

#watch_scope_banner {
    height: auto;
    padding: 0 1;
    margin-bottom: 1;
    background: $panel;
    color: $accent;
}

#watch_scope_banner.-hidden {
    display: none;
}

#watch_creator_controls {
    height: auto;
    width: 100%;
    margin-bottom: 1;
    align-vertical: middle;
}

#watch_search {
    width: 1fr;
    min-width: 16;
    margin-right: 1;
}

#watch_status_filter {
    width: 14;
    margin-right: 1;
}

#watch_creator_table {
    height: 1fr;
    width: 100%;
}

#watch_cli_preview {
    height: auto;
    padding: 0 1;
    margin-top: 1;
    background: $surface;
    color: $text-muted;
}

#watch_error_box {
    height: auto;
    padding: 0 1;
    margin-top: 1;
    background: $error 25%;
    color: $error;
}

#watch_error_box.-hidden {
    display: none;
}

#watch_action_bar {
    height: auto;
    width: 100%;
    padding: 0 1;
    background: $surface;
    border-top: solid $panel;
    align-vertical: middle;
}

#watch_action_bar Button {
    margin-right: 1;
}

#watch_fansly_interval_row.-hidden,
#watch_live_options_box.-hidden,
#watch_mediatypes_box.-hidden,
#watch_live_view.-hidden,
#watch_mark_read_box.-hidden {
    display: none;
}

#watch_fansly_interval {
    width: 10;
}
"""
)


class WatchScreen(Screen[WatchConfig | None]):
    """Interactive screen to configure and start a Watch session."""

    # on_mount picks the first focus
    AUTO_FOCUS = ""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("ctrl+r", "start_watch", "Start Watching"),
        Binding("/", "focus_search", "Search"),
        Binding("space", "toggle_creator", "Toggle", show=False),
        Binding("escape", "go_back", "Back"),
        Binding("q", "go_back", "Back", show=False),
    ]

    def __init__(
        self,
        creators: Sequence[CreatorRow] = (),
        *,
        initial_config: WatchConfig | None = None,
        snapshot: StatusSnapshot | None = None,
        is_fansly: bool = False,
        loading: bool = False,
    ) -> None:
        super().__init__()
        self._creators: list[CreatorRow] = list(creators)
        self._config: WatchConfig = initial_config or WatchConfig()
        self._snapshot: StatusSnapshot = snapshot or collect_status_snapshot()
        self._is_fansly: bool = is_fansly
        self._loading: bool = loading
        self._selected: set[str] = set(self._config.usernames)
        self._filter = CreatorFilterState()
        self._status_filter: str = "all"
        self._visible_rows: list[CreatorRow] = []
        self._syncing_widgets: bool = False
        self._mounted: bool = False
        self._load_progress_text: str = ""

    def compose(self) -> ComposeResult:
        yield StatusBar(self._snapshot)

        with Vertical(id="watch_root"):
            with Horizontal(id="watch_body"):
                # not focusable: the arrows would scroll it instead of moving between the options
                with VerticalScroll(id="watch_left_pane", can_focus=False):
                    yield Static("Who to watch", classes="watch_section_title")
                    yield Select(
                        [
                            ("All active creators", "all"),
                            ("Selected creators", "selected"),
                        ],
                        value=self._config.creator_scope,
                        allow_blank=False,
                        id="watch_scope_select",
                    )

                    yield Static("What to watch for", classes="watch_section_title")
                    yield Static("Only what's new after you start, not older posts.", id="watch_only_new")
                    yield Checkbox(
                        "New Posts (timeline & unlocked)",
                        value=self._config.watch_posts,
                        id="watch_area_posts",
                    )
                    yield Checkbox(
                        "New Messages (incoming DMs)",
                        value=self._config.watch_messages,
                        id="watch_area_messages",
                    )
                    yield Checkbox(
                        "Livestreams (record broadcasts)",
                        value=self._config.watch_live,
                        id="watch_area_live",
                    )

                    with Vertical(id="watch_mediatypes_box"):
                        yield Static("Media types (posts & messages)", classes="watch_section_title")
                        with Horizontal(classes="watch_row"):
                            for mt in MEDIATYPE_CHOICES:
                                yield Checkbox(
                                    mt,
                                    value=mt in self._config.mediatypes,
                                    id=f"watch_mt_{mt.lower()}",
                                )
                        with Horizontal(classes="watch_row"):
                            yield Button("All media", id="watch_mt_all", compact=True)
                            yield Button("Clear", id="watch_mt_none", compact=True)

                    with Vertical(id="watch_live_options_box"):
                        yield Static("Livestream options", classes="watch_section_title")
                        yield Checkbox(
                            "Save live chat",
                            value=self._config.live_chat,
                            id="watch_live_chat",
                        )
                        # OnlyFans only: _sync_ui hides it, and the one below, on Fansly
                        yield Checkbox(
                            "Watch in VLC while recording",
                            value=self._config.live_view,
                            id="watch_live_view",
                        )

                    with Vertical(id="watch_mark_read_box"):
                        yield Checkbox(
                            "Mark watched chats as read",
                            value=self._config.mark_read,
                            id="watch_mark_read",
                        )

                    with Horizontal(id="watch_fansly_interval_row", classes="watch_row"):
                        yield Static("Check every (min): ")
                        yield Input(
                            value=str(self._config.fansly_interval_minutes),
                            id="watch_fansly_interval",
                            placeholder="30",
                        )

                    yield Static("CLI preview", classes="watch_section_title")
                    yield Static("", id="watch_cli_preview", markup=False)
                    yield Static("", id="watch_error_box", classes="-hidden", markup=False)

                with Vertical(id="watch_right_pane"):
                    yield Static("Creators", classes="watch_section_title")
                    yield Static(
                        "Watching all active creators. Pick any creator below to switch to Selected creators.",
                        id="watch_scope_banner",
                    )
                    with Horizontal(id="watch_creator_controls"):
                        yield Input(placeholder="Search creators... (/)", id="watch_search")
                        yield Select(
                            [("All", "all"), ("Active", "active"), ("Expired", "expired")],
                            value="all",
                            allow_blank=False,
                            id="watch_status_filter",
                        )
                        yield Button("Select Visible", id="watch_select_all", compact=True)
                        yield Button("Clear", id="watch_clear_all", compact=True)
                    yield DataTableExtended(id="watch_creator_table", cursor_type="row")

            with Horizontal(id="watch_action_bar"):
                yield Button("Start Watching (Ctrl+R)", id="watch_btn_start", variant="primary", compact=True)
                yield Button("Back (Esc)", id="watch_btn_back", compact=True)
                yield Static("", id="watch_summary_label")

        yield ResponsiveFooter()

    def on_mount(self) -> None:
        table = self.query_one("#watch_creator_table", DataTableExtended)
        table.add_column("Sel", key="sel", width=5)
        table.add_column("Creator", key="username")
        table.add_column("Status", key="status", width=9)
        table.add_column("Price", key="price", width=9)
        table.add_column("Lists", key="lists")
        width = self.size.width or (self.app.size.width if self.app else COMPACT_WIDTH)
        self._sync_compact(width)
        # not the dropdown above it, which opens on Down. AUTO_FOCUS would scroll
        # the pane to it before there is a layout, and hide that dropdown
        self.set_focus(self.query_one("#watch_area_posts"), scroll_visible=False)
        self._mounted = True
        self._refresh_table()
        self._sync_ui()

    def on_resize(self, event: Resize) -> None:
        self._sync_compact(event.size.width)

    def _sync_compact(self, width: int) -> None:
        self.query_one("#watch_body").set_class(0 < width < COMPACT_WIDTH, "-compact")

    # --- Async creator loading hooks (used by HomeScreen) ---

    def set_creators(self, rows: Sequence[CreatorRow]) -> None:
        self._creators = list(rows)
        self._loading = False
        self._load_progress_text = ""
        self._refresh_table()
        self._sync_ui()

    def set_loading(self, loading: bool) -> None:
        self._loading = loading
        if not loading:
            self._load_progress_text = ""
        self._sync_ui()

    def set_load_progress(self, loaded: int, total: int) -> None:
        self._load_progress_text = (
            f"Loading creators... {loaded}/{total}"
            if total > 0
            else f"Loading creators... {loaded}"
        )
        if not self.is_attached or not self._mounted:
            return
        self.query_one("#watch_summary_label", Static).update(self._load_progress_text)

    def update_context(self, snapshot: StatusSnapshot, *, is_fansly: bool) -> None:
        """Refresh status bar and site-specific controls after a site/profile switch."""
        self._snapshot = snapshot
        self._is_fansly = is_fansly
        if not self.is_attached:
            return
        self.query_one("#ofsc_status_bar", StatusBar).update_snapshot(snapshot)
        self._selected.clear()
        self._sync_ui()

    # --- State sync ---

    def _current_config(self) -> WatchConfig:
        scope_raw = self.query_one("#watch_scope_select", Select).value
        scope = "selected" if scope_raw == "selected" else "all"
        watch_posts = self.query_one("#watch_area_posts", Checkbox).value
        watch_messages = self.query_one("#watch_area_messages", Checkbox).value
        watch_live = self.query_one("#watch_area_live", Checkbox).value
        mts = tuple(
            mt
            for mt in MEDIATYPE_CHOICES
            if self.query_one(f"#watch_mt_{mt.lower()}", Checkbox).value
        )
        live_chat = self.query_one("#watch_live_chat", Checkbox).value
        live_view = (
            self.query_one("#watch_live_view", Checkbox).value
            if not self._is_fansly
            else False
        )
        mark_read = (
            self.query_one("#watch_mark_read", Checkbox).value
            if not self._is_fansly
            else False
        )
        if self._is_fansly and (watch_posts or watch_messages):
            raw_interval = self.query_one("#watch_fansly_interval", Input).value.strip()
            try:
                interval = int(raw_interval) if raw_interval else 30
            except ValueError:
                interval = 0
        else:
            interval = 30
        in_table = [r.username for r in self._creators if r.username in self._selected]
        table_names = {r.username for r in self._creators}
        extra = sorted(u for u in self._selected if u not in table_names)
        ordered_names = tuple(in_table + extra)
        return replace(
            self._config,
            creator_scope=scope,
            usernames=ordered_names,
            watch_posts=watch_posts,
            watch_messages=watch_messages,
            watch_live=watch_live,
            mediatypes=mts,
            live_chat=live_chat,
            live_view=live_view,
            mark_read=mark_read,
            fansly_interval_minutes=interval,
        )

    def _sync_ui(self) -> None:
        if not self._mounted:
            return
        cfg = self._current_config()
        self._config = cfg

        self.query_one("#watch_mediatypes_box").set_class(not cfg.watches_content, "-hidden")
        self.query_one("#watch_live_options_box").set_class(not cfg.watch_live, "-hidden")
        self.query_one("#watch_live_view").set_class(self._is_fansly, "-hidden")
        self.query_one("#watch_mark_read_box").set_class(self._is_fansly, "-hidden")
        self.query_one("#watch_fansly_interval_row").set_class(
            not (self._is_fansly and cfg.watches_content), "-hidden"
        )
        self.query_one("#watch_scope_banner").set_class(cfg.creator_scope != "all", "-hidden")

        self.query_one("#watch_cli_preview", Static).update(
            build_watch_cli_command(cfg, is_fansly=self._is_fansly)
        )

        errors = validate_watch_config(cfg, is_fansly=self._is_fansly)
        err_box = self.query_one("#watch_error_box", Static)
        if errors:
            err_box.update("\n".join(errors))
            err_box.remove_class("-hidden")
        else:
            err_box.update("")
            err_box.add_class("-hidden")

        start_btn = self.query_one("#watch_btn_start", Button)
        start_btn.disabled = bool(errors)

        summary = self.query_one("#watch_summary_label", Static)
        if self._loading:
            summary.update(self._load_progress_text or "Loading creators...")
        elif cfg.creator_scope == "all":
            total_active = sum(1 for r in self._creators if r.active)
            count_note = f" ({total_active} active)" if self._creators else ""
            summary.update(f"All active creators{count_note}")
        else:
            n = len(self._selected)
            noun = "creator" if n == 1 else "creators"
            summary.update(f"{n} {noun} selected")

    def _refresh_table(self) -> None:
        if not self._mounted:
            return
        table = self.query_one("#watch_creator_table", DataTableExtended)
        cursor_row = table.cursor_row
        table.clear()
        filtered = filter_and_sort_creators(self._creators, self._filter)
        if self._status_filter == "active":
            filtered = [r for r in filtered if r.active]
        elif self._status_filter == "expired":
            filtered = [r for r in filtered if not r.active]
        self._visible_rows = filtered
        for row in self._visible_rows:
            mark = (
                Text("[x]", style="bold green")
                if row.username in self._selected
                else Text("[ ]", style="dim")
            )
            table.add_row(
                mark,
                row.username,
                row.status_label,
                row.price_label,
                row.lists_label,
                key=row.username,
            )
        if self._visible_rows and 0 <= cursor_row < len(self._visible_rows):
            table.move_cursor(row=cursor_row)

    def _toggle_username(self, username: str) -> None:
        if username in self._selected:
            self._selected.remove(username)
        else:
            self._selected.add(username)
        # Picking a creator automatically switches scope to "selected"
        scope_sel = self.query_one("#watch_scope_select", Select)
        if scope_sel.value != "selected":
            self._syncing_widgets = True
            try:
                scope_sel.value = "selected"
            finally:
                self._syncing_widgets = False
        self._refresh_table()
        self._sync_ui()

    # --- Events ---

    def on_checkbox_changed(self, _event: Checkbox.Changed) -> None:
        if not self._syncing_widgets:
            self._sync_ui()

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._syncing_widgets:
            return
        if event.select.id == "watch_status_filter":
            self._status_filter = str(event.value or "all")
            self._refresh_table()
        self._sync_ui()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "watch_search":
            self._filter = replace(self._filter, query=event.value)
            self._refresh_table()
        elif event.input.id == "watch_fansly_interval":
            self._sync_ui()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id != "watch_creator_table":
            return
        row_key = event.row_key.value
        if isinstance(row_key, str) and row_key:
            self._toggle_username(row_key)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "watch_btn_start":
            self.action_start_watch()
        elif bid == "watch_btn_back":
            self.action_go_back()
        elif bid == "watch_mt_all":
            self._set_all_mediatypes(True)
        elif bid == "watch_mt_none":
            self._set_all_mediatypes(False)
        elif bid == "watch_select_all":
            for row in self._visible_rows:
                self._selected.add(row.username)
            scope_sel = self.query_one("#watch_scope_select", Select)
            self._syncing_widgets = True
            try:
                scope_sel.value = "selected"
            finally:
                self._syncing_widgets = False
            self._refresh_table()
            self._sync_ui()
        elif bid == "watch_clear_all":
            self._selected.clear()
            self._refresh_table()
            self._sync_ui()

    def _set_all_mediatypes(self, enabled: bool) -> None:
        self._syncing_widgets = True
        try:
            for mt in MEDIATYPE_CHOICES:
                self.query_one(f"#watch_mt_{mt.lower()}", Checkbox).value = enabled
        finally:
            self._syncing_widgets = False
        self._sync_ui()

    # --- Actions ---

    def action_focus_search(self) -> None:
        self.query_one("#watch_search", Input).focus()

    def action_toggle_creator(self) -> None:
        table = self.query_one("#watch_creator_table", DataTableExtended)
        if not table.has_focus or not self._visible_rows:
            return
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_rows):
            self._toggle_username(self._visible_rows[idx].username)

    def action_start_watch(self) -> None:
        cfg = self._current_config()
        errors = validate_watch_config(cfg, is_fansly=self._is_fansly)
        if errors:
            self._sync_ui()
            return
        self.dismiss(cfg)

    def action_go_back(self) -> None:
        self.dismiss(None)


class WatchApp(LogCrashesMixin, ArrowKeysApp, App[WatchConfig | None]):
    """Standalone Textual app wrapper for :class:`WatchScreen`."""

    CSS = WATCH_SCREEN_CSS
    TITLE = "OF-Scraper Watch"

    def __init__(self, creators: Sequence[CreatorRow] = (), **kwargs: Any) -> None:
        super().__init__()
        self._creators = creators
        self._screen_kwargs = kwargs

    def on_mount(self) -> None:
        self.push_screen(
            WatchScreen(self._creators, **self._screen_kwargs),
            self.exit,
        )


def launch_watch_screen(
    creators: Sequence[CreatorRow] = (),
    *,
    initial_config: WatchConfig | None = None,
    snapshot: StatusSnapshot | None = None,
    is_fansly: bool = False,
) -> WatchConfig | None:
    """Launch the standalone Watch TUI screen and return the chosen :class:`WatchConfig`."""
    require_tui()
    app = WatchApp(
        creators,
        initial_config=initial_config or default_watch_config(),
        snapshot=snapshot or collect_status_snapshot(),
        is_fansly=is_fansly,
    )
    return app.run()
