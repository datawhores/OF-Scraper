"""Interactive Run & Download Monitor Textual screen subscribed to ``ofscraper.utils.events``.

Import this module lazily when launching the TUI so ``textual`` is never loaded
during cold CLI imports.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any, ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import (
    Button,
    ProgressBar,
    RichLog,
    Select,
    Static,
    TabbedContent,
    TabPane,
)

import ofscraper.main.close.exit_status as exit_status
import ofscraper.utils.events as events
from ofscraper.classes.table.sections.table import DataTableExtended
from ofscraper.tui.arrow_keys import ArrowKeysApp
from ofscraper.tui.errors import LogCrashesMixin
from ofscraper.tui.guard import require_tui
from ofscraper.tui.monitor_state import (
    LOG_LEVEL_ORDER,
    MAX_LOG_ENTRIES,
    FailedItem,
    LogEntry,
    RunControl,
    RunMonitorState,
    run_control_scope,
)
from ofscraper.tui.state import StatusSnapshot, collect_status_snapshot
from ofscraper.tui.theme import SHARED_TUI_CSS
from ofscraper.tui.widgets import ConfirmModal, ResponsiveFooter, StatusBar
from ofscraper.utils.logs.classes.classes import markup_text

RUN_MONITOR_CSS = (
    SHARED_TUI_CSS
    + """
#rm_root {
    height: 1fr;
    width: 100%;
    layout: vertical;
}

#rm_header_panel {
    height: auto;
    width: 100%;
    padding: 0 1;
    margin-top: 0;
    layout: vertical;
}

#rm_status_row {
    height: 1;
    width: 100%;
    layout: horizontal;
}

#rm_active_transfer {
    width: 1fr;
    height: 1;
    overflow: hidden;
    color: $accent;
    margin-right: 1;
}

#rm_progress_summary {
    width: auto;
    height: 1;
    color: $text-muted;
}

#rm_overall_bar {
    width: 100%;
    margin-bottom: 0;
}

#rm_control_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-top: 1;
    margin-bottom: 0;
}

#rm_control_bar Button {
    min-width: 6;
    margin-right: 1;
}

#rm_tabs {
    height: 1fr;
    width: 100%;
}

.rm_tab_body {
    height: 1fr;
    width: 100%;
    padding: 0 1;
    layout: vertical;
}

#rm_creator_table, #rm_failed_table {
    height: 1fr;
    width: 100%;
}

#rm_log_bar {
    height: auto;
    width: 100%;
    layout: horizontal;
    margin-bottom: 1;
}

#rm_log_level {
    width: 24;
}

