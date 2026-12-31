"""Tabbed Settings & Auth Editor Textual screen and standalone app.

Import this module lazily when launching the TUI so ``textual`` is never loaded
during cold CLI imports.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import logging
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, ClassVar

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import Screen
from textual.widgets import (
    Button,
    Checkbox,
    Collapsible,
    Input,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

from ofscraper.tui.arrow_keys import ArrowKeysApp
from ofscraper.tui.errors import LogCrashesMixin, log_unexpected
from ofscraper.tui.guard import require_tui
from ofscraper.tui.settings_model import (
    HASH_MODE_LABELS,
    SETTING_SPECS,
    SPECS_BY_KEY,
    TAB_ORDER,
    AuthSummary,
    SettingSpec,
    active_env_override,
    apply_draft_to_config,
    builtin_default_config,
    collect_auth_summary,
    filter_specs,
    format_setting_for_input,
    get_nested,
    hydrate_config_values,
    load_raw_config,
    render_path_preview,
    run_connection_test,
    save_raw_config,
)
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot
from ofscraper.tui.theme import SHARED_TUI_CSS
from ofscraper.tui.widgets import (
    ChoiceModal,
    ConfirmModal,
    ResponsiveFooter,
    SiteSwitchModal,
    StatusBar,
    TextInputModal,
)
from ofscraper.utils.markup import escape_text

SETTINGS_EDITOR_CSS = (
    SHARED_TUI_CSS
    + """
#se_root {
    height: 1fr;
    width: 100%;
    layout: vertical;
}

#se_search_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    padding: 0 1;
    margin-top: 1;
    align-vertical: middle;
}

#se_search {
    width: 1fr;
    margin-right: 1;
}

#se_search_status {
    width: auto;
    height: auto;
    color: $text-muted;
}

#se_tabs {
    height: 1fr;
    width: 100%;
}

.se_tab_scroll {
    height: 1fr;
    width: 100%;
    padding: 0 1;
}

.se_field_row {
    height: auto;
    width: 100%;
    layout: vertical;
    margin-bottom: 1;
    padding: 0 1;
    border-left: solid $panel;
}

.se_field_row.-hidden {
    display: none;
}

.se_field_header {
    height: auto;
    width: 100%;
    layout: horizontal;
}

.se_field_label {
    width: auto;
    height: auto;
    text-style: bold;
    margin-right: 1;
}

.se_env_badge {
    width: auto;
    height: 1;
    padding: 0 1;
    background: $warning 25%;
    color: $warning;
    text-style: bold;
}

.se_field_help {
    height: auto;
    color: $text-muted;
}

.se_field_error {
    height: auto;
    color: $error;
}

.se_field_error.-hidden {
    display: none;
}

.se_section_title {
    text-style: bold;
    color: $primary;
    margin-top: 1;
    height: auto;
}

#se_preview_box {
    height: auto;
    width: 100%;
    padding: 0 1;
    margin-bottom: 1;
    background: $surface;
    border: solid $primary;
    layout: vertical;
}

#se_preview_header {
    height: auto;
    width: 100%;
    layout: horizontal;
    align-vertical: middle;
}

#se_preview_title {
    text-style: bold;
    color: $primary;
    width: 1fr;
    height: auto;
}

#se_preview_creator {
    width: 28;
}

#se_overrides_box {
    height: auto;
    width: 100%;
    padding: 0 1;
    margin-top: 1;
    background: $surface;
    layout: vertical;
}

#se_path_preview {
    height: 1;
    overflow: hidden;
    color: $accent;
    margin-top: 0;
}

#se_path_preview.-error {
    color: $error;
}

.se_inline_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-top: 1;
}

.se_inline_bar Input {
    width: 1fr;
    margin-right: 1;
}

.se_inline_bar Button {
    min-width: 6;
    margin-right: 1;
}

#se_auth_card {
    height: auto;
    width: 100%;
    padding: 1;
    margin-bottom: 1;
    background: $surface;
    border: solid $primary;
    layout: vertical;
}

.se_auth_actions {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-bottom: 1;
}

.se_auth_actions Button {
    min-width: 6;
    margin-right: 1;
}

#se_conn_results {
    height: auto;
    width: 100%;
    padding: 1;
    border: solid $panel;
}

#se_conn_results.-hidden {
    display: none;
}

#se_bottom_bar {
    height: auto;
    width: 100%;
    padding: 0 1;
    border-top: solid $primary;
    background: $surface;
    layout: vertical;
}

#se_status_msg {
    height: auto;
    margin-top: 1;
    color: $text-muted;
}

#se_status_msg.-error {
    color: $error;
}

#se_status_msg.-ok {
    color: $success;
}

#se_action_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-top: 1;
    margin-bottom: 1;
}

