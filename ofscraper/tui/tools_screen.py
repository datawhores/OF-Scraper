"""Tools, Diagnostics (Doctor), Maintenance Workflows, and Manual URLs TUI screen.

Import this module lazily when launching the TUI so ``textual`` is never loaded
during cold CLI imports.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from typing import ClassVar

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import Screen
from textual.widgets import (
    Button,
    Checkbox,
    Input,
    Select,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

from ofscraper.classes.table.sections.table import DataTableExtended
from ofscraper.tui.arrow_keys import ArrowKeysApp
from ofscraper.tui.errors import LogCrashesMixin, log_unexpected
from ofscraper.tui.guard import require_tui
from ofscraper.tui.outside_loop import run_outside_event_loop
from ofscraper.tui.run_config import MEDIATYPE_CHOICES
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot
from ofscraper.tui.theme import SHARED_TUI_CSS
from ofscraper.tui.tools_model import (
    MAINTENANCE_TOOLS,
    TOOL_LABELS,
    DoctorResult,
    ToolRunResult,
    _plural,
    build_manual_cli_command,
    build_tool_cli_command,
    parse_manual_urls,
    run_doctor_checks,
    run_maintenance_tool,
    run_verify_tool,
    run_verify_undo,
    validate_manual_urls,
)
from ofscraper.tui.widgets import ConfirmModal, ResponsiveFooter, StatusBar

TOOLS_SCREEN_CSS = (
    SHARED_TUI_CSS
    + """
#td_root {
    height: 1fr;
    width: 100%;
    layout: vertical;
}

#td_tabs {
    height: 1fr;
    width: 100%;
}

.td_tab_body {
    height: 1fr;
    width: 100%;
    padding: 0 1;
    layout: vertical;
}

.td_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-top: 1;
    margin-bottom: 1;
    align-vertical: middle;
}

.td_bar Button {
    min-width: 6;
    margin-right: 1;
}

.td_bar Button.-hidden {
    display: none;
}

.td_bar Input {
    width: 1fr;
    margin-right: 1;
}

.td_bar Checkbox {
    width: auto;
    height: auto;
    padding: 0;
    border: none;
    margin-right: 2;
}

.td_scroll {
    height: 1fr;
    width: 100%;
    border: solid $panel;
    padding: 1;
}

#td_verify_table {
    height: 1fr;
    width: 100%;
}

#td_manual_urls {
    height: 10;
    width: 100%;
    margin-bottom: 1;
}

#td_manual_preview, #td_maint_preview {
    height: auto;
    width: 100%;
    padding: 0 1;
    background: $panel;
    color: $accent;
    margin-bottom: 1;
}

.td_status {
    height: auto;
    color: $text-muted;
    margin-bottom: 1;
}

.td_status.-error {
    color: $error;
}

.td_status.-ok {
    color: $success;
}

#td_bottom_bar {
    height: auto;
    width: 100%;
    padding: 0 1;
    border-top: solid $primary;
    background: $surface;
    layout: horizontal;
}

