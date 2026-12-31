import contextlib
import datetime
import logging
import threading
from typing import ClassVar

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.dom import NoActiveAppError
from textual.widgets import Button, Input, RichLog, Static

from ofscraper.classes.table.sections.table import DataTableExtended


class LiveConsole(RichLog):
    """Thread-safe RichLog sink for OF-Scraper's shared TextHandler."""

    def on_unmount(self) -> None:
        import ofscraper.utils.logs.logger as logger

        logger.remove_widget(self)

    def format_log_record(self, message: str, record: logging.LogRecord) -> Text:
        cleaned = message.rstrip()
        if not cleaned.strip():
            return Text("")
        stamp = datetime.datetime.fromtimestamp(record.created).strftime("%H:%M")
        line = Text()
        line.append(f"{stamp} ", style="dim")
        if record.levelno >= logging.ERROR:
            line.append("ERR ", style="bold red")
            line.append(cleaned, style="red")
        elif record.levelno >= logging.WARNING:
            line.append("WARN ", style="bold yellow")
            line.append(cleaned, style="yellow")
        elif record.levelno < logging.INFO:
            line.append(cleaned, style="dim")
        else:
            line.append(cleaned)
        return line

    def _write_separated(self, *args, **kwargs):
        content = args[0] if args else kwargs.get("content", "")
        if not str(content).strip():
            return self
        if self.lines:
            super().write("", scroll_end=False)
        return super().write(*args, **kwargs)

    def write(self, *args, **kwargs):
        if not self.is_mounted:
            return self
        try:
            app = self.app
        except (NoActiveAppError, RuntimeError):
            return self
        app_thread = getattr(app, "_thread_id", None)
        if app_thread is not None and app_thread != threading.get_ident():
            with contextlib.suppress(NoActiveAppError, RuntimeError):
                app.call_from_thread(self._write_separated, *args, **kwargs)
            return self
        with contextlib.suppress(NoActiveAppError, RuntimeError):
            return self._write_separated(*args, **kwargs)
        return self


class LiveStreamTable(DataTableExtended):
    COPY_COLUMNS: ClassVar[set[str]] = {"username", "detail"}


def compose_live_tui():
    with Horizontal(id="telemetry_bar"):
        yield Static("", id="telemetry_left", classes="telemetry_col", markup=True)
        yield Static("", id="telemetry_mid", classes="telemetry_col", markup=True)
        yield Static("", id="telemetry_right", classes="telemetry_col", markup=True)

    with Vertical(id="action_bar"):
        with Horizontal(id="action_row_1", classes="action_row"):
            yield Button("Poll Now (p)", id="btn_poll", compact=True, variant="primary")
            yield Button("Start All (a)", id="btn_start_all", compact=True, variant="success")
            yield Button("Stop All (S)", id="btn_stop_all", compact=True, variant="warning")
            yield Button("Pause Polls (Space)", id="btn_pause", compact=True)
            yield Button("Slots -", id="btn_slots_down", compact=True)
            yield Button("Slots +", id="btn_slots_up", compact=True)
        with Horizontal(id="action_row_2", classes="action_row"):
            yield Button("Following: ON (w)", id="btn_toggle_following", compact=True, variant="success")
            yield Button("+ Add (u)", id="btn_show_add_user", compact=True, variant="primary")
            yield Button("Chat: OFF (c)", id="btn_toggle_chat", compact=True)
            yield Button("Filter: Online (f)", id="btn_filter_active", compact=True, variant="success")
            yield Button("Search (/)", id="btn_search", compact=True)
            yield Button("Clear Ended (x)", id="btn_clear_ended", compact=True)
            yield Button("Stop & Quit (q)", id="btn_quit", compact=True, variant="error")
        with Horizontal(id="search_bar", classes="-hidden"):
            yield Input(
                placeholder="Filter creators (Enter: table, Esc: clear)",
                id="search_input",
            )
            yield Button("Done", id="btn_done_search", compact=True, variant="primary")
            yield Button("Clear (Esc)", id="btn_clear_search", compact=True)

    with Vertical(id="streams_container"):
        yield LiveStreamTable(id="streams_table")

    with Horizontal(id="bottom_split"):
        with Vertical(id="log_pane", classes="pane_box"):
            yield Static("Activity & Scraper Logs", classes="pane_title")
            # min_width=0: RichLog's default (78) lays lines out wider than a
            # narrow pane and cuts off their right
            yield LiveConsole(
                id="live_console", wrap=True, min_width=0, highlight=False, markup=False, max_lines=1000
            )
        with Vertical(id="chat_pane", classes="pane_box"):
            yield Static("Live Chat", id="chat_pane_title", classes="pane_title")
            yield RichLog(
                id="live_chat_log", wrap=True, min_width=0, highlight=False, markup=False, max_lines=1000
            )

    yield Static(
        "[bold cyan]\\[s][/bold cyan] Stop "
        "[bold cyan]\\[r][/bold cyan] Resume "
        "[bold cyan]\\[v][/bold cyan] Watch "
        "[bold cyan]\\[d][/bold cyan] Remove "
        "[bold cyan]\\[o][/bold cyan] Folder "
        "[bold cyan]\\[+/-][/bold cyan] Slots "
        "[bold cyan]\\[Esc][/bold cyan] Leave",
        id="keybind_footer",
        markup=True,
    )