#rm_log_view {
    height: 1fr;
    width: 100%;
    border: solid $panel;
}
"""
)

_LOG_STYLES: dict[str, str] = {
    "DEBUG": "dim",
    "INFO": "white",
    "WARNING": "yellow",
    "ERROR": "bold red",
}


class _MonitorLogHandler(logging.Handler):
    """Bounded logging handler forwarding ``shared`` logger records into RunMonitorScreen."""

    def __init__(self, sink: Callable[[str, str], None]) -> None:
        super().__init__(level=logging.DEBUG)
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        level = record.levelname.upper()
        if level not in LOG_LEVEL_ORDER:
            level = "INFO" if record.levelno >= logging.INFO else "DEBUG"
        self._sink(level, self.format(record))


_CREATOR_STATUS_STYLES: dict[str, str] = {
    "queued": "dim",
    "scanning": "cyan",
    "running": "bold cyan",
    "done": "green",
    "failed": "bold red",
    "skipped": "yellow",
    "cancelled": "red",
}


def _format_creator_status(status: str) -> Text:
    style = _CREATOR_STATUS_STYLES.get(status.lower(), "white")
    return Text(status.title(), style=style)


def _format_log_line(entry: LogEntry) -> Text:
    line = Text()
    line.append(f"[{entry.level}] ", style=_LOG_STYLES.get(entry.level, "white"))
    if entry.markup:
        # shared logger messages carry Rich tags such as [bold]: show the styling, not the tags
        line.append_text(markup_text(entry.message))
    else:
        line.append(entry.message)
    return line


class RunMonitorScreen(Screen[list[FailedItem]]):
    """Live Run & Download Monitor subscribed to ``ofscraper.utils.events`` and ``shared`` logs."""

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("p", "toggle_pause", "Pause/Resume"),
        Binding("s", "skip_creator", "Skip Creator"),
        Binding("c", "cancel_run", "Cancel"),
        Binding("escape", "close_screen", "Back"),
        Binding("q", "close_screen", "Back", show=False),
    ]

    def __init__(
        self,
        creators: Sequence[str] = (),
        *,
        snapshot: StatusSnapshot | None = None,
        control: RunControl | None = None,
        worker_fn: Callable[[RunControl], None] | None = None,
        retry_callback: Callable[[list[FailedItem]], None] | None = None,
        subscribe_events: bool = True,
        attach_logger: bool = True,
        flush_interval: float = 0.1,
    ) -> None:
        super().__init__()
        self._snapshot = snapshot
        self._control = control or RunControl(wire_download_stop=True)
        self._state = RunMonitorState(creators)
        self._worker_fn = worker_fn
        self._retry_callback = retry_callback
        self._subscribe_events = subscribe_events
        self._attach_logger = attach_logger
        self._flush_interval = flush_interval

        self._state_lock = threading.Lock()
        self._dirty_creators: set[str] = set(self._state.creators)
        self._creator_row_keys: set[str] = set()
        self._failed_dirty: bool = True
        self._header_dirty: bool = True
        self._pending_logs: deque[LogEntry] = deque(maxlen=MAX_LOG_ENTRIES)
        self._log_level: str = "INFO"
        self._log_handler: _MonitorLogHandler | None = None
        self._worker_thread: threading.Thread | None = None
        self._flush_timer = None
        # a confirmed Close during a run: dismiss once the worker has finished
        self._close_when_finished = False
        self._dismissed = False

    @property
    def control(self) -> RunControl:
        return self._control

    @property
    def monitor_state(self) -> RunMonitorState:
        return self._state

    def compose(self) -> ComposeResult:
        snap = self._snapshot or collect_status_snapshot()
        yield StatusBar(snap)

        with Vertical(id="rm_root"):
            with Vertical(id="rm_header_panel"):
                with Horizontal(id="rm_status_row"):
                    yield Static(self._state.active_transfer, id="rm_active_transfer")
                    yield Static("", id="rm_progress_summary")
                yield ProgressBar(total=100, show_eta=False, id="rm_overall_bar")
                with Horizontal(id="rm_control_bar"):
                    yield Button("Pause", id="rm_btn_pause", compact=True)
                    yield Button("Skip Creator", id="rm_btn_skip", compact=True)
                    yield Button("Cancel Run", id="rm_btn_cancel", variant="error", compact=True)
                    yield Button("Retry Failed", id="rm_btn_retry", disabled=True, compact=True)
                    yield Button("Close", id="rm_btn_close", compact=True)

            with TabbedContent(initial="tab_progress", id="rm_tabs"):
                with TabPane("Progress", id="tab_progress"):
                    with Vertical(classes="rm_tab_body"):
                        yield DataTableExtended(
                            id="rm_creator_table",
                            cursor_type="row",
                            zebra_stripes=True,
                        )
                with TabPane("Failed", id="tab_failed"):
                    with Vertical(classes="rm_tab_body"):
                        yield DataTableExtended(
                            id="rm_failed_table",
                            cursor_type="row",
                            zebra_stripes=True,
                        )
                with TabPane("Logs", id="tab_logs"):
                    with Vertical(classes="rm_tab_body"):
                        with Horizontal(id="rm_log_bar"):
                            yield Select(
                                [
                                    ("Debug", "DEBUG"),
                                    ("Info+", "INFO"),
                                    ("Warnings+", "WARNING"),
                                    ("Errors", "ERROR"),
                                ],
                                value="INFO",
                                allow_blank=False,
                                id="rm_log_level",
                            )
                        # wrap at the pane's width (RichLog's min_width is 78)
                        yield RichLog(
                            id="rm_log_view", max_lines=MAX_LOG_ENTRIES, markup=False, wrap=True, min_width=0
                        )

        yield ResponsiveFooter()

    def on_mount(self) -> None:
        creator_table = self.query_one("#rm_creator_table", DataTableExtended)
        # a column is as wide as its first value, and updating a cell doesn't
        # widen it: Status starts at "Queued", so fit the longest status up front
        status_width = max(len(name) for name in ("Status", *_CREATOR_STATUS_STYLES))
        for key, label in (
            ("username", "Creator"),
            ("status", "Status"),
            ("downloaded", "Downloaded"),
            ("skipped", "Skipped"),
            ("failed", "Failed"),
            ("total", "Total"),
        ):
            creator_table.add_column(label, key=key, width=status_width if key == "status" else None)

        failed_table = self.query_one("#rm_failed_table", DataTableExtended)
        for key, label in (
            ("username", "Creator"),
            ("media_type", "Type"),
            ("reason", "Reason"),
            ("media_id", "Media ID"),
            ("post_id", "Post ID"),
        ):
            failed_table.add_column(label, key=key)

        if self._subscribe_events:
            events.subscribe("item_downloaded", self._on_event_item_downloaded)
            events.subscribe("item_finished", self._on_event_item_finished)
            events.subscribe("creator_started", self._on_event_creator_started)
            events.subscribe("creator_scanning", self._on_event_creator_scanning)
            events.subscribe("creator_finished", self._on_event_creator_finished)
            events.subscribe("run_stage", self._on_event_run_stage)

        if self._attach_logger:
            handler = _MonitorLogHandler(self._enqueue_shared_log)
            handler.setFormatter(logging.Formatter("%(message)s"))
            logging.getLogger("shared").addHandler(handler)
            self._log_handler = handler

        self.flush_now()
        self._flush_timer = self.set_interval(self._flush_interval, self.flush_now)

        if self._worker_fn is not None:
            self._worker_thread = threading.Thread(
                target=self._run_worker,
                daemon=True,
                name="ofsc-run-monitor-worker",
            )
            self._worker_thread.start()

    def on_unmount(self) -> None:
        if self._flush_timer is not None:
            self._flush_timer.stop()
            self._flush_timer = None
        if self._subscribe_events:
            events.unsubscribe("item_downloaded", self._on_event_item_downloaded)
            events.unsubscribe("item_finished", self._on_event_item_finished)
            events.unsubscribe("creator_started", self._on_event_creator_started)
            events.unsubscribe("creator_scanning", self._on_event_creator_scanning)
            events.unsubscribe("creator_finished", self._on_event_creator_finished)
            events.unsubscribe("run_stage", self._on_event_run_stage)
        if self._log_handler is not None:
            logger = logging.getLogger("shared")
            logger.removeHandler(self._log_handler)
            self._log_handler.close()
            self._log_handler = None

    # --- Thread-safe state ingestion (O(1), coalesced by timer) ---

    def _enqueue_log(self, level: str, message: str, *, markup: bool = False) -> None:
        with self._state_lock:
            self._state.add_log(level, message, markup=markup)
            self._pending_logs.append(self._state.logs[-1])

    def _enqueue_shared_log(self, level: str, message: str) -> None:
        self._enqueue_log(level, message, markup=True)

    def _on_event_creator_started(self, *, username: str = "", total: int = 0) -> None:
        uname = str(username or "unknown")
        with self._state_lock:
            # sent again with the media total: a skipped creator stays skipped
            if not self._control.is_skipped(uname):
                self._state.set_creator_status(uname, "running")
            if total:
                self._state.set_creator_total(uname, int(total))
            self._state.active_transfer = f"Working on {uname}..."
            self._dirty_creators.add(uname)
            self._header_dirty = True

    def _on_event_creator_scanning(self, *, username: str = "") -> None:
        uname = str(username or "unknown")
        with self._state_lock:
            if not self._control.is_skipped(uname):
                self._state.set_creator_status(uname, "scanning")
            self._state.active_transfer = f"Scanning {uname}'s posts..."
            self._dirty_creators.add(uname)
            self._header_dirty = True

    def _on_event_run_stage(self, *, text: str = "") -> None:
        with self._state_lock:
            if text and not self._state.finished:
                self._state.active_transfer = str(text)
                self._header_dirty = True

    def _on_event_creator_finished(self, *, username: str = "", status: str = "done") -> None:
        uname = str(username or "unknown")
        with self._state_lock:
            self._state.set_creator_status(uname, str(status or "done"))
            self._dirty_creators.add(uname)
            self._header_dirty = True

    def _on_event_item_downloaded(self, *, ele: Any = None, path: Any = "") -> None:
        with self._state_lock:
            username = str(getattr(ele, "username", "") or self._state.active_creator or "unknown")
            self._state.record_item_downloaded(username, str(path))
            self._pending_logs.append(self._state.logs[-1])
            self._dirty_creators.add(username)
            self._header_dirty = True

    def _on_event_item_finished(
        self,
        *,
        ele: Any = None,
        username: str = "",
        result: str = "downloaded",
        reason: str | None = None,
    ) -> None:
        uname = str(username or getattr(ele, "username", "") or "unknown")
        media_id = str(getattr(ele, "id", "") or "")
        post_id = str(getattr(ele, "post_id", "") or "")
        media_type = str(getattr(ele, "mediatype", "") or "")
        with self._state_lock:
            before_logs = len(self._state.logs)
            self._state.record_item_finished(
                uname,
                media_id=media_id,
                post_id=post_id,
                media_type=media_type,
                result=str(result),
                reason=reason,
            )
            if len(self._state.logs) > before_logs:
                self._pending_logs.append(self._state.logs[-1])
            self._dirty_creators.add(uname)
            if result in {"failed", "downloaded", "skipped"}:
                self._failed_dirty = True
            self._header_dirty = True

    @property
    def worker_thread(self) -> threading.Thread | None:
        return self._worker_thread

    def run_in_progress(self) -> bool:
        """True while the monitored run's worker has not finished."""
        with self._state_lock:
            finished = self._state.finished
        return self._worker_fn is not None and not finished

    def _run_worker(self) -> None:
        assert self._worker_fn is not None
        error = None
        try:
            with run_control_scope(self._control):
                self._worker_fn(self._control)
        except SystemExit as exc:
            # the run ended itself; in this thread that would otherwise look
            # like a finished run. AUTH: the site rejected the login, or none is
            # saved, and no prompt can be shown over the monitor
            if exc.code == exit_status.AUTH:
                error = "The site didn't accept the saved login. Update it in Settings & Auth, then run again."
            elif exc.code not in (0, None):
                error = f"The run stopped (exit code {exc.code})."
        except Exception as exc:  # noqa: BLE001 - shown on the screen; otherwise the run would read as complete
            error = f"Run failed: {exc}"
        finally:
            # always: a Close waiting for the run to stop is waiting on this
            self.mark_finished(error=error)

    def mark_finished(self, *, error: str | None = None) -> None:
        """Thread-safe hook to mark the monitored run complete and flush UI immediately."""
        with self._state_lock:
            self._state.finished = True
            for uname, prog in self._state.creators.items():
                if prog.status in {"queued", "scanning", "running"}:
                    prog.status = "cancelled" if self._control.cancelled else "done"
                    self._dirty_creators.add(uname)
            if error:
                self._state.add_log("ERROR", error)
                self._pending_logs.append(self._state.logs[-1])
                self._state.active_transfer = error
            elif self._control.cancelled:
                self._state.active_transfer = "Run cancelled."
                self._state.add_log("WARNING", "Run cancelled by user.")
                self._pending_logs.append(self._state.logs[-1])
            else:
                self._state.active_transfer = "Run complete."
                self._state.add_log("INFO", "Run complete.")
                self._pending_logs.append(self._state.logs[-1])
            self._header_dirty = True
            self._failed_dirty = True

        if self.is_attached:
            try:
                self.app.call_from_thread(self._after_finished)
            except RuntimeError:
                # Already on the app's UI thread
                self._after_finished()

    def _after_finished(self) -> None:
        self.flush_now()
        if self._close_when_finished:
            self._dismiss_with_failed()

    # --- Incremental O(1) UI flush (preserves cursor & scroll position) ---

    def flush_now(self) -> None:
        """Flush coalesced dirty creator cells, failed items, and queued logs to widgets."""
        if not self.is_attached:
            return

        with self._state_lock:
            dirty_creators = list(self._dirty_creators)
            self._dirty_creators.clear()
            creator_snapshots = {
                name: (
                    self._state.creators[name].status,
                    self._state.creators[name].downloaded,
                    self._state.creators[name].skipped,
                    self._state.creators[name].failed,
                    max(self._state.creators[name].total, self._state.creators[name].completed),
                )
                for name in dirty_creators
                if name in self._state.creators
            }
            failed_dirty = self._failed_dirty
            self._failed_dirty = False
            failed_snapshot = list(self._state.failed_items) if failed_dirty else None
            header_dirty = self._header_dirty
            self._header_dirty = False
            active_transfer = self._state.active_transfer
            completed, total = self._state.overall_progress()
            total_saved = sum(p.downloaded for p in self._state.creators.values())
            total_failed = sum(p.failed for p in self._state.creators.values())
            failed_count = len(self._state.failed_items)
            finished = self._state.finished
            has_failures = bool(failed_count)
            new_logs = list(self._pending_logs)
            self._pending_logs.clear()

        if header_dirty:
            self.query_one("#rm_active_transfer", Static).update(active_transfer)
            self.query_one("#rm_progress_summary", Static).update(
                f"{completed}/{total} • {total_saved} saved • {total_failed} fail"
            )
            bar = self.query_one("#rm_overall_bar", ProgressBar)
            bar.update(total=max(total, 1), progress=completed)
            retry_btn = self.query_one("#rm_btn_retry", Button)
            retry_btn.disabled = not (finished and has_failures)
            pause_btn = self.query_one("#rm_btn_pause", Button)
            pause_btn.label = "Resume" if self._control.paused else "Pause"
            pause_btn.disabled = finished
            self.query_one("#rm_btn_skip", Button).disabled = finished
            self.query_one("#rm_btn_cancel", Button).disabled = finished
            tabs = self.query_one("#rm_tabs", TabbedContent)
            tabs.get_tab("tab_failed").label = (
                f"Failed ({failed_count})" if failed_count else "Failed"
            )

        if creator_snapshots:
            creator_table = self.query_one("#rm_creator_table", DataTableExtended)
            for uname, (status, downloaded, skipped, failed, row_total) in creator_snapshots.items():
                status_text = _format_creator_status(status)
                dl_text = Text(str(downloaded), style="bold green" if downloaded else "dim")
                sk_text = Text(str(skipped), style="yellow" if skipped else "dim")
                fl_text = Text(str(failed), style="bold red" if failed else "dim")
                if uname not in self._creator_row_keys:
                    creator_table.add_row(
                        uname,
                        status_text,
                        dl_text,
                        sk_text,
                        fl_text,
                        str(row_total),
                        key=uname,
                    )
                    self._creator_row_keys.add(uname)
                else:
                    # In-place O(1) cell updates preserve cursor and scroll position
                    creator_table.update_cell_at_key(uname, "status", status_text)
                    creator_table.update_cell_at_key(uname, "downloaded", dl_text)
                    creator_table.update_cell_at_key(uname, "skipped", sk_text)
                    creator_table.update_cell_at_key(uname, "failed", fl_text)
                    creator_table.update_cell_at_key(uname, "total", str(row_total))

        if failed_snapshot is not None:
            failed_table = self.query_one("#rm_failed_table", DataTableExtended)
            failed_table.clear(columns=False)
            for item in failed_snapshot:
                failed_table.add_row(
                    item.username,
                    item.media_type,
                    Text(item.reason, style="red"),
                    item.media_id,
                    item.post_id,
                )

        if new_logs:
            threshold = LOG_LEVEL_ORDER.get(self._log_level, LOG_LEVEL_ORDER["INFO"])
            log_widget = self.query_one("#rm_log_view", RichLog)
            for entry in new_logs:
                if LOG_LEVEL_ORDER.get(entry.level, 20) >= threshold:
                    log_widget.write(_format_log_line(entry))

    def _rebuild_log_view(self) -> None:
        log_widget = self.query_one("#rm_log_view", RichLog)
        log_widget.clear()
        with self._state_lock:
            entries = self._state.filtered_logs(self._log_level)
        for entry in entries:
            log_widget.write(_format_log_line(entry))

    # --- Controls & events ---

    def action_toggle_pause(self) -> None:
        with self._state_lock:
            if self._state.finished:
                return
            paused = self._control.toggle_pause()
            self._header_dirty = True
        self._enqueue_log("INFO", "Run paused." if paused else "Run resumed.")
        self.flush_now()

    def action_skip_creator(self) -> None:
        with self._state_lock:
            if self._state.finished:
                return
            target = self._state.active_creator
            if not target:
                return
            self._control.skip_creator(target)
            self._state.set_creator_status(target, "skipped")
            self._dirty_creators.add(target)
            self._header_dirty = True
        self._enqueue_log("WARNING", f"Skipped creator: {target}")
        self.flush_now()

    def action_cancel_run(self) -> None:
        with self._state_lock:
            if self._state.finished:
                return
            self._control.request_cancel()
            self._header_dirty = True
        self._enqueue_log("WARNING", "Cancelling run...")
        self.flush_now()

    def action_close_screen(self) -> None:
        if not self.run_in_progress():
            self._dismiss_with_failed()
            return
        if self._close_when_finished:
            return  # already stopping; it closes when the run has stopped
        self.app.push_screen(
            ConfirmModal(
                "Cancel run?",
                "A run is in progress. Cancel it and close?",
                confirm_label="Cancel & close",
                cancel_label="Keep running",
                destructive=True,
            ),
            self._on_close_confirmed,
        )

    def _on_close_confirmed(self, confirmed: bool | None) -> None:
        if not confirmed:
            return
        if not self.run_in_progress():
            # it finished while the question was open
            self._dismiss_with_failed()
            return
        # the worker's mark_finished() dismisses, on this thread, once it ends
        self._close_when_finished = True
        if not self._control.cancelled:
            self.action_cancel_run()
        with self._state_lock:
            self._state.active_transfer = "Cancelling run; closing when stopped..."
            self._header_dirty = True
        self.flush_now()

    def _dismiss_with_failed(self) -> None:
        if self._dismissed:
            return
        self._dismissed = True
        with self._state_lock:
            failed = list(self._state.failed_items)
        self.dismiss(failed)

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "rm_log_level" and isinstance(event.value, str):
            self._log_level = event.value
            self._rebuild_log_view()

    def on_tabbed_content_tab_activated(
        self, event: TabbedContent.TabActivated
    ) -> None:
        if event.pane is not None and event.pane.id == "tab_logs":
            self._rebuild_log_view()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "rm_btn_pause":
            self.action_toggle_pause()
        elif bid == "rm_btn_skip":
            self.action_skip_creator()
        elif bid == "rm_btn_cancel":
            self.action_cancel_run()
        elif bid == "rm_btn_retry":
            with self._state_lock:
                failed = list(self._state.failed_items)
            if failed and self._retry_callback is not None and not self.run_in_progress():
                self._retry_callback(failed)
                # close so the retry run starts straight away
                self._dismiss_with_failed()
        elif bid == "rm_btn_close":
            self.action_close_screen()