#td_bottom_bar Button {
    min-width: 6;
    margin: 1 1 1 0;
}
"""
)


def _default_manual_download(urls: Sequence[str], mediatypes: Sequence[str]) -> bool:
    """Download the links; True when Ctrl+C stopped it."""
    import ofscraper.commands.manual as manual_cmd
    import ofscraper.commands.scraper.actions.download.stop as stop
    import ofscraper.utils.live.screens as progress_utils
    import ofscraper.utils.settings as settings

    saved = settings.get_args(copy=True)
    args = settings.get_args(copy=True)
    args.url = list(urls)
    args.mediatypes = list(mediatypes)
    settings.update_args(args)
    quitting = False
    try:
        # the TUI is suspended: output shows, and the live display the
        # download starts is stopped before the TUI comes back
        with progress_utils.quiet_while_tui_runs(quiet=False), stop.interrupt_handler():
            run_outside_event_loop(lambda: manual_cmd.manual_download(list(urls)))
        return stop.requested.is_set()
    except KeyboardInterrupt:
        # quits without waiting for the download's thread: it has to keep
        # seeing the stop, and the options it was started with
        quitting = True
        stop.request()
        raise
    finally:
        if not quitting:
            stop.clear()
            settings.update_args(saved)


class MaintenanceDone(Message):
    """A maintenance tool finished in the worker thread."""

    def __init__(self, result: ToolRunResult) -> None:
        super().__init__()
        self.result = result


def _default_merge_runner() -> bool:
    """Run the interactive merge; True when Esc left it."""
    import ofscraper.utils.live.screens as progress_utils
    import ofscraper.utils.merge as merge_mod
    from ofscraper.prompts.cancel import cancel_scope

    left = True
    with progress_utils.quiet_while_tui_runs(quiet=False), cancel_scope():
        run_outside_event_loop(merge_mod.merge_runner)
        left = False
    return left


class ToolsDiagnosticsScreen(Screen[None]):
    """Interactive Doctor, Verify Library, Maintenance Tools, and Manual URLs screen."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "close_screen", "Back"),
        Binding("q", "close_screen", "Back", show=False),
    ]

    def __init__(
        self,
        *,
        initial_tab: str = "tab_doctor",
        snapshot: StatusSnapshot | None = None,
        doctor_runner: Callable[[bool], tuple[list[DoctorResult], str]] | None = None,
        verify_runner: Callable[[str, bool, bool], ToolRunResult] | None = None,
        verify_undo_runner: Callable[[str, bool], ToolRunResult] | None = None,
        maint_runner: Callable[[str, str, str, bool], ToolRunResult] | None = None,
        merge_runner: Callable[[], bool | None] | None = None,
        manual_runner: Callable[[Sequence[str], Sequence[str]], bool | None] | None = None,
        open_auth_callback: Callable[[], None] | None = None,
        auto_run_doctor: bool = True,
    ) -> None:
        super().__init__()
        self._initial_tab = initial_tab
        self._snapshot = snapshot
        self._doctor_runner = (
            doctor_runner
            if doctor_runner is not None
            else (lambda online: run_doctor_checks(online=online))
        )
        self._verify_runner = (
            verify_runner
            if verify_runner is not None
            else (
                lambda path, apply, allow_missing: run_verify_tool(
                    path, apply=apply, allow_missing=allow_missing
                )
            )
        )
        self._verify_undo_runner = (
            verify_undo_runner
            if verify_undo_runner is not None
            else (lambda undo_file, apply: run_verify_undo(undo_file, apply=apply))
        )
        self._maint_runner = (
            maint_runner
            if maint_runner is not None
            else (
                lambda tool, path, extra, apply: run_maintenance_tool(
                    tool, path, extra, apply=apply
                )
            )
        )
        self._merge_runner = merge_runner or _default_merge_runner
        self._manual_runner = manual_runner or _default_manual_download
        self._open_auth_callback = open_auth_callback
        self._auto_run_doctor = auto_run_doctor

        self._last_doctor_report: str = ""
        self._last_undo_files: tuple[str, ...] = ()
        self._maint_printed: list[str] = []
        self._capturing_print = False

    def compose(self) -> ComposeResult:
        snap = self._snapshot or collect_status_snapshot()
        yield StatusBar(snap)

        with Vertical(id="td_root"):
            with TabbedContent(initial=self._initial_tab, id="td_tabs"):
                with TabPane("Doctor & Health", id="tab_doctor"):
                    with Vertical(classes="td_tab_body"):
                        with Horizontal(classes="td_bar"):
                            yield Button("Run Offline Check", id="td_btn_doc_offline", variant="primary", compact=True)
                            yield Button("Run Online Check", id="td_btn_doc_online", compact=True)
                            yield Button("Open Auth Settings", id="td_btn_doc_auth", compact=True)
                            yield Button("Copy Redacted Report", id="td_btn_doc_copy", compact=True)
                        yield Static("", id="td_doctor_status", classes="td_status")
                        with VerticalScroll(classes="td_scroll"):
                            idle_doc = (
                                "Running offline checks..."
                                if self._auto_run_doctor
                                else "Click 'Run Offline Check' to inspect setup."
                            )
                            yield Static(idle_doc, id="td_doctor_results")

                with TabPane("Verify Library", id="tab_verify"):
                    with Vertical(classes="td_tab_body"):
                        with Horizontal(classes="td_bar"):
                            yield Input(
                                placeholder="Path to user_data.db or .data folder...",
                                id="td_verify_path",
                            )
                            yield Checkbox("Reset even if mostly missing", value=False, id="td_verify_allow_missing")
                        with Horizontal(classes="td_bar"):
                            yield Button("Preview (Dry Run)", id="td_btn_verify_preview", variant="primary", compact=True)
                            yield Button("Apply", id="td_btn_verify_apply", compact=True)
                            yield Button("Undo Last Apply", id="td_btn_verify_undo", disabled=True, compact=True)
                        yield Static("", id="td_verify_status", classes="td_status")
                        yield DataTableExtended(
                            id="td_verify_table",
                            cursor_type="row",
                            zebra_stripes=True,
                        )

                with TabPane("Maintenance Tools", id="tab_maintenance"):
                    with Vertical(classes="td_tab_body"):
                        yield Select(
                            [(label, key) for key, label in MAINTENANCE_TOOLS],
                            value=MAINTENANCE_TOOLS[0][0],
                            allow_blank=False,
                            id="td_tool_select",
                        )
                        with Horizontal(classes="td_bar"):
                            yield Input(
                                placeholder="Target folder / database path (optional for some tools)...",
                                id="td_maint_path",
                            )
                            yield Input(
                                placeholder="Extra CLI args (optional)...",
                                id="td_maint_args",
                            )
                        yield Static("", id="td_maint_preview")
                        with Horizontal(classes="td_bar"):
                            yield Button("Preview (Dry Run)", id="td_btn_maint_preview", variant="primary", compact=True)
                            yield Button("Apply", id="td_btn_maint_apply", compact=True)
                        yield Static("", id="td_maint_status", classes="td_status")
                        with VerticalScroll(classes="td_scroll"):
                            yield Static("Select a tool and run Preview to review changes safely.", id="td_maint_output")

                with TabPane("Manual URLs", id="tab_manual"):
                    with Vertical(classes="td_tab_body"):
                        yield Static("Paste OnlyFans / Fansly URLs or post IDs (one per line or comma-separated):")
                        yield TextArea("", id="td_manual_urls")
                        with Horizontal(classes="td_bar"):
                            for mt in MEDIATYPE_CHOICES:
                                yield Checkbox(mt, value=True, id=f"td_mt_{mt.lower()}")
                            yield Button("Download URLs", id="td_btn_manual_download", variant="primary", compact=True)
                        yield Static("", id="td_manual_preview")
                        yield Static("", id="td_manual_status", classes="td_status")

            with Horizontal(id="td_bottom_bar"):
                yield Button("Close", id="td_btn_close", compact=True)

        yield ResponsiveFooter()

    def on_mount(self) -> None:
        table = self.query_one("#td_verify_table", DataTableExtended)
        for key, label in (
            ("creator", "Creator"),
            ("checked", "Checked"),
            ("missing", "Missing"),
            ("empty", "Empty"),
            ("size_differs", "Size Diff"),
            ("mode", "Mode"),
        ):
            table.add_column(label, key=key)

        self._refresh_maint_preview()
        self._sync_maint_controls()
        self._refresh_manual_preview()
        if self._auto_run_doctor:
            self._start_doctor(online=False)

    def _suspend_context(self):
        return (
            self.app.suspend()
            if getattr(self.app, "_driver", None) is not None
            and not getattr(self.app, "is_headless", False)
            else contextlib.nullcontext()
        )

    # --- Doctor (non-blocking worker) ---

    def _start_doctor(self, *, online: bool) -> None:
        mode = "online" if online else "offline"
        self._set_status("#td_doctor_status", f"Running doctor ({mode})...")
        self.query_one("#td_btn_doc_offline", Button).disabled = True
        self.query_one("#td_btn_doc_online", Button).disabled = True
        self._doctor_worker(online)

    @work(thread=True, exclusive=True, group="doctor")
    def _doctor_worker(self, online: bool) -> None:
        try:
            items, raw_text = self._doctor_runner(online)
        except (OSError, ValueError, RuntimeError) as exc:
            self.app.call_from_thread(self._finish_doctor, online, None, "", str(exc))
            return
        self.app.call_from_thread(self._finish_doctor, online, items, raw_text, None)

    def _finish_doctor(
        self,
        online: bool,
        items: list[DoctorResult] | None,
        raw_text: str,
        error: str | None,
    ) -> None:
        if not self.is_attached:
            return
        self.query_one("#td_btn_doc_offline", Button).disabled = False
        self.query_one("#td_btn_doc_online", Button).disabled = False
        if error is not None or items is None:
            self._set_status("#td_doctor_status", f"Doctor failed: {error}", level="error")
            return
        self._last_doctor_report = raw_text
        styled = Text()
        style_map = {
            "PASS": "bold green",
            "WARN": "bold yellow",
            "FAIL": "bold red",
            "SKIP": "dim",
        }
        for idx, item in enumerate(items):
            if idx:
                styled.append("\n")
            styled.append(f"[{item.status:<4}] ", style=style_map.get(item.status, "white"))
            styled.append(f"{item.check}: ", style="bold")
            styled.append(item.detail)
        self.query_one("#td_doctor_results", Static).update(styled)

        fails = sum(1 for i in items if i.status == "FAIL")
        warns = sum(1 for i in items if i.status == "WARN")
        mode = "online" if online else "offline"
        if fails:
            self._set_status(
                "#td_doctor_status",
                f"Doctor ({mode}): {_plural(fails, 'failure')}, {_plural(warns, 'warning')}.",
                level="error",
            )
        elif warns:
            self._set_status(
                "#td_doctor_status",
                f"Doctor ({mode}): {_plural(warns, 'warning')}, 0 failures.",
            )
        else:
            self._set_status(
                "#td_doctor_status",
                f"Doctor ({mode}): all checks passed.",
                level="ok",
            )

    def _open_auth_settings(self) -> None:
        if self._open_auth_callback is not None:
            self._open_auth_callback()
            return
        from ofscraper.tui.settings_editor import SettingsEditorScreen

        self.app.push_screen(SettingsEditorScreen(initial_tab="tab_auth"))

    # --- Verify Library (non-blocking worker) ---

    def _start_verify(self, *, apply: bool) -> None:
        path = self.query_one("#td_verify_path", Input).value
        allow_missing = self.query_one("#td_verify_allow_missing", Checkbox).value
        self._set_status("#td_verify_status", f"Running verify ({'apply' if apply else 'preview'})...")
        self.query_one("#td_btn_verify_preview", Button).disabled = True
        self.query_one("#td_btn_verify_apply", Button).disabled = True
        self._verify_worker(path, apply, allow_missing)

    @work(thread=True, exclusive=True, group="verify")
    def _verify_worker(self, path: str, apply: bool, allow_missing: bool) -> None:
        result = self._verify_runner(path, apply, allow_missing)
        self.app.call_from_thread(self._finish_verify, result)

    def _finish_verify(self, result: ToolRunResult) -> None:
        if not self.is_attached:
            return
        self.query_one("#td_btn_verify_preview", Button).disabled = False
        self.query_one("#td_btn_verify_apply", Button).disabled = False
        self._set_status(
            "#td_verify_status",
            result.summary,
            level="ok" if result.ok else "error",
        )
        table = self.query_one("#td_verify_table", DataTableExtended)
        table.clear(columns=False)
        for row in result.verify_rows:
            table.add_row(
                row.creator,
                str(row.checked),
                Text(str(row.missing), style="bold red" if row.missing else "dim"),
                Text(str(row.empty), style="bold yellow" if row.empty else "dim"),
                Text(str(row.size_differs), style="yellow" if row.size_differs else "dim"),
                "Applied" if row.applied else "Preview",
            )
        if result.undo_files:
            self._last_undo_files = result.undo_files
            self.query_one("#td_btn_verify_undo", Button).disabled = False

    def _confirm_verify_apply(self) -> None:
        def _on_confirmed(confirmed: bool | None) -> None:
            if confirmed:
                self._start_verify(apply=True)

        self.app.push_screen(
            ConfirmModal(
                "Apply Verify Changes",
                "Mark missing/empty files as not downloaded in the database? "
                "An undo file will be created first.",
                confirm_label="Apply",
                destructive=True,
            ),
            _on_confirmed,
        )

    def _start_verify_undo_last(self) -> None:
        if not self._last_undo_files:
            self._set_status("#td_verify_status", "No undo file available.", level="error")
            return
        self._set_status("#td_verify_status", "Running verify undo...")
        self.query_one("#td_btn_verify_undo", Button).disabled = True
        self._verify_undo_worker(self._last_undo_files)

    @work(thread=True, exclusive=True, group="verify")
    def _verify_undo_worker(self, undo_files: tuple[str, ...]) -> None:
        results = [self._verify_undo_runner(path, True) for path in undo_files]
        self.app.call_from_thread(self._finish_verify_undo, results)

    def _finish_verify_undo(self, results: list[ToolRunResult]) -> None:
        if not self.is_attached:
            return
        self.query_one("#td_btn_verify_undo", Button).disabled = False
        all_ok = all(r.ok for r in results)
        if len(results) <= 1:
            summary = results[0].summary if results else "Nothing to undo."
        else:
            ok_count = sum(1 for r in results if r.ok)
            fail_count = len(results) - ok_count
            if fail_count:
                summary = f"Undid {_plural(ok_count, 'database')}; {fail_count} failed."
            else:
                summary = f"Undid {_plural(ok_count, 'database')}."
        self._set_status("#td_verify_status", summary, level="ok" if all_ok else "error")

    # --- Maintenance Tools ---

    def _current_tool_name(self) -> str:
        tool_val = self.query_one("#td_tool_select", Select).value
        return str(tool_val) if isinstance(tool_val, str) else "import_ofdl"

    def _sync_maint_controls(self) -> None:
        if not self.is_mounted:
            return
        tool_name = self._current_tool_name()
        preview_btn = self.query_one("#td_btn_maint_preview", Button)
        apply_btn = self.query_one("#td_btn_maint_apply", Button)
        if tool_name == "health":
            preview_btn.label = "Run Check"
            preview_btn.remove_class("-hidden")
            apply_btn.add_class("-hidden")
        elif tool_name == "merge":
            preview_btn.add_class("-hidden")
            apply_btn.label = "Launch Merge"
            apply_btn.variant = "primary"
            apply_btn.remove_class("-hidden")
        else:
            preview_btn.label = "Preview (Dry Run)"
            preview_btn.remove_class("-hidden")
            apply_btn.label = "Apply"
            apply_btn.variant = "default"
            apply_btn.remove_class("-hidden")

    def _refresh_maint_preview(self) -> None:
        tool_name = self._current_tool_name()
        path = self.query_one("#td_maint_path", Input).value
        extra = self.query_one("#td_maint_args", Input).value
        cmd = build_tool_cli_command(tool_name, path, extra, apply=False)
        self.query_one("#td_maint_preview", Static).update(f"CLI: {cmd}")

    def _start_maintenance(self, *, apply: bool) -> None:
        tool_name = self._current_tool_name()
        tool_label = TOOL_LABELS.get(tool_name, tool_name.replace("_", " ").title())
        path = self.query_one("#td_maint_path", Input).value
        extra = self.query_one("#td_maint_args", Input).value

        # The interactive merge needs the terminal: Textual stays suspended until it ends
        if tool_name == "merge" and apply:
            error_message: str | None = None
            left = False
            with self._suspend_context():
                try:
                    left = bool(self._merge_runner())
                except (OSError, ValueError, RuntimeError) as exc:
                    error_message = f"Merge failed: {exc}"
                except Exception as exc:  # noqa: BLE001 - logged with its traceback by log_unexpected
                    error_message = log_unexpected("Merge", exc)
            if error_message is not None:
                self._set_status("#td_maint_status", error_message, level="error")
                return
            if left:
                self._set_status("#td_maint_status", "Left Merge Databases.")
                self.query_one("#td_maint_output", Static).update("Left Merge Databases.")
                return
            self._set_status("#td_maint_status", "Merge Databases completed.", level="ok")
            self.query_one("#td_maint_output", Static).update("Merge Databases completed.")
            return

        if tool_name == "health":
            self._set_status("#td_maint_status", f"Running {tool_label}...")
        else:
            self._set_status("#td_maint_status", f"Running {tool_label} ({'apply' if apply else 'preview'})...")
        self.query_one("#td_btn_maint_preview", Button).disabled = True
        self.query_one("#td_btn_maint_apply", Button).disabled = True
        # The tools print their reports. Textual already owns sys.stdout and
        # hands prints from any thread to this screen as Print events, so the
        # worker never swaps sys.stdout itself
        self._maint_printed = []
        self._capture_maint_print(True)
        self._maint_worker(tool_name, path, extra, apply)

    def _capture_maint_print(self, on: bool) -> None:
        if on and not self._capturing_print:
            self.begin_capture_print()
        elif not on and self._capturing_print:
            self.end_capture_print()
        self._capturing_print = on

    def on_print(self, event: events.Print) -> None:
        if self._capturing_print:
            self._maint_printed.append(event.text)

    def on_unmount(self) -> None:
        self._capture_maint_print(False)

    @work(thread=True, exclusive=True, group="maintenance")
    def _maint_worker(self, tool_name: str, path: str, extra: str, apply: bool) -> None:
        result = self._maint_runner(tool_name, path, extra, apply)
        # posted, not call_from_thread: it then queues behind the Print events
        self.post_message(MaintenanceDone(result))

    def on_maintenance_done(self, message: MaintenanceDone) -> None:
        self._finish_maintenance(message.result)

    def _finish_maintenance(self, result: ToolRunResult) -> None:
        self._capture_maint_print(False)
        if not self.is_attached:
            return
        self.query_one("#td_btn_maint_preview", Button).disabled = False
        self.query_one("#td_btn_maint_apply", Button).disabled = False
        self._set_status(
            "#td_maint_status",
            result.summary,
            level="ok" if result.ok else "error",
        )
        printed = "".join(self._maint_printed).strip()
        self._maint_printed = []
        output = "\n".join(part for part in (printed, result.output) if part)
        self.query_one("#td_maint_output", Static).update(
            Text(output or result.summary)
        )

    def _confirm_maint_apply(self) -> None:
        tool_name = self._current_tool_name()
        tool_label = TOOL_LABELS.get(tool_name, tool_name.replace("_", " ").title())

        def _on_confirmed(confirmed: bool | None) -> None:
            if confirmed:
                self._start_maintenance(apply=True)

        if tool_name == "merge":
            modal = ConfirmModal(
                "Launch Merge Databases?",
                "Temporarily leave the TUI to run the interactive database merge tool?",
                confirm_label="Launch Merge",
                destructive=False,
            )
        else:
            modal = ConfirmModal(
                f"Apply {tool_label}?",
                f"Apply changes with {tool_label}? Run Preview first if you haven't reviewed the output.",
                confirm_label="Apply",
                destructive=True,
            )
        self.app.push_screen(modal, _on_confirmed)

    # --- Manual URLs ---

    def _selected_manual_mediatypes(self) -> tuple[str, ...]:
        return tuple(
            mt
            for mt in MEDIATYPE_CHOICES
            if self.query_one(f"#td_mt_{mt.lower()}", Checkbox).value
        )

    def _refresh_manual_preview(self) -> None:
        raw = self.query_one("#td_manual_urls", TextArea).text
        urls = parse_manual_urls(raw)
        mts = self._selected_manual_mediatypes()
        cmd = build_manual_cli_command(urls, mts)
        self.query_one("#td_manual_preview", Static).update(cmd)

    def _run_manual_download(self) -> None:
        raw = self.query_one("#td_manual_urls", TextArea).text
        urls = parse_manual_urls(raw)
        if not urls:
            self._set_status("#td_manual_status", "Paste at least one URL.", level="error")
            return
        valid, invalid = validate_manual_urls(urls)
        if invalid:
            shown = ", ".join(invalid[:3])
            extra = f" (+{len(invalid) - 3} more)" if len(invalid) > 3 else ""
            self._set_status(
                "#td_manual_status",
                f"Unrecognized {_plural(len(invalid), 'URL')}: {shown}{extra}",
                level="error",
            )
            return
        mts = self._selected_manual_mediatypes()
        if not mts:
            self._set_status("#td_manual_status", "Select at least one media type.", level="error")
            return

        error_message: str | None = None
        stopped = False
        with self._suspend_context():
            try:
                stopped = bool(self._manual_runner(valid, mts))
            except (OSError, ValueError, RuntimeError) as exc:
                error_message = f"Manual download failed: {exc}"
            except Exception as exc:  # noqa: BLE001 - logged with its traceback by log_unexpected
                error_message = log_unexpected("Manual download", exc)
        if error_message is not None:
            self._set_status("#td_manual_status", error_message, level="error")
            return
        if stopped:
            self._set_status("#td_manual_status", "Manual download stopped.")
            return
        self._set_status(
            "#td_manual_status",
            f"Completed manual download for {_plural(len(valid), 'URL')}.",
            level="ok",
        )

    # --- Shared helpers & events ---

    def _set_status(self, selector: str, message: str, *, level: str = "info") -> None:
        widget = self.query_one(selector, Static)
        widget.update(Text(message))
        widget.set_class(level == "error", "-error")
        widget.set_class(level == "ok", "-ok")

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id in {"td_maint_path", "td_maint_args"}:
            self._refresh_maint_preview()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "td_tool_select":
            self._refresh_maint_preview()
            self._sync_maint_controls()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area.id == "td_manual_urls":
            self._refresh_manual_preview()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if (event.checkbox.id or "").startswith("td_mt_"):
            self._refresh_manual_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "td_btn_doc_offline":
            self._start_doctor(online=False)
        elif bid == "td_btn_doc_online":
            self._start_doctor(online=True)
        elif bid == "td_btn_doc_auth":
            self._open_auth_settings()
        elif bid == "td_btn_doc_copy":
            if not self._last_doctor_report:
                self.notify("Run a check first before copying the report.", severity="warning")
            else:
                self.app.copy_to_clipboard(self._last_doctor_report)
                self.notify("Copied redacted report to clipboard.")
        elif bid == "td_btn_verify_preview":
            self._start_verify(apply=False)
        elif bid == "td_btn_verify_apply":
            self._confirm_verify_apply()
        elif bid == "td_btn_verify_undo":
            self._start_verify_undo_last()
        elif bid == "td_btn_maint_preview":
            self._start_maintenance(apply=False)
        elif bid == "td_btn_maint_apply":
            self._confirm_maint_apply()
        elif bid == "td_btn_manual_download":
            self._run_manual_download()
        elif bid == "td_btn_close":
            self.dismiss(None)

    def action_close_screen(self) -> None:
        self.dismiss(None)


class ToolsDiagnosticsApp(LogCrashesMixin, ArrowKeysApp, App[None]):
    """Standalone Textual App hosting :class:`ToolsDiagnosticsScreen`."""

    CSS = TOOLS_SCREEN_CSS
    TITLE = "OF-Scraper — Tools & Diagnostics"

    def __init__(self, **screen_kwargs) -> None:
        super().__init__()
        self._screen_kwargs = screen_kwargs

    def on_mount(self) -> None:
        self.push_screen(
            ToolsDiagnosticsScreen(**self._screen_kwargs),
            self.exit,
        )


def launch_tools_diagnostics(**kwargs) -> None:
    """Launch the Tools & Diagnostics TUI."""
    require_tui("Tools & Diagnostics")
    app = ToolsDiagnosticsApp(**kwargs)
    app.run()
