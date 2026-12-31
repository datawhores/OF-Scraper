"""Interactive Run Builder Textual screen and standalone app.

Import this module lazily when launching the TUI so ``textual`` is never loaded
during cold CLI imports.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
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
    ACTION_CHOICES,
    AREA_CHOICES,
    CHECK_AREA_CHOICES,
    FULL_RESCAN_AFTER,
    MEDIATYPE_CHOICES,
    METADATA_MODE_CHOICES,
    CreatorFilterState,
    CreatorRow,
    RunConfig,
    build_cli_argv,
    build_cli_command,
    filter_and_sort_creators,
    load_presets,
    run_config_from_preset,
    save_preset,
    validate_run_config,
)
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot
from ofscraper.tui.theme import COMPACT_WIDTH, SHARED_TUI_CSS
from ofscraper.tui.widgets import (
    ChoiceModal,
    ResponsiveFooter,
    StatusBar,
    TextInputModal,
)

RUN_BUILDER_CSS = (
    SHARED_TUI_CSS
    + """
#rb_root {
    height: 1fr;
    width: 100%;
    layout: vertical;
}

#rb_nav_bar {
    height: auto;
    width: 100%;
    padding: 0 1;
    background: $surface;
    border-bottom: solid $panel;
    layout: horizontal;
}

#rb_nav_bar Button {
    min-width: 6;
    margin-right: 1;
}

#rb_body {
    height: 1fr;
    width: 100%;
    layout: horizontal;
}

#rb_body.-compact {
    layout: vertical;
}

#rb_left_pane {
    width: 40;
    min-width: 30;
    max-width: 46;
    height: 1fr;
    padding: 0 1;
    border-right: solid $panel;
}

#rb_body.-compact #rb_left_pane {
    width: 100%;
    max-width: 100%;
    height: 1fr;
    border-right: none;
    border-bottom: solid $panel;
}

#rb_right_pane {
    width: 1fr;
    height: 1fr;
    padding: 0 1;
    layout: vertical;
}

.rb_section_title {
    text-style: bold;
    color: $primary;
    margin-top: 1;
    height: auto;
}

.rb_mode_group {
    height: auto;
    width: 100%;
    layout: vertical;
}

.rb_mode_group.-hidden {
    display: none;
}

.rb_checkbox_row {
    height: auto;
    layout: horizontal;
    width: 100%;
}

.rb_checkbox_row Checkbox {
    width: 1fr;
    height: auto;
    padding: 0;
    border: none;
}

.rb_input_row {
    height: auto;
    layout: horizontal;
    width: 100%;
    margin-top: 1;
}

.rb_input_row Input {
    width: 1fr;
    margin-right: 1;
}

#rb_mode_select, #rb_metadata_mode_select, #rb_check_area_select, #rb_restricted_select {
    margin-top: 1;
    width: 100%;
}

#rb_check_hint {
    height: auto;
    color: $warning;
}

#rb_check_hint.-hidden {
    display: none;
}

#rb_filter_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-top: 1;
    margin-bottom: 1;
}

#rb_search {
    width: 1fr;
    min-width: 14;
    margin-right: 1;
}

.rb_filter_btn {
    min-width: 4;
    margin-left: 1;
}

.rb_filter_btn.-on {
    background: $primary;
    color: $text;
    text-style: bold;
}

#rb_bulk_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-bottom: 1;
    align-vertical: middle;
}

#rb_selection_count {
    width: 1fr;
    height: auto;
    color: $text-muted;
}

.rb_bulk_btn {
    min-width: 5;
    margin-left: 1;
}

#rb_creator_table {
    height: 1fr;
    width: 100%;
}

#rb_bottom_bar {
    height: auto;
    width: 100%;
    padding: 0 1;
    border-top: solid $primary;
    background: $surface;
    layout: vertical;
}

#rb_cmd_preview {
    height: auto;
    max-height: 2;
    overflow: hidden;
    width: 100%;
    padding: 0 1;
    margin-top: 1;
    background: $panel;
    color: $accent;
}

#rb_cmd_preview.-short {
    max-height: 1;
    margin-top: 0;
}

#rb_validation_msg {
    height: auto;
    color: $error;
    margin-top: 1;
}

#rb_validation_msg.-hidden {
    display: none;
}

#rb_opt_scrape_paid.-hidden {
    display: none;
}

#rb_action_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-top: 1;
    margin-bottom: 1;
}

#rb_action_bar.-narrow {
    layout: grid;
    grid-size: 3;
    grid-gutter: 0 1;
}

#rb_action_bar Button {
    min-width: 6;
    margin-right: 1;
}