class RunMonitorApp(LogCrashesMixin, ArrowKeysApp, App[list[FailedItem]]):
    """Standalone Textual App hosting :class:`RunMonitorScreen`."""

    CSS = RUN_MONITOR_CSS
    TITLE = "OF-Scraper — Run Monitor"

    def __init__(self, **screen_kwargs: Any) -> None:
        super().__init__()
        self._screen_kwargs = screen_kwargs
        self.monitor_screen: RunMonitorScreen | None = None

    def on_mount(self) -> None:
        self.monitor_screen = RunMonitorScreen(**self._screen_kwargs)
        self.push_screen(self.monitor_screen, self.exit)

    @property
    def worker_thread(self) -> threading.Thread | None:
        screen = self.monitor_screen
        return screen.worker_thread if screen is not None else None

    def stop_run(self) -> None:
        """After the app has exited: cancel a run still going and wait for it.

        Close asks first and waits on its own; this covers an app that ended
        another way (Ctrl+Q, an error), so the caller never restores settings
        or reopens a screen while the scrape thread still writes.
        """
        thread = self.worker_thread
        if thread is None or not thread.is_alive():
            return
        assert self.monitor_screen is not None
        self.monitor_screen.control.request_cancel()
        logging.getLogger("shared").warning("Waiting for the run to stop...")
        thread.join()


def launch_run_monitor(**kwargs: Any) -> list[FailedItem]:
    """Launch the interactive Run & Download Monitor TUI.

    Returns once the monitored run has finished, whichever way the app closed.
    """
    require_tui("Run Monitor")
    app = RunMonitorApp(**kwargs)
    try:
        return app.run() or []
    finally:
        app.stop_run()