#se_action_bar Button {
    min-width: 6;
    margin-right: 1;
}
"""
)

log = logging.getLogger("shared")

_PATH_WATCHED_KEYS = frozenset(
    {
        "file_options.save_location",
        "file_options.dir_format",
        "file_options.file_format",
        "file_options.date",
        "file_options.forbidden_characters",
        "file_options.space_replacer",
    }
)

_KEY_BY_WIDGET_ID: dict[str, str] = {spec.widget_id: spec.key for spec in SETTING_SPECS}


def _invalidate_model_cache(*, clear_areas: bool = False) -> None:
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


def _default_switch_profile(profile_name: str, permanent: bool) -> None:
    import ofscraper.managers.manager as manager
    import ofscraper.sites as sites
    import ofscraper.utils.settings as settings

    manager.Manager.profile_manager.switch_profile(profile_name, permanent=permanent)
    sites.clear_session_site()
    settings.update_settings()
    _invalidate_model_cache(clear_areas=True)


def _default_create_profile(name: str) -> None:
    import ofscraper.utils.paths.manage as paths_manage
    import ofscraper.utils.profiles.tools as profile_tools

    clean = profile_tools.profile_name_fixer(name)
    paths_manage.create_profile_path(clean)


def _default_rename_profile(old_name: str, new_name: str) -> None:
    import ofscraper.managers.manager as manager
    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.profiles.tools as profile_tools

    clean = profile_tools.profile_name_fixer(new_name)
    if clean == old_name:
        raise ValueError(f"the profile is already named '{clean}'")
    home = common_paths.get_config_home()
    if (home / clean).exists():
        raise ValueError(f"a profile named '{clean}' already exists")
    had_folder = (home / old_name).exists()
    # rename_profile only logs a refusal or a failed move, and returns None
    manager.Manager.profile_manager.rename_profile(old_name, clean)
    if not (home / clean).is_dir() or (had_folder and (home / old_name).exists()):
        raise ValueError(f"the folder of '{old_name}' couldn't be moved; see the log")
    _invalidate_model_cache()


def _default_delete_profile(name: str) -> None:
    import ofscraper.managers.manager as manager

    if not manager.Manager.profile_manager.delete_profile(name):
        raise ValueError(
            f"'{name}' is the active or default profile; choose another one first"
        )
    _invalidate_model_cache()


def _default_switch_site(site_key: str, scope: str = "session") -> None:
    import ofscraper.sites as sites
    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.settings as settings

    if scope == "profile":
        sites.write_profile_site(common_paths.get_profile_path(), site_key)
    sites.set_active_site(site_key)
    settings.update_settings()
    _invalidate_model_cache(clear_areas=True)


def _default_browser_login() -> None:
    import ofscraper.sites as sites

    if sites.is_fansly():
        import ofscraper.sites.fansly.auth as fansly_auth
        from ofscraper.prompts.cancel import cancel_scope

        with cancel_scope():
            fansly_auth.edit_auth(browser=True)
        return

    import ofscraper.utils.auth.make as auth_make
    import ofscraper.utils.auth.utils.dict as auth_dict

    # the classic login: it asks which browser or method to use, saves the
    # file and clears the cached account info. The TUI is suspended here.
    try:
        saved = auth_dict.get_auth_dict()
    except (OSError, ValueError):
        saved = None
    auth_make.make_auth(saved if isinstance(saved, dict) else None)


def _default_manual_auth() -> None:
    import ofscraper.utils.auth.file as auth_file

    auth_file.edit_auth()


def _run_outside_event_loop(runner: Callable[[], None]) -> None:
    """Run ``runner`` on its own thread and wait for it.

    The login flows ask with InquirerPy, which starts its own asyncio loop;
    that can't happen on the TUI's thread while Textual's loop is running.
    Anything the runner raises is raised again here.
    """
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="ofscraper-auth") as pool:
        # with the context, so that Esc leaves the prompts (see cancel_scope)
        pool.submit(contextvars.copy_context().run, runner).result()


def _check_names(results: list[dict[str, str]]) -> str:
    return ", ".join(dict.fromkeys(str(r["check"]) for r in results if r.get("check")))


class SettingsEditorScreen(Screen[bool]):
    """Tabbed Settings & Auth Editor screen returning ``True`` if any config was saved."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("/", "focus_search", "Search"),
        Binding("ctrl+s", "save_now", "Save"),
        Binding("escape", "close_screen", "Back"),
        Binding("q", "close_screen", "Back", show=False),
    ]

    def __init__(
        self,
        *,
        initial_tab: str = "tab_general",
        snapshot: StatusSnapshot | None = None,
        config_loader: Callable[[], dict[str, Any]] = load_raw_config,
        config_saver: Callable[[Mapping[str, Any]], None] = save_raw_config,
        defaults_loader: Callable[[], dict[str, Any]] = builtin_default_config,
        auth_loader: Callable[[], AuthSummary] = collect_auth_summary,
        connection_tester: Callable[[bool], list[dict[str, str]]] | None = None,
        browser_login_runner: Callable[[], None] | None = None,
        manual_auth_runner: Callable[[], None] | None = None,
        profile_switcher: Callable[[str, bool], None] | None = None,
        profile_creator: Callable[[str], None] | None = None,
        profile_renamer: Callable[[str, str], None] | None = None,
        profile_deleter: Callable[[str], None] | None = None,
        site_switcher: Callable[..., None] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._initial_tab = initial_tab
        self._snapshot = snapshot
        self._config_loader = config_loader
        self._config_saver = config_saver
        self._defaults_loader = defaults_loader
        self._auth_loader = auth_loader
        self._connection_tester = (
            connection_tester
            if connection_tester is not None
            else (lambda online: run_connection_test(online=online))
        )
        self._browser_login_runner = browser_login_runner
        self._manual_auth_runner = manual_auth_runner
        self._profile_switcher = profile_switcher or _default_switch_profile
        self._profile_creator = profile_creator or _default_create_profile
        self._profile_renamer = profile_renamer or _default_rename_profile
        self._profile_deleter = profile_deleter or _default_delete_profile
        self._site_switcher = site_switcher or _default_switch_site
        self._env = env

        self._persisted_config: dict[str, Any] = self._config_loader()
        self._hydrated_config: dict[str, Any] = hydrate_config_values(self._persisted_config)
        self._creator_options: dict[str, dict[str, Any]] = copy.deepcopy(
            dict(self._persisted_config.get("creator_options") or {})
        )
        self._type_options: dict[str, dict[str, Any]] = copy.deepcopy(
            dict(self._persisted_config.get("type_options") or {})
        )
        self._dirty_keys: set[str] = set()
        self._overrides_dirty: bool = False
        self._auth_summary: AuthSummary | None = None
        self._saved_any: bool = False
        self._updating_controls: bool = False

    def compose(self) -> ComposeResult:
        snap = self._snapshot or collect_status_snapshot()
        yield StatusBar(snap)

        with Vertical(id="se_root"):
            with Horizontal(id="se_search_bar"):
                yield Input(
                    placeholder="Search settings across all tabs (/ to focus)...",
                    id="se_search",
                )
                yield Static("", id="se_search_status")

            with TabbedContent(initial=self._initial_tab, id="se_tabs"):
                for tab_id, tab_title in TAB_ORDER:
                    with TabPane(tab_title, id=tab_id):
                        if tab_id == "tab_auth":
                            yield from self._compose_auth_tab()
                        else:
                            yield from self._compose_config_tab(tab_id)

            with Vertical(id="se_bottom_bar"):
                yield Static("", id="se_status_msg")
                with Horizontal(id="se_action_bar"):
                    yield Button("Save", id="se_btn_save", variant="primary", compact=True)
                    yield Button("Discard", id="se_btn_discard", compact=True)
                    yield Button("Reset Defaults", id="se_btn_reset", compact=True)
                    yield Button("Close", id="se_btn_close", compact=True)

        yield ResponsiveFooter()

    def _compose_config_tab(self, tab_id: str) -> ComposeResult:
        specs = [s for s in SETTING_SPECS if s.tab == tab_id]
        with VerticalScroll(classes="se_tab_scroll"):
            if tab_id == "tab_paths":
                creator_names = self._preview_creator_names()
                with Vertical(id="se_preview_box"):
                    with Horizontal(id="se_preview_header"):
                        yield Static("Live Path Preview", id="se_preview_title")
                        yield Select(
                            [(name, name) for name in creator_names],
                            value=creator_names[0],
                            allow_blank=False,
                            id="se_preview_creator",
                        )
                    yield Static("", id="se_path_preview")

                regular_specs = [s for s in specs if not s.key.startswith("responsetype.")]
                resp_specs = [s for s in specs if s.key.startswith("responsetype.")]
                for spec in regular_specs:
                    yield from self._compose_field(spec)
                if resp_specs:
                    yield Static("Folder Names", classes="se_section_title")
                    for spec in resp_specs:
                        yield from self._compose_field(spec)

                with Collapsible(
                    title="Per-Creator & Per-Type Path Overrides",
                    collapsed=not bool(self._creator_options or self._type_options),
                ):
                    with Vertical(id="se_overrides_box"):
                        yield Static("", id="se_overrides_summary")
                        with Horizontal(classes="se_inline_bar"):
                            yield Select(
                                [("Creator override", "creator"), ("Type override", "type")],
                                value="creator",
                                allow_blank=False,
                                id="se_ovr_kind",
                            )
                            yield Input(placeholder="Creator username or type (e.g. stories)", id="se_ovr_name")
                        with Horizontal(classes="se_inline_bar"):
                            yield Input(placeholder="save_location override (optional)", id="se_ovr_save")
                            yield Input(placeholder="dir_format override (optional)", id="se_ovr_dir")
                            yield Input(placeholder="file_format override (optional)", id="se_ovr_file")
                        with Horizontal(classes="se_inline_bar"):
                            yield Button("Add / Update Override", id="se_btn_ovr_save", compact=True)
                            yield Button("Remove Override", id="se_btn_ovr_remove", compact=True)
            else:
                for spec in specs:
                    yield from self._compose_field(spec)

    def _compose_field(self, spec: SettingSpec) -> ComposeResult:
        hydrated_val = get_nested(self._hydrated_config, spec.key)
        widget_val = format_setting_for_input(spec, hydrated_val)
        override = active_env_override(spec, env=self._env)

        with Vertical(id=f"row_{spec.widget_id}", classes="se_field_row"):
            if spec.kind == "bool":
                with Horizontal(classes="se_field_header"):
                    yield Checkbox(
                        spec.label,
                        value=bool(widget_val),
                        id=spec.widget_id,
                    )
                    if override is not None:
                        env_name, _env_val = override
                        yield Static(
                            f"ENV: {env_name}",
                            id=f"env_{spec.widget_id}",
                            classes="se_env_badge",
                        )
                if spec.help:
                    yield Static(spec.help, classes="se_field_help")
            else:
                with Horizontal(classes="se_field_header"):
                    yield Static(spec.label, classes="se_field_label")
                    if override is not None:
                        env_name, _env_val = override
                        yield Static(
                            f"ENV: {env_name}",
                            id=f"env_{spec.widget_id}",
                            classes="se_env_badge",
                        )
                if spec.help:
                    yield Static(spec.help, classes="se_field_help")

                if spec.kind == "hash_mode":
                    options = [(HASH_MODE_LABELS[c], c) for c in spec.choices]
                    yield Select(
                        options,
                        value=str(widget_val),
                        allow_blank=False,
                        id=spec.widget_id,
                    )
                elif spec.kind == "choice":
                    options = [(choice, choice) for choice in spec.choices]
                    yield Select(
                        options,
                        value=str(widget_val),
                        allow_blank=False,
                        id=spec.widget_id,
                    )
                else:
                    yield Input(
                        value=str(widget_val),
                        id=spec.widget_id,
                    )
            yield Static("", id=f"err_{spec.widget_id}", classes="se_field_error -hidden")

    def _compose_auth_tab(self) -> ComposeResult:
        with VerticalScroll(classes="se_tab_scroll"):
            with Vertical(id="se_auth_card"):
                yield Static("", id="se_auth_header")
                yield Static("", id="se_auth_fields")
            with Horizontal(classes="se_auth_actions"):
                yield Button("Browser Login", id="se_btn_browser_login", variant="primary", compact=True)
                yield Button("Manual Edit", id="se_btn_manual_auth", compact=True)
                yield Button("Test Connection", id="se_btn_test_conn", compact=True)
            with Horizontal(classes="se_auth_actions"):
                yield Button("Switch Site", id="se_btn_switch_site", compact=True)
                yield Button("Switch Profile", id="se_btn_switch_profile", compact=True)
                yield Button("Set Default", id="se_btn_default_profile", compact=True)
            with Horizontal(classes="se_auth_actions"):
                yield Button("New Profile", id="se_btn_create_profile", compact=True)
                yield Button("Rename Profile", id="se_btn_rename_profile", compact=True)
                yield Button("Delete Profile", id="se_btn_delete_profile", variant="error", compact=True)
            yield Static("", id="se_conn_results", classes="-hidden")

    def on_mount(self) -> None:
        self._refresh_overrides_summary()
        self._refresh_path_preview()
        self._refresh_auth_tab()
        self._dirty_keys.clear()
        self._overrides_dirty = False
        self._refresh_save_button()

    # --- Draft collection & hydration ---

    def collect_draft(self) -> dict[str, Any]:
        """Read current widget values for every declared setting."""
        draft: dict[str, Any] = {}
        for spec in SETTING_SPECS:
            if spec.kind == "bool":
                draft[spec.key] = self.query_one(f"#{spec.widget_id}", Checkbox).value
            elif spec.kind in {"choice", "hash_mode"}:
                val = self.query_one(f"#{spec.widget_id}", Select).value
                draft[spec.key] = str(val) if isinstance(val, str) else ""
            else:
                draft[spec.key] = self.query_one(f"#{spec.widget_id}", Input).value
        return draft

    def _set_widget_value(self, spec: SettingSpec, hydrated_value: Any) -> None:
        val = format_setting_for_input(spec, hydrated_value)
        if spec.kind == "bool":
            self.query_one(f"#{spec.widget_id}", Checkbox).value = bool(val)
        elif spec.kind in {"choice", "hash_mode"}:
            self.query_one(f"#{spec.widget_id}", Select).value = str(val)
        else:
            self.query_one(f"#{spec.widget_id}", Input).value = str(val)

    def _load_overrides(self, config: Mapping[str, Any]) -> None:
        self._overrides_dirty = False
        self._creator_options = copy.deepcopy(dict(config.get("creator_options") or {}))
        self._type_options = copy.deepcopy(dict(config.get("type_options") or {}))
        self._refresh_overrides_summary()

    def _hydrate_from_config(self, config: Mapping[str, Any], *, mark_all_dirty: bool = False) -> None:
        hydrated = hydrate_config_values(config)
        self._updating_controls = True
        try:
            for spec in SETTING_SPECS:
                self._set_widget_value(spec, get_nested(hydrated, spec.key))
                self._set_field_error(spec, None)
        finally:
            self._updating_controls = False

        if mark_all_dirty:
            self._dirty_keys = {spec.key for spec in SETTING_SPECS}
        else:
            self._dirty_keys.clear()
            self._load_overrides(config)
        self._refresh_save_button()
        self._refresh_path_preview()

    def _reload_persisted_config(self) -> None:
        """Read config.json again after a profile action wrote to it (the
        default profile's name), so a later Save doesn't write the old value
        back. Fields with unsaved edits keep them."""
        try:
            fresh = self._config_loader()
        except (OSError, ValueError) as exc:
            self._set_status(f"Could not read config again: {exc}", level="error")
            return
        fresh_hydrated = hydrate_config_values(fresh)
        self._updating_controls = True
        try:
            for spec in SETTING_SPECS:
                if spec.key in self._dirty_keys:
                    continue
                new_val = get_nested(fresh_hydrated, spec.key)
                if new_val != get_nested(self._hydrated_config, spec.key):
                    self._set_widget_value(spec, new_val)
        finally:
            self._updating_controls = False
        if not self._overrides_dirty:
            self._load_overrides(fresh)
        self._persisted_config = fresh
        self._hydrated_config = fresh_hydrated
        self._refresh_path_preview()

    def _set_field_error(self, spec: SettingSpec, error: str | None) -> None:
        widget = self.query_one(f"#err_{spec.widget_id}", Static)
        if error:
            widget.update(error)
            widget.remove_class("-hidden")
        else:
            widget.update("")
            widget.add_class("-hidden")

    def _refresh_save_button(self) -> None:
        if not self.is_mounted:
            return
        dirty = bool(self._dirty_keys) or self._overrides_dirty
        self.query_one("#se_btn_save", Button).label = "Save *" if dirty else "Save"

    def _set_status(self, message: str, *, level: str = "info") -> None:
        widget = self.query_one("#se_status_msg", Static)
        widget.update(Text(message))
        widget.set_class(level == "error", "-error")
        widget.set_class(level == "ok", "-ok")

    # --- Per-Creator & Per-Type Overrides ---

    def _preview_creator_names(self) -> list[str]:
        return ["a_creator"] + [
            str(cname) for cname in sorted(self._creator_options) if cname != "a_creator"
        ]

    def _refresh_overrides_summary(self) -> None:
        creators = ", ".join(sorted(self._creator_options)) or "(none)"
        types = ", ".join(sorted(self._type_options)) or "(none)"
        self.query_one("#se_overrides_summary", Static).update(
            f"Creator overrides: {creators}  |  Type overrides: {types}"
        )
        # the preview offers each creator that has an override
        names = self._preview_creator_names()
        select = self.query_one("#se_preview_creator", Select)
        current = select.value
        select.set_options([(name, name) for name in names])
        select.value = current if isinstance(current, str) and current in names else names[0]

    def _save_override_entry(self) -> None:
        kind_val = self.query_one("#se_ovr_kind", Select).value
        kind = str(kind_val) if isinstance(kind_val, str) else "creator"
        name = self.query_one("#se_ovr_name", Input).value.strip()
        if not name:
            self._set_status("Enter a creator username or type name for the override.", level="error")
            return
        entry: dict[str, str] = {}
        for field_name, widget_id in (
            ("save_location", "#se_ovr_save"),
            ("dir_format", "#se_ovr_dir"),
            ("file_format", "#se_ovr_file"),
        ):
            val = self.query_one(widget_id, Input).value.strip()
            if val:
                entry[field_name] = val
        if not entry:
            self._set_status("Enter at least one path override field.", level="error")
            return
        target = self._creator_options if kind == "creator" else self._type_options
        target[name] = entry
        self._overrides_dirty = True
        self._refresh_save_button()
        self._refresh_overrides_summary()
        self._refresh_path_preview()
        self._set_status(f"Updated {kind} override for '{name}'. Save to apply.", level="ok")

    def _remove_override_entry(self) -> None:
        kind_val = self.query_one("#se_ovr_kind", Select).value
        kind = str(kind_val) if isinstance(kind_val, str) else "creator"
        name = self.query_one("#se_ovr_name", Input).value.strip()
        target = self._creator_options if kind == "creator" else self._type_options
        if name in target:
            del target[name]
            self._overrides_dirty = True
            self._refresh_save_button()
            self._refresh_overrides_summary()
            self._refresh_path_preview()
            self._set_status(f"Removed {kind} override for '{name}'. Save to apply.", level="ok")
        else:
            self._set_status(f"No {kind} override named '{name}'.", level="error")

    # --- Live Path Preview ---

    def _refresh_path_preview(self) -> None:
        preview_widget = self.query_one("#se_path_preview", Static)
        creator_sel = self.query_one("#se_preview_creator", Select).value
        sample_creator = str(creator_sel) if isinstance(creator_sel, str) else "a_creator"

        save_loc = self.query_one(
            f"#{SPECS_BY_KEY['file_options.save_location'].widget_id}", Input
        ).value
        dir_fmt = self.query_one(
            f"#{SPECS_BY_KEY['file_options.dir_format'].widget_id}", Input
        ).value
        file_fmt = self.query_one(
            f"#{SPECS_BY_KEY['file_options.file_format'].widget_id}", Input
        ).value
        date_fmt = self.query_one(
            f"#{SPECS_BY_KEY['file_options.date'].widget_id}", Input
        ).value
        space_rep = self.query_one(
            f"#{SPECS_BY_KEY['file_options.space_replacer'].widget_id}", Input
        ).value
        forb_val = self.query_one(
            f"#{SPECS_BY_KEY['file_options.forbidden_characters'].widget_id}", Select
        ).value
        forb_mode = str(forb_val) if isinstance(forb_val, str) else "remove"

        rendered, err = render_path_preview(
            save_location=save_loc,
            dir_format=dir_fmt,
            file_format=file_fmt,
            date_format=date_fmt,
            forbidden_characters=forb_mode,
            space_replacer=space_rep,
            creator_options=self._creator_options,
            sample_creator=sample_creator,
        )
        if err:
            preview_widget.update(err)
            preview_widget.add_class("-error")
        else:
            preview_widget.update(rendered)
            preview_widget.remove_class("-error")

    # --- Auth & Profiles Tab ---

    def _refresh_auth_tab(self) -> None:
        summary = self._auth_loader()
        self._auth_summary = summary

        header_text = (
            f"Default Profile: {summary.default_profile}\n"
            f"File: {summary.auth_file}"
        )
        self.query_one("#se_auth_header", Static).update(header_text)

        field_lines = "\n".join(
            f"  {key}: {masked}" for key, masked in summary.masked_fields
        )
        self.query_one("#se_auth_fields", Static).update(field_lines)

        bar = self.query_one("#ofsc_status_bar", StatusBar)
        cur = bar.snapshot
        bar.update_snapshot(
            StatusSnapshot(
                site=summary.site,
                profile=summary.profile,
                db_backend=cur.db_backend,
                version=cur.version,
                dist_name=cur.dist_name,
                auth_status=summary.status_label,
                auth_level=summary.auth_level,
            )
        )

    def _render_connection_results(self, results: list[dict[str, str]]) -> None:
        out = Text()
        style_map = {
            "PASS": "bold green",
            "WARN": "bold yellow",
            "FAIL": "bold red",
            "SKIP": "dim",
        }
        for idx, item in enumerate(results):
            if idx:
                out.append("\n")
            status = str(item.get("status", "INFO")).upper()
            check = str(item.get("check", ""))
            detail = str(item.get("detail", ""))
            out.append(f"[{status:<4}] ", style=style_map.get(status, "white"))
            out.append(f"{check}: ", style="bold")
            out.append(detail)
        widget = self.query_one("#se_conn_results", Static)
        widget.update(out)
        widget.set_class(not bool(results), "-hidden")
        if results:
            # it's under the buttons, out of sight in most windows
            self.call_after_refresh(widget.scroll_visible, top=True, animate=False)

    # --- Search filtering ---

    def _apply_search(self, query: str) -> None:
        matches = filter_specs(query)
        matched_keys = {spec.key for spec in matches}
        for spec in SETTING_SPECS:
            row = self.query_one(f"#row_{spec.widget_id}")
            row.set_class(spec.key not in matched_keys, "-hidden")

        status_widget = self.query_one("#se_search_status", Static)
        if not query.strip():
            status_widget.update("")
            return
        noun = "match" if len(matches) == 1 else "matches"
        status_widget.update(f"{len(matches)} {noun}")
        if matches:
            tabs = self.query_one("#se_tabs", TabbedContent)
            current_tab = tabs.active
            if not any(s.tab == current_tab for s in matches):
                tabs.active = matches[0].tab

    # --- Event handlers ---

    def _track_dirty(self, key: str, value: Any) -> None:
        """A field is dirty while it differs from the saved value. Change
        messages arrive after the code that set a value has returned, also
        for values the screen sets itself (mount, Discard, a reload), so
        only the value tells an edit apart."""
        spec = SPECS_BY_KEY[key]
        saved = format_setting_for_input(spec, get_nested(self._hydrated_config, key))
        if spec.kind == "bool":
            same = bool(value) == bool(saved)
        else:
            same = isinstance(value, str) and value == str(saved)
        if same:
            self._dirty_keys.discard(key)
        else:
            self._dirty_keys.add(key)
        self._refresh_save_button()

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._updating_controls or not self.is_mounted:
            return
        iid = event.input.id or ""
        if iid == "se_search":
            self._apply_search(event.value)
            return
        key = _KEY_BY_WIDGET_ID.get(iid)
        if key is not None:
            self._track_dirty(key, event.value)
            if key in _PATH_WATCHED_KEYS:
                self._refresh_path_preview()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if self._updating_controls or not self.is_mounted:
            return
        key = _KEY_BY_WIDGET_ID.get(event.checkbox.id or "")
        if key is not None:
            self._track_dirty(key, event.value)
            if key == "content_filter_options.block_sticker_ads" and event.value:
                self._maybe_prompt_install_tesseract()

    def _maybe_prompt_install_tesseract(self) -> None:
        import ofscraper.utils.sticker_ads as sticker_ads

        if sticker_ads.find_tesseract():
            return
        url = sticker_ads.TESSERACT_REPO_URL
        msg = (
            "Do you wish to install Tesseract OCR for advanced ad detection?\n\n"
            f"[link={url}]Click here to find out more about Tesseract[/link]\n"
            f"({url})"
        )

        def _on_choice(confirmed: bool | None) -> None:
            if confirmed:
                self.notify("Installing Tesseract OCR...")
                self._install_tesseract_worker()

        self.app.push_screen(
            ConfirmModal(
                "Install Tesseract OCR?",
                msg,
                confirm_label="Yes, Install",
                cancel_label="Not Now",
            ),
            _on_choice,
        )

    @work(thread=True)
    def _install_tesseract_worker(self) -> None:
        import ofscraper.utils.sticker_ads as sticker_ads

        ok, message = sticker_ads.install_tesseract()
        self.app.call_from_thread(
            self.notify,
            message,
            severity="information" if ok else "warning",
            timeout=10,
        )

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._updating_controls or not self.is_mounted:
            return
        sid = event.select.id or ""
        if sid == "se_preview_creator":
            self._refresh_path_preview()
            return
        key = _KEY_BY_WIDGET_ID.get(sid)
        if key is not None:
            self._track_dirty(key, event.value)
            if key in _PATH_WATCHED_KEYS:
                self._refresh_path_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "se_btn_save":
            self._save_changes()
        elif bid == "se_btn_discard":
            self._hydrate_from_config(self._persisted_config, mark_all_dirty=False)
            self._set_status("Changes discarded.")
        elif bid == "se_btn_reset":
            self._confirm_reset_defaults()
        elif bid == "se_btn_close":
            self.dismiss(self._saved_any)
        elif bid == "se_btn_ovr_save":
            self._save_override_entry()
        elif bid == "se_btn_ovr_remove":
            self._remove_override_entry()
        elif bid == "se_btn_browser_login":
            self._run_auth_flow(self._browser_login_runner or _default_browser_login)
        elif bid == "se_btn_manual_auth":
            self._run_auth_flow(self._manual_auth_runner or _default_manual_auth)
        elif bid == "se_btn_test_conn":
            self._start_test_connection()
        elif bid == "se_btn_switch_site":
            self._open_switch_site_modal()
        elif bid == "se_btn_switch_profile":
            self._open_profile_modal(permanent=False)
        elif bid == "se_btn_default_profile":
            self._open_profile_modal(permanent=True)
        elif bid == "se_btn_create_profile":
            self._open_create_profile_modal()
        elif bid == "se_btn_rename_profile":
            self._open_rename_profile_modal()
        elif bid == "se_btn_delete_profile":
            self._open_delete_profile_modal()

    # --- Actions ---

    def action_focus_search(self) -> None:
        self.query_one("#se_search", Input).focus()

    def action_save_now(self) -> None:
        self._save_changes()

    def action_close_screen(self) -> None:
        self.dismiss(self._saved_any)

    def _save_changes(self) -> None:
        draft = self.collect_draft()
        updated, errors = apply_draft_to_config(
            self._persisted_config,
            draft,
            dirty_keys=self._dirty_keys,
        )
        for spec in SETTING_SPECS:
            self._set_field_error(spec, errors.get(spec.key))
        if errors:
            first_key = next(iter(errors))
            noun = "field" if len(errors) == 1 else "fields"
            self._set_status(f"Fix {len(errors)} invalid {noun} before saving.", level="error")
            tabs = self.query_one("#se_tabs", TabbedContent)
            tabs.active = SPECS_BY_KEY[first_key].tab
            return
        if self._overrides_dirty:
            updated["creator_options"] = copy.deepcopy(self._creator_options)
            updated["type_options"] = copy.deepcopy(self._type_options)
        try:
            self._config_saver(updated)
        except (OSError, ValueError) as exc:
            self._set_status(f"Could not save config: {exc}", level="error")
            return
        self._persisted_config = updated
        self._hydrated_config = hydrate_config_values(updated)
        self._dirty_keys.clear()
        self._overrides_dirty = False
        self._refresh_save_button()
        self._saved_any = True
        self._set_status("Settings saved.", level="ok")

    def _confirm_reset_defaults(self) -> None:
        def _on_confirmed(confirmed: bool | None) -> None:
            if not confirmed:
                return
            defaults = self._defaults_loader()
            self._hydrate_from_config(defaults, mark_all_dirty=True)
            self._set_status("Loaded built-in defaults. Save to apply.")

        self.app.push_screen(
            ConfirmModal(
                "Reset to Defaults",
                "Reset all settings in the editor to built-in defaults? "
                "Nothing is written until you Save.",
                confirm_label="Reset",
                destructive=True,
            ),
            _on_confirmed,
        )

    def _run_auth_flow(self, runner: Callable[[], None]) -> None:
        from ofscraper.prompts.cancel import cancel_scope

        suspend_ctx = (
            self.app.suspend()
            if getattr(self.app, "_driver", None) is not None
            and not getattr(self.app, "is_headless", False)
            else contextlib.nullcontext()
        )
        error_message: str | None = None
        with suspend_ctx:
            try:
                with cancel_scope():
                    _run_outside_event_loop(runner)
            except (OSError, ValueError, RuntimeError) as exc:
                error_message = f"Auth update failed: {exc}"
            except Exception as exc:  # noqa: BLE001 - logged with its traceback by log_unexpected
                # a bug in a login flow: keep the screen open and log it
                error_message = log_unexpected("Auth update", exc)
        if error_message is not None:
            self._set_status(error_message, level="error")
            return
        self._refresh_auth_tab()
        self._set_status("Auth status refreshed.", level="ok")

    def _start_test_connection(self) -> None:
        self.query_one("#se_btn_test_conn", Button).disabled = True
        self._set_status("Running connection checks...")
        self._run_test_connection_worker()

    @work(thread=True, exclusive=True)
    def _run_test_connection_worker(self) -> None:
        try:
            results = self._connection_tester(True)
        except (OSError, ValueError, RuntimeError) as exc:
            self.app.call_from_thread(self._finish_test_connection, None, str(exc))
            return
        self.app.call_from_thread(self._finish_test_connection, results, None)

    def _finish_test_connection(
        self,
        results: list[dict[str, str]] | None,
        error: str | None,
    ) -> None:
        if not self.is_attached:
            return
        self.query_one("#se_btn_test_conn", Button).disabled = False
        if error is not None or results is None:
            self._set_status(f"Connection test failed: {error}", level="error")
            return
        # what needs a look first: the list is longer than most windows
        first = {"FAIL": 0, "WARN": 1}
        self._render_connection_results(sorted(results, key=lambda r: first.get(r.get("status", ""), 2)))
        failed = [r for r in results if r.get("status") == "FAIL"]
        warned = [r for r in results if r.get("status") == "WARN"]
        for r in failed + warned:
            log.log(
                logging.ERROR if r.get("status") == "FAIL" else logging.WARNING,
                escape_text(f"Test Connection: {r.get('status')} {r.get('check')}: {r.get('detail')}"),
            )
        if failed:
            self._set_status(f"Problems found: {_check_names(failed)}. Details are above.", level="error")
        elif warned:
            login = next((r for r in results if str(r.get("check", "")).endswith(" login")), {})
            works = "The login works. " if login.get("status") == "PASS" else ""
            self._set_status(f"{works}Warnings: {_check_names(warned)}. Details are above.")
        else:
            self._set_status("Connection test passed.", level="ok")

    def _open_switch_site_modal(self) -> None:
        current = self._auth_summary.site_key if self._auth_summary else "onlyfans"

        def _on_chosen(selection: tuple[str, str] | None) -> None:
            if not selection:
                return
            site_key, scope = selection
            try:
                self._site_switcher(site_key, scope)
            except TypeError:
                self._site_switcher(site_key)
            self._refresh_auth_tab()
            site_label = {"onlyfans": "OnlyFans", "fansly": "Fansly"}.get(
                site_key, site_key.title()
            )
            scope_label = "this session" if scope == "session" else "profile default"
            self._set_status(f"Switched site to {site_label} ({scope_label}).", level="ok")

        self.app.push_screen(SiteSwitchModal(current_site=current), _on_chosen)

    def _open_profile_modal(self, *, permanent: bool) -> None:
        if self._auth_summary is None:
            self._refresh_auth_tab()
        assert self._auth_summary is not None
        choices = [(p, p) for p in self._auth_summary.profiles]
        current = (
            self._auth_summary.default_profile
            if permanent
            else self._auth_summary.profile
        )
        title = "Set Default Profile" if permanent else "Switch Active Profile"

        def _on_chosen(profile_name: str | None) -> None:
            if not profile_name:
                return
            self._profile_switcher(profile_name, permanent)
            # a new default is saved in config.json
            self._reload_persisted_config()
            self._refresh_auth_tab()
            self._set_status(
                f"{'Default' if permanent else 'Active'} profile set to {profile_name}.",
                level="ok",
            )

        self.app.push_screen(
            ChoiceModal(title, choices, current=current),
            _on_chosen,
        )

    def _open_create_profile_modal(self) -> None:
        def _validate(raw: str) -> str | None:
            if not raw.strip():
                return "Profile name cannot be empty."
            return None

        def _on_created(name: str | None) -> None:
            if not name:
                return
            try:
                self._profile_creator(name.strip())
            except (OSError, ValueError) as exc:
                self._set_status(f"Could not create profile: {exc}", level="error")
                return
            self._refresh_auth_tab()
            self._set_status(f"Created profile '{name.strip()}'.", level="ok")

        self.app.push_screen(
            TextInputModal(
                "Create Profile",
                "Enter a name for the new profile:",
                placeholder="e.g. secondary_profile",
                submit_label="Create",
                validator=_validate,
            ),
            _on_created,
        )

    def _open_rename_profile_modal(self) -> None:
        if self._auth_summary is None:
            self._refresh_auth_tab()
        assert self._auth_summary is not None
        old_name = self._auth_summary.profile

        def _validate(raw: str) -> str | None:
            if not raw.strip():
                return "New profile name cannot be empty."
            return None

        def _on_renamed(new_name: str | None) -> None:
            if not new_name:
                return
            try:
                self._profile_renamer(old_name, new_name.strip())
            except (OSError, ValueError) as exc:
                self._set_status(f"Could not rename profile: {exc}", level="error")
                return
            # renaming the default profile saves its new name in config.json
            self._reload_persisted_config()
            self._refresh_auth_tab()
            self._set_status(f"Renamed profile '{old_name}' to '{new_name.strip()}'.", level="ok")

        self.app.push_screen(
            TextInputModal(
                "Rename Profile",
                f"Enter a new name for profile '{old_name}':",
                initial=old_name,
                submit_label="Rename",
                validator=_validate,
            ),
            _on_renamed,
        )

    def _open_delete_profile_modal(self) -> None:
        if self._auth_summary is None:
            self._refresh_auth_tab()
        assert self._auth_summary is not None
        choices = [(p, p) for p in self._auth_summary.profiles]

        def _on_pick(profile_name: str | None) -> None:
            if not profile_name:
                return

            def _on_confirm(confirmed: bool | None) -> None:
                if not confirmed:
                    return
                try:
                    self._profile_deleter(profile_name)
                except (OSError, ValueError) as exc:
                    self._set_status(f"Could not delete profile: {exc}", level="error")
                    return
                self._refresh_auth_tab()
                self._set_status(f"Deleted profile '{profile_name}'.", level="ok")

            self.app.push_screen(
                ConfirmModal(
                    "Delete Profile",
                    f"Permanently delete profile '{profile_name}' and its creator lists?",
                    confirm_label="Delete",
                    destructive=True,
                ),
                _on_confirm,
            )

        self.app.push_screen(
            ChoiceModal("Delete Profile", choices, message="Select a profile to delete:"),
            _on_pick,
        )


class SettingsEditorApp(LogCrashesMixin, ArrowKeysApp, App[bool]):
    """Standalone Textual App hosting :class:`SettingsEditorScreen`."""

    CSS = SETTINGS_EDITOR_CSS
    TITLE = "OF-Scraper — Settings & Auth"

    def __init__(self, **screen_kwargs: Any) -> None:
        super().__init__()
        self._screen_kwargs = screen_kwargs

    def on_mount(self) -> None:
        self.push_screen(
            SettingsEditorScreen(**self._screen_kwargs),
            self.exit,
        )


def launch_settings_editor(**kwargs: Any) -> bool:
    """Launch the Settings & Auth Editor TUI and return ``True`` if config was saved."""
    require_tui("Settings & Auth Editor")
    app = SettingsEditorApp(**kwargs)
    return bool(app.run())