#rb_action_bar.-narrow Button {
    width: 100%;
    margin-right: 0;
}
"""
)

_ACTION_LABELS: dict[str, str] = {
    "download": "Download",
    "like": "Like",
    "unlike": "Unlike",
}

_AREA_LABELS: dict[str, str] = {
    "Timeline": "Timeline",
    "Messages": "Messages",
    "Purchased": "Purchased",
    "Stories": "Stories",
    "Highlights": "Highlights",
    "Pinned": "Pinned",
    "Archived": "Archived",
    "Streams": "Streams",
    "Labels": "Labels",
}

_MODE_OPTIONS: list[tuple[str, str]] = [
    ("Scrape", "scrape"),
    ("Metadata", "metadata"),
    ("Check Table", "check"),
]

_METADATA_MODE_OPTIONS: list[tuple[str, str]] = [
    (m.title(), m) for m in METADATA_MODE_CHOICES
]

_CHECK_AREA_LABELS: dict[str, str] = {
    "posts": "Posts",
    "messages": "Messages",
    "stories": "Stories",
    "paid": "Purchased",
}

_CHECK_AREA_OPTIONS: list[tuple[str, str]] = [
    (_CHECK_AREA_LABELS.get(a, a.title()), a) for a in CHECK_AREA_CHOICES
]

_RESTRICTED_OPTIONS: list[tuple[str, str]] = [
    ("Any", "any"),
    ("Skip", "skip"),
    ("Only", "only"),
]

_TABLE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("selected", "✓"),
    ("username", "Username"),
    ("status", "Status"),
    ("price", "Price"),
    ("renewal", "Auto-Renew"),
    ("restricted", "Restricted"),
    ("lists", "Lists"),
)


# filter button id -> its label and the CreatorFilterState field it turns on
_FILTER_BUTTONS: dict[str, tuple[str, str]] = {
    "rb_flt_active": ("Active", "active_only"),
    "rb_flt_free": ("Free", "free_only"),
    "rb_flt_paid": ("Paid", "paid_only"),
    "rb_flt_renew": ("Auto-Renew", "renew_only"),
}


def _format_cmd_preview(cfg: RunConfig) -> str:
    argv = build_cli_argv(cfg)
    if not argv:
        return "ofscraper"
    if len(cfg.usernames) <= 3:
        return "ofscraper " + " ".join(shlex.quote(tok) for tok in argv)
    short_users = f"{','.join(cfg.usernames[:3])} (+{len(cfg.usernames) - 3} more)"
    parts: list[str] = []
    if cfg.mode == "scrape":
        replaced = False
        for tok in argv:
            if tok.startswith("--usernames="):
                if not replaced:
                    parts.append(f"--usernames={short_users}")
                    replaced = True
                continue
            parts.append(shlex.quote(tok))
    else:
        full_users = ",".join(cfg.usernames)
        for tok in argv:
            parts.append(short_users if tok == full_users else shlex.quote(tok))
    return "ofscraper " + " ".join(parts)


@dataclass(frozen=True, slots=True)
class RunBuilderResult:
    """Result returned when the user clicks Run or Dry Run."""

    config: RunConfig
    dry_run: bool = False


class RunBuilderScreen(Screen[RunBuilderResult | None]):
    """Interactive Run Builder screen with mode/config controls, creator table, and live CLI preview."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("/", "focus_search", "Search"),
        Binding("space", "toggle_highlighted", "Toggle", show=True),
        Binding("ctrl+r", "run_now", "Run"),
        Binding("escape", "cancel", "Main Menu"),
        Binding("q", "cancel", "Main Menu", show=False),
    ]

    def __init__(
        self,
        creators: Sequence[CreatorRow],
        *,
        initial_config: RunConfig | None = None,
        snapshot: StatusSnapshot | None = None,
        is_fansly: bool = False,
        loading: bool = False,
        presets_loader: Callable[[], dict[str, dict[str, Any]]] = load_presets,
        preset_saver: Callable[[str, RunConfig], None] = save_preset,
        site_switch_callback: Callable[[], None] | None = None,
        profile_switch_callback: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._creators: list[CreatorRow] = list(creators)
        self._initial_config: RunConfig = initial_config or RunConfig()
        self._snapshot: StatusSnapshot | None = snapshot
        self._is_fansly: bool = is_fansly
        self._loading: bool = loading
        self._refreshing: bool = False
        self._load_progress: tuple[int, int] | None = None
        self._presets_loader = presets_loader
        self._preset_saver = preset_saver
        self._site_switch_callback = site_switch_callback
        self._profile_switch_callback = profile_switch_callback

        self._selected_usernames: set[str] = set(self._initial_config.usernames)
        self._dry_run: bool = self._initial_config.dry_run
        self._filter_state = CreatorFilterState(
            restricted_mode=self._initial_config.restricted
        )
        self._visible_creators: list[CreatorRow] = []
        self._updating_controls: bool = False

    def set_loading(self, loading: bool) -> None:
        """Toggle the creator table loading indicator while subscriptions are fetched."""
        self._loading = loading
        if not loading:
            self._refreshing = False
            self._load_progress = None
        if self.is_mounted:
            self.query_one("#rb_creator_table", DataTableExtended).loading = loading
            self._refresh_selection_count()

    def set_load_progress(self, loaded: int, total: int) -> None:
        """Update the live creator fetch progress counter (``loaded / total``)."""
        self._refreshing = True
        self._load_progress = (loaded, total)
        if self.is_mounted:
            self._refresh_selection_count()

    def set_creators(self, creators: Sequence[CreatorRow]) -> None:
        """Replace the displayed creators list (used by async loader / site switch)."""
        self._loading = False
        self._refreshing = False
        self._load_progress = None
        self._creators = list(creators)
        valid_names = {c.username for c in self._creators}
        self._selected_usernames.intersection_update(valid_names)
        if self.is_mounted:
            self.query_one("#rb_creator_table", DataTableExtended).loading = False
            self._refresh_table()
            self._refresh_preview()

    def update_context(self, snapshot: StatusSnapshot, *, is_fansly: bool) -> None:
        """Refresh StatusBar and site-specific controls after switching site or profile."""
        self._snapshot = snapshot
        self._is_fansly = is_fansly
        if not self.is_mounted:
            return
        self.query_one(StatusBar).update_snapshot(snapshot)
        paid_cb = self.query_one("#rb_opt_scrape_paid", Checkbox)
        paid_cb.disabled = is_fansly
        paid_cb.set_class(is_fansly, "-hidden")
        if is_fansly:
            paid_cb.value = False
        self._sync_mode_visibility()
        self._refresh_preview()

    def compose(self) -> ComposeResult:
        snap = self._snapshot or collect_status_snapshot()
        yield StatusBar(snap)

        with Vertical(id="rb_root"):
            with Horizontal(id="rb_nav_bar"):
                yield Button("← Main Menu", id="rb_btn_menu", compact=True)
                if self._site_switch_callback is not None:
                    yield Button("Switch Site", id="rb_btn_site", compact=True)
                if self._profile_switch_callback is not None:
                    yield Button("Switch Profile", id="rb_btn_profile", compact=True)
            with Horizontal(id="rb_body"):
                with VerticalScroll(id="rb_left_pane"):
                    yield Static("Run Mode", classes="rb_section_title")
                    yield Select(
                        _MODE_OPTIONS,
                        value=self._initial_config.mode,
                        allow_blank=False,
                        id="rb_mode_select",
                    )
                    yield Static(
                        "Check tables are OnlyFans-only.",
                        id="rb_check_hint",
                        classes="-hidden",
                    )

                    with Vertical(id="rb_grp_scrape_actions", classes="rb_mode_group"):
                        yield Static("Actions", classes="rb_section_title")
                        with Horizontal(classes="rb_checkbox_row"):
                            yield Checkbox(
                                _ACTION_LABELS["download"],
                                value="download" in self._initial_config.actions,
                                id="rb_act_download",
                            )
                            yield Checkbox(
                                _ACTION_LABELS["like"],
                                value="like" in self._initial_config.actions,
                                id="rb_act_like",
                            )
                        with Horizontal(classes="rb_checkbox_row"):
                            yield Checkbox(
                                _ACTION_LABELS["unlike"],
                                value="unlike" in self._initial_config.actions,
                                id="rb_act_unlike",
                            )
                            yield Checkbox(
                                "All Paid",
                                value=False if self._is_fansly else self._initial_config.scrape_paid,
                                disabled=self._is_fansly,
                                classes="-hidden" if self._is_fansly else "",
                                id="rb_opt_scrape_paid",
                            )

                    with Vertical(id="rb_grp_metadata", classes="rb_mode_group -hidden"):
                        yield Static("Metadata Mode", classes="rb_section_title")
                        yield Select(
                            _METADATA_MODE_OPTIONS,
                            value=self._initial_config.metadata_mode,
                            allow_blank=False,
                            id="rb_metadata_mode_select",
                        )

                    with Vertical(id="rb_grp_check", classes="rb_mode_group -hidden"):
                        yield Static("Check Table Area", classes="rb_section_title")
                        yield Select(
                            _CHECK_AREA_OPTIONS,
                            value=self._initial_config.check_area,
                            allow_blank=False,
                            id="rb_check_area_select",
                        )

                    with Vertical(id="rb_grp_areas", classes="rb_mode_group"):
                        yield Static("Content Areas", classes="rb_section_title")
                        for idx in range(0, len(AREA_CHOICES), 2):
                            with Horizontal(classes="rb_checkbox_row"):
                                for area in AREA_CHOICES[idx : idx + 2]:
                                    yield Checkbox(
                                        _AREA_LABELS[area],
                                        value=area in self._initial_config.areas,
                                        id=f"rb_area_{area.lower()}",
                                    )

                        yield Static("Media Types", classes="rb_section_title")
                        with Horizontal(classes="rb_checkbox_row"):
                            for mt in MEDIATYPE_CHOICES:
                                yield Checkbox(
                                    mt,
                                    value=mt in self._initial_config.mediatypes,
                                    id=f"rb_mt_{mt.lower()}",
                                )

                        yield Static("Date Range (YYYY-MM-DD)", classes="rb_section_title")
                        with Horizontal(classes="rb_input_row"):
                            yield Input(
                                value=self._initial_config.after,
                                placeholder="After",
                                id="rb_input_after",
                            )
                            yield Input(
                                value=self._initial_config.before,
                                placeholder="Before",
                                id="rb_input_before",
                            )
                        with Horizontal(classes="rb_checkbox_row"):
                            yield Checkbox(
                                "Full Rescan",
                                value=self._initial_config.after.strip() == FULL_RESCAN_AFTER
                                and not self._initial_config.before.strip(),
                                tooltip="Go through every post again, not only new ones."
                                " Files you already have are skipped.",
                                id="rb_opt_full_rescan",
                            )
                            yield Checkbox(
                                "Force All",
                                value=self._initial_config.force_all,
                                tooltip=(
                                    "Download or update items even if already marked downloaded "
                                    "in the database (--force-all). To re-download only missing "
                                    "files, use Tools & Doctor -> Verify Library."
                                ),
                                id="rb_opt_force_all",
                            )

                    with Vertical(id="rb_grp_scrape_opts", classes="rb_mode_group"):
                        yield Static("Scrape Options", classes="rb_section_title")
                        with Horizontal(classes="rb_checkbox_row"):
                            yield Checkbox(
                                "Block Ads",
                                value=self._initial_config.block_ads,
                                id="rb_opt_block_ads",
                            )
                            yield Checkbox(
                                "Write NFO",
                                value=self._initial_config.nfo,
                                id="rb_opt_nfo",
                            )
                        with Horizontal(classes="rb_checkbox_row"):
                            yield Checkbox(
                                "Allow Dupes",
                                value=self._initial_config.allow_dupes,
                                id="rb_opt_allow_dupes",
                            )
                            yield Checkbox(
                                "Own Media",
                                value=self._initial_config.self_media_only,
                                id="rb_opt_self_media_only",
                            )
                        yield Static("Restricted", classes="rb_section_title")
                        yield Select(
                            _RESTRICTED_OPTIONS,
                            value=self._initial_config.restricted,
                            allow_blank=False,
                            id="rb_restricted_select",
                        )

                with Vertical(id="rb_right_pane"):
                    with Horizontal(id="rb_filter_bar"):
                        yield Input(
                            placeholder="Search creators...",
                            id="rb_search",
                        )
                        for button_id, (label, _field) in _FILTER_BUTTONS.items():
                            yield Button(label, id=button_id, classes="rb_filter_btn", compact=True)

                    with Horizontal(id="rb_bulk_bar"):
                        yield Static("", id="rb_selection_count")
                        yield Button("Select All", id="rb_sel_all", classes="rb_bulk_btn", compact=True)
                        yield Button("Invert", id="rb_sel_invert", classes="rb_bulk_btn", compact=True)
                        yield Button("Clear", id="rb_sel_clear", classes="rb_bulk_btn", compact=True)

                    yield DataTableExtended(
                        id="rb_creator_table",
                        cursor_type="row",
                        zebra_stripes=True,
                    )

            with Vertical(id="rb_bottom_bar"):
                yield Static("", id="rb_cmd_preview")
                yield Static("", id="rb_validation_msg", classes="-hidden")
                with Horizontal(id="rb_action_bar"):
                    yield Button("Run", id="rb_btn_run", variant="primary", compact=True)
                    yield Button("Dry Run", id="rb_btn_dry_run", compact=True)
                    yield Button("Copy Cmd", id="rb_btn_copy", compact=True)
                    yield Button("Save Preset", id="rb_btn_save_preset", compact=True)
                    yield Button("Load Preset", id="rb_btn_load_preset", compact=True)
                    yield Button("Main Menu", id="rb_btn_cancel", compact=True)

        yield ResponsiveFooter()

    def on_mount(self) -> None:
        table = self.query_one("#rb_creator_table", DataTableExtended)
        for key, label in _TABLE_COLUMNS:
            table.add_column(label, key=key)
        table.loading = self._loading
        width = self.size.width or (self.app.size.width if self.app else COMPACT_WIDTH)
        height = self.size.height or (self.app.size.height if self.app else 0)
        self._sync_compact(width, height)
        self._sync_mode_visibility()
        self._refresh_table()
        self._refresh_preview()

    def on_resize(self, event: Resize) -> None:
        self._sync_compact(event.size.width, event.size.height)

    def _sync_compact(self, width: int, height: int = 0) -> None:
        body = self.query_one("#rb_body", Horizontal)
        # Two-pane mode needs ~40 cols for the left pane plus ~60 cols for the
        # search box, filter buttons, and creator table; stack below 100 cols.
        body.set_class(0 < width < max(COMPACT_WIDTH, 100), "-compact")
        self.query_one("#rb_action_bar").set_class(0 < width < 90, "-narrow")
        self.query_one("#rb_cmd_preview").set_class(0 < height < 28, "-short")

    def _current_mode(self) -> str:
        val = self.query_one("#rb_mode_select", Select).value
        return str(val) if isinstance(val, str) else "scrape"

    def _sync_mode_visibility(self) -> None:
        mode = self._current_mode()
        self.query_one("#rb_grp_scrape_actions").set_class(mode != "scrape", "-hidden")
        self.query_one("#rb_grp_scrape_opts").set_class(mode != "scrape", "-hidden")
        self.query_one("#rb_grp_metadata").set_class(mode != "metadata", "-hidden")
        self.query_one("#rb_grp_check").set_class(mode != "check", "-hidden")
        self.query_one("#rb_grp_areas").set_class(mode == "check", "-hidden")
        self.query_one("#rb_check_hint").set_class(
            not (mode == "check" and self._is_fansly), "-hidden"
        )
        self.query_one("#rb_btn_dry_run", Button).disabled = mode != "scrape"
        self.query_one("#rb_btn_save_preset", Button).disabled = mode != "scrape"

    # --- State reading & applying ---

    def current_config(self) -> RunConfig:
        """Build a :class:`RunConfig` reflecting the current widget states."""
        mode = self._current_mode()
        actions = tuple(
            act
            for act in ACTION_CHOICES
            if self.query_one(f"#rb_act_{act}", Checkbox).value
        )
        areas = tuple(
            area
            for area in AREA_CHOICES
            if self.query_one(f"#rb_area_{area.lower()}", Checkbox).value
        )
        mediatypes = tuple(
            mt
            for mt in MEDIATYPE_CHOICES
            if self.query_one(f"#rb_mt_{mt.lower()}", Checkbox).value
        )
        creator_order = {row.username: idx for idx, row in enumerate(self._creators)}
        ordered_users = tuple(
            sorted(
                self._selected_usernames,
                key=lambda name: (creator_order.get(name, len(creator_order)), name.lower()),
            )
        )
        restricted_val = self.query_one("#rb_restricted_select", Select).value
        restricted = str(restricted_val) if isinstance(restricted_val, str) else "any"
        meta_val = self.query_one("#rb_metadata_mode_select", Select).value
        metadata_mode = str(meta_val) if isinstance(meta_val, str) else "update"
        check_val = self.query_one("#rb_check_area_select", Select).value
        check_area = str(check_val) if isinstance(check_val, str) else "posts"

        return RunConfig(
            mode=mode,  # type: ignore[arg-type]
            actions=actions if mode == "scrape" else (),
            areas=areas if mode != "check" else (),
            usernames=ordered_users,
            mediatypes=mediatypes,
            # the checkbox is in the Scrape actions group, hidden in other modes;
            # Fansly uses the Purchased area instead of OnlyFans' global All Paid page
            scrape_paid=(
                False
                if self._is_fansly or mode != "scrape"
                else self.query_one("#rb_opt_scrape_paid", Checkbox).value
            ),
            metadata_mode=metadata_mode,
            check_area=check_area,
            block_ads=self.query_one("#rb_opt_block_ads", Checkbox).value if mode == "scrape" else False,
            nfo=self.query_one("#rb_opt_nfo", Checkbox).value if mode == "scrape" else False,
            allow_dupes=self.query_one("#rb_opt_allow_dupes", Checkbox).value if mode == "scrape" else False,
            force_all=self.query_one("#rb_opt_force_all", Checkbox).value if mode != "check" else False,
            self_media_only=self.query_one("#rb_opt_self_media_only", Checkbox).value if mode == "scrape" else False,
            dry_run=self._dry_run if mode == "scrape" else False,
            after=self.query_one("#rb_input_after", Input).value.strip(),
            before=self.query_one("#rb_input_before", Input).value.strip(),
            restricted=restricted if mode == "scrape" else "any",
        )

    def apply_config(self, config: RunConfig) -> None:
        """Populate all screen controls and selections from ``config``."""
        self._updating_controls = True
        try:
            self.query_one("#rb_mode_select", Select).value = config.mode
            self.query_one("#rb_metadata_mode_select", Select).value = config.metadata_mode
            self.query_one("#rb_check_area_select", Select).value = config.check_area
            for act in ACTION_CHOICES:
                self.query_one(f"#rb_act_{act}", Checkbox).value = act in config.actions
            for area in AREA_CHOICES:
                self.query_one(f"#rb_area_{area.lower()}", Checkbox).value = area in config.areas
            for mt in MEDIATYPE_CHOICES:
                self.query_one(f"#rb_mt_{mt.lower()}", Checkbox).value = mt in config.mediatypes

            self.query_one("#rb_opt_scrape_paid", Checkbox).value = (
                False if self._is_fansly else config.scrape_paid
            )
            self.query_one("#rb_opt_block_ads", Checkbox).value = config.block_ads
            self.query_one("#rb_opt_nfo", Checkbox).value = config.nfo
            self.query_one("#rb_opt_allow_dupes", Checkbox).value = config.allow_dupes
            self.query_one("#rb_opt_force_all", Checkbox).value = config.force_all
            self.query_one("#rb_opt_self_media_only", Checkbox).value = config.self_media_only
            self._dry_run = config.dry_run
            self.query_one("#rb_input_after", Input).value = config.after
            self.query_one("#rb_input_before", Input).value = config.before
            self.query_one("#rb_opt_full_rescan", Checkbox).value = self._dates_are_full_rescan()
            self.query_one("#rb_restricted_select", Select).value = config.restricted

            self._selected_usernames = set(config.usernames)
            self._filter_state = replace(
                self._filter_state,
                restricted_mode=config.restricted,
            )
        finally:
            self._updating_controls = False

        self._sync_mode_visibility()
        self._refresh_table()
        self._refresh_preview()

    # --- Table rendering & selection ---

    def _refresh_table(self) -> None:
        table = self.query_one("#rb_creator_table", DataTableExtended)
        self._visible_creators = filter_and_sort_creators(
            self._creators, self._filter_state
        )
        if self._filter_state.sort_by == "selected":
            self._visible_creators.sort(
                key=lambda r: (
                    r.username not in self._selected_usernames,
                    r.username.lower(),
                ),
                reverse=self._filter_state.sort_desc,
            )

        table.clear(columns=False)
        for row in self._visible_creators:
            checked = row.username in self._selected_usernames
            sel_text = Text("[x]", style="bold green") if checked else Text("[ ]", style="dim")
            status_style = "green" if row.active else "yellow"
            renewal_text = Text("On", style="green") if row.renewal else Text("—", style="dim")
            restricted_text = Text("Yes", style="red") if row.restricted else Text("—", style="dim")
            table.add_row(
                sel_text,
                row.username,
                Text(row.status_label, style=status_style),
                row.price_label,
                renewal_text,
                restricted_text,
                row.lists_label,
                key=row.username,
            )
        self._refresh_selection_count()

    def _refresh_selection_count(self) -> None:
        if self._loading and not self._creators:
            if self._load_progress is not None:
                loaded, total = self._load_progress
                if total > 0:
                    msg = f"Loading creators... {loaded} / {total}"
                elif loaded > 0:
                    msg = f"Loading creators... {loaded}"
                else:
                    msg = "Loading creators..."
            else:
                msg = "Loading creators..."
            self.query_one("#rb_selection_count", Static).update(msg)
            return
        total = len(self._creators)
        shown = len(self._visible_creators)
        selected = len(self._selected_usernames)
        if shown == total:
            base = f"Selected: {selected} / {total}"
        else:
            base = f"Selected: {selected} / {total} (showing {shown})"
        if self._refreshing:
            if self._load_progress is not None and self._load_progress[1] > 0:
                loaded, expected = self._load_progress
                base += f"  •  Refreshing {loaded} / {expected}..."
            else:
                base += "  •  Refreshing..."
        self.query_one("#rb_selection_count", Static).update(base)

    def _refresh_preview(self) -> None:
        cfg = self.current_config()
        self.query_one("#rb_cmd_preview", Static).update(_format_cmd_preview(cfg))
        self._clear_validation_error()

    def _show_validation_error(self, message: str) -> None:
        widget = self.query_one("#rb_validation_msg", Static)
        widget.update(message)
        widget.remove_class("-hidden")

    def _clear_validation_error(self) -> None:
        widget = self.query_one("#rb_validation_msg", Static)
        widget.update("")
        widget.add_class("-hidden")

    def _toggle_creator(self, username: str) -> None:
        if username in self._selected_usernames:
            self._selected_usernames.remove(username)
            sel_text = Text("[ ]", style="dim")
        else:
            self._selected_usernames.add(username)
            sel_text = Text("[x]", style="bold green")

        table = self.query_one("#rb_creator_table", DataTableExtended)
        table.update_cell_at_key(username, "selected", sel_text)
        self._refresh_selection_count()
        self._refresh_preview()

    # --- Event handlers ---

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if self._updating_controls:
            return
        cid = event.checkbox.id or ""
        if event.value and cid == "rb_act_like":
            self._set_checkboxes_silent({"rb_act_unlike": False})
        elif event.value and cid == "rb_act_unlike":
            self._set_checkboxes_silent({"rb_act_like": False})
        elif cid == "rb_opt_full_rescan" and event.checkbox.value != self._dates_are_full_rescan():
            self.query_one("#rb_input_after", Input).value = FULL_RESCAN_AFTER if event.checkbox.value else ""
            self.query_one("#rb_input_before", Input).value = ""
        self._refresh_preview()

    def _dates_are_full_rescan(self) -> bool:
        """The checkbox only fills in the dates, so presets and the command keep them."""
        after = self.query_one("#rb_input_after", Input).value.strip()
        return after == FULL_RESCAN_AFTER and not self.query_one("#rb_input_before", Input).value.strip()

    def _set_checkboxes_silent(self, updates: dict[str, bool]) -> None:
        self._updating_controls = True
        try:
            for widget_id, value in updates.items():
                self.query_one(f"#{widget_id}", Checkbox).value = value
        finally:
            self._updating_controls = False

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._updating_controls:
            return
        if event.input.id == "rb_search":
            self._filter_state = replace(self._filter_state, query=event.value)
            self._refresh_table()
        elif event.input.id in {"rb_input_after", "rb_input_before"}:
            self._set_checkboxes_silent({"rb_opt_full_rescan": self._dates_are_full_rescan()})
            self._refresh_preview()

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._updating_controls:
            return
        sid = event.select.id or ""
        if sid == "rb_mode_select":
            self._sync_mode_visibility()
            self._refresh_preview()
        elif sid in {"rb_metadata_mode_select", "rb_check_area_select"}:
            self._refresh_preview()
        elif sid == "rb_restricted_select" and isinstance(event.value, str):
            self._filter_state = replace(
                self._filter_state,
                restricted_mode=event.value,
            )
            self._refresh_table()
            self._refresh_preview()

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value is not None:
            self._toggle_creator(str(event.row_key.value))

    def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        col_key = str(event.column_key.value) if event.column_key else "username"
        if self._filter_state.sort_by == col_key:
            self._filter_state = replace(
                self._filter_state,
                sort_desc=not self._filter_state.sort_desc,
            )
        else:
            self._filter_state = replace(
                self._filter_state,
                sort_by=col_key,
                sort_desc=False,
            )
        self._refresh_table()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid in _FILTER_BUTTONS:
            field_name = _FILTER_BUTTONS[bid][1]
            self._filter_state = replace(
                self._filter_state,
                **{field_name: not getattr(self._filter_state, field_name)},
            )
            self._mark_filter_buttons()
            self._refresh_table()
        elif bid == "rb_sel_all":
            self._selected_usernames.update(r.username for r in self._visible_creators)
            self._refresh_table()
            self._refresh_preview()
        elif bid == "rb_sel_invert":
            for row in self._visible_creators:
                if row.username in self._selected_usernames:
                    self._selected_usernames.remove(row.username)
                else:
                    self._selected_usernames.add(row.username)
            self._refresh_table()
            self._refresh_preview()
        elif bid == "rb_sel_clear":
            self._reset_creator_list()
        elif bid == "rb_btn_run":
            self._submit(force_dry_run=False)
        elif bid == "rb_btn_dry_run":
            self._submit(force_dry_run=True)
        elif bid == "rb_btn_copy":
            cmd = build_cli_command(self.current_config())
            self.app.copy_to_clipboard(cmd)
            self.notify("Copied command to clipboard.")
        elif bid == "rb_btn_save_preset":
            self._open_save_preset_modal()
        elif bid == "rb_btn_load_preset":
            self._open_load_preset_modal()
        elif bid in {"rb_btn_cancel", "rb_btn_menu"}:
            self.dismiss(None)
        elif bid == "rb_btn_site" and self._site_switch_callback is not None:
            self._site_switch_callback()
        elif bid == "rb_btn_profile" and self._profile_switch_callback is not None:
            self._profile_switch_callback()

    def _mark_filter_buttons(self) -> None:
        for button_id, (label, field_name) in _FILTER_BUTTONS.items():
            button = self.query_one(f"#{button_id}", Button)
            on = getattr(self._filter_state, field_name)
            # not "-active": Textual takes that class off after each press
            button.set_class(on, "-on")
            button.label = f"✓ {label}" if on else label

    def _reset_creator_list(self) -> None:
        """Nothing selected, searched, filtered or sorted. Restricted is a run
        option with a dropdown of its own, so it stays."""
        self._selected_usernames.clear()
        self._filter_state = CreatorFilterState(
            restricted_mode=self._filter_state.restricted_mode
        )
        self.query_one("#rb_search", Input).value = ""
        self._mark_filter_buttons()
        self._refresh_table()
        self._refresh_preview()

    # --- Actions & modals ---

    def action_focus_search(self) -> None:
        self.query_one("#rb_search", Input).focus()

    def action_toggle_highlighted(self) -> None:
        table = self.query_one("#rb_creator_table", DataTableExtended)
        if not table.has_focus or not self._visible_creators:
            return
        idx = table.cursor_row
        if 0 <= idx < len(self._visible_creators):
            self._toggle_creator(self._visible_creators[idx].username)

    def action_run_now(self) -> None:
        self._submit(force_dry_run=False)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _submit(self, *, force_dry_run: bool) -> None:
        cfg = replace(self.current_config(), dry_run=force_dry_run)
        errors = validate_run_config(cfg, is_fansly=self._is_fansly)
        if errors:
            self._show_validation_error(" • ".join(errors))
            return
        self.dismiss(RunBuilderResult(config=cfg, dry_run=force_dry_run))

    def _open_save_preset_modal(self) -> None:
        cfg = self.current_config()
        if cfg.mode != "scrape":
            self.notify("Presets apply to Scrape mode only.", severity="warning")
            return

        def _validate_name(raw: str) -> str | None:
            if not raw.strip():
                return "Preset name is required."
            return None

        def _on_saved(name: str | None) -> None:
            if not name:
                return
            try:
                self._preset_saver(name.strip(), cfg)
            except (OSError, ValueError) as exc:
                self.notify(f"Could not save preset: {exc}", severity="error")
                return
            self.notify(f"Saved preset '{name.strip()}'.")

        self.app.push_screen(
            TextInputModal(
                "Save Preset",
                "Enter a name for this preset:",
                placeholder="e.g. daily-downloads",
                submit_label="Save",
                validator=_validate_name,
            ),
            _on_saved,
        )

    def _open_load_preset_modal(self) -> None:
        try:
            presets = self._presets_loader()
        except (OSError, ValueError) as exc:
            self.notify(f"Could not load presets: {exc}", severity="error")
            return
        if not presets:
            self.notify("No saved presets found.", severity="warning")
            return

        choices = [(name, name) for name in sorted(presets)]

        def _on_chosen(name: str | None) -> None:
            if not name or name not in presets:
                return
            cfg = run_config_from_preset(presets[name])
            self.apply_config(cfg)
            self.notify(f"Loaded preset '{name}'.")

        self.app.push_screen(
            ChoiceModal(
                "Load Preset",
                choices,
                message="Choose a preset to load:",
            ),
            _on_chosen,
        )


class RunBuilderApp(LogCrashesMixin, ArrowKeysApp, App[RunBuilderResult | None]):
    """Standalone Textual App hosting :class:`RunBuilderScreen`."""

    CSS = RUN_BUILDER_CSS
    TITLE = "OF-Scraper — Run Builder"

    def __init__(
        self,
        creators: Sequence[CreatorRow],
        *,
        initial_config: RunConfig | None = None,
        snapshot: StatusSnapshot | None = None,
        is_fansly: bool = False,
        loading: bool = False,
        presets_loader: Callable[[], dict[str, dict[str, Any]]] = load_presets,
        preset_saver: Callable[[str, RunConfig], None] = save_preset,
    ) -> None:
        super().__init__()
        self._creators = list(creators)
        self._initial_config = initial_config
        self._snapshot = snapshot
        self._is_fansly = is_fansly
        self._loading = loading
        self._presets_loader = presets_loader
        self._preset_saver = preset_saver

    def on_mount(self) -> None:
        self.push_screen(
            RunBuilderScreen(
                self._creators,
                initial_config=self._initial_config,
                snapshot=self._snapshot,
                is_fansly=self._is_fansly,
                loading=self._loading,
                presets_loader=self._presets_loader,
                preset_saver=self._preset_saver,
            ),
            self.exit,
        )


def launch_run_builder(
    creators: Sequence[CreatorRow],
    *,
    initial_config: RunConfig | None = None,
    snapshot: StatusSnapshot | None = None,
    is_fansly: bool = False,
    presets_loader: Callable[[], dict[str, dict[str, Any]]] = load_presets,
    preset_saver: Callable[[str, RunConfig], None] = save_preset,
) -> RunBuilderResult | None:
    """Launch the Run Builder TUI and return the confirmed :class:`RunBuilderResult` or ``None``."""
    require_tui("Run Builder")
    app = RunBuilderApp(
        creators,
        initial_config=initial_config,
        snapshot=snapshot,
        is_fansly=is_fansly,
        presets_loader=presets_loader,
        preset_saver=preset_saver,
    )
    return app.run()
