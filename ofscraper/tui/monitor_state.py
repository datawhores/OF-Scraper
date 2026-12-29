"""Pure-Python state, bounded log buffer, and thread-safe controls for the Run Monitor TUI.

This module intentionally does NOT import ``textual`` so it remains
cold-import-safe and easy to unit-test directly.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections import deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

MAX_LOG_ENTRIES = 1000

_active_control_lock = threading.Lock()
_active_control: RunControl | None = None


def get_active_run_control() -> RunControl | None:
    """Return the currently active :class:`RunControl`, if any."""
    with _active_control_lock:
        return _active_control


@contextlib.contextmanager
def run_control_scope(control: RunControl | None) -> Iterator[RunControl | None]:
    """Bind ``control`` as the active :class:`RunControl` for the duration of a run."""
    global _active_control
    with _active_control_lock:
        previous = _active_control
        _active_control = control
    try:
        yield control
    finally:
        with _active_control_lock:
            _active_control = previous

LOG_LEVEL_ORDER: dict[str, int] = {
    "DEBUG": 10,
    "INFO": 20,
    "WARNING": 30,
    "ERROR": 40,
}


@dataclass(slots=True)
class CreatorProgress:
    """Mutable per-creator transfer counters shown in the Run Monitor table."""

    username: str
    total: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    stopped: int = 0
    status: str = "queued"  # "queued" | "scanning" | "running" | "done" | "failed" | "skipped" | "cancelled"

    @property
    def completed(self) -> int:
        return self.downloaded + self.skipped + self.failed + self.stopped


@dataclass(frozen=True, slots=True)
class FailedItem:
    """Single failed media item tracked for live review and post-run retry."""

    username: str
    media_id: str
    post_id: str
    media_type: str
    reason: str


@dataclass(frozen=True, slots=True)
class LogEntry:
    """Bounded log entry for the Run Monitor log pane."""

    level: str
    message: str
    markup: bool = False


class RunControl:
    """Thread-safe Pause/Resume, Skip Creator, and Graceful Cancel coordinator."""

    def __init__(self, *, wire_download_stop: bool = True) -> None:
        self._wire_download_stop = wire_download_stop
        self._not_paused = threading.Event()
        self._not_paused.set()
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        # wakes wait_for_turn() on resume, skip and cancel
        self._changed = threading.Condition(self._lock)
        self._skipped: set[str] = set()

    @property
    def paused(self) -> bool:
        return not self._not_paused.is_set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def pause(self) -> None:
        self._not_paused.clear()

    def resume(self) -> None:
        with self._changed:
            self._not_paused.set()
            self._changed.notify_all()

    def toggle_pause(self) -> bool:
        """Toggle pause state and return the new ``paused`` boolean."""
        if self.paused:
            self.resume()
            return False
        self.pause()
        return True

    def skip_creator(self, username: str) -> None:
        if not username:
            return
        with self._changed:
            self._skipped.add(username)
            self._changed.notify_all()

    def is_skipped(self, username: str) -> bool:
        with self._lock:
            return username in self._skipped

    def request_cancel(self) -> None:
        with self._changed:
            self._cancelled.set()
            # Unblock any worker waiting on pause so it can exit promptly.
            self._not_paused.set()
            self._changed.notify_all()
        if self._wire_download_stop:
            import ofscraper.commands.scraper.actions.download.stop as stop_mod

            stop_mod.request()

    def wait_if_paused(self, timeout: float | None = None) -> bool:
        """Block while paused unless cancelled; returns True when allowed to continue."""
        if self._cancelled.is_set():
            return False
        self._not_paused.wait(timeout=timeout)
        return not self._cancelled.is_set()

    def wait_for_turn(self, username: str, timeout: float | None = None) -> bool:
        """Block while paused; True when ``username``'s next step may start.

        False once the run is cancelled or the creator skipped (a skip or a
        cancel also ends the wait), or when ``timeout`` passes still paused.
        """
        with self._changed:
            self._changed.wait_for(
                lambda: self._not_paused.is_set()
                or self._cancelled.is_set()
                or username in self._skipped,
                timeout,
            )
            return (
                self._not_paused.is_set()
                and not self._cancelled.is_set()
                and username not in self._skipped
            )


# how long one paused wait lasts before the event loop checks for a stop again
_PAUSE_POLL_SECONDS = 0.5


async def wait_for_turn(username: str) -> bool:
    """Before a creator or a media transfer starts: hold while the run is paused.

    Returns True to go on, False when the run was cancelled or ``username``
    skipped. Without an active :class:`RunControl` (no Run Monitor), it
    returns True at once and nothing changes.
    """
    ctrl = get_active_run_control()
    if ctrl is None:
        return True
    import ofscraper.commands.scraper.actions.download.stop as stop_mod

    while ctrl.paused and not ctrl.cancelled and not ctrl.is_skipped(username):
        if stop_mod.requested.is_set():
            break  # a stop from elsewhere: the stop path ends the item
        await asyncio.to_thread(ctrl.wait_for_turn, username, _PAUSE_POLL_SECONDS)
    return not ctrl.cancelled and not ctrl.is_skipped(username)


def creator_skipped(username: str) -> bool:
    """True when the active Run Monitor skipped ``username``."""
    ctrl = get_active_run_control()
    return ctrl is not None and ctrl.is_skipped(username)


class RunMonitorState:
    """Aggregates per-creator progress, failed items, and bounded logs."""

    def __init__(self, creators: Sequence[str] = ()) -> None:
        self.creators: dict[str, CreatorProgress] = {
            name: CreatorProgress(username=name) for name in creators if name
        }
        self._failed_by_key: dict[tuple[str, str], FailedItem] = {}
        self.logs: deque[LogEntry] = deque(maxlen=MAX_LOG_ENTRIES)
        self.active_creator: str | None = next(iter(self.creators), None)
        self.active_transfer: str = "Starting run..."
        self.finished: bool = False

    def ensure_creator(self, username: str) -> CreatorProgress:
        prog = self.creators.get(username)
        if prog is None:
            prog = CreatorProgress(username=username, status="running")
            self.creators[username] = prog
        return prog

    def set_creator_total(self, username: str, total: int) -> None:
        prog = self.ensure_creator(username)
        prog.total = max(0, int(total))

    def set_creator_status(self, username: str, status: str) -> None:
        prog = self.ensure_creator(username)
        prog.status = status
        if status in ("scanning", "running"):
            self.active_creator = username

    def record_item_downloaded(self, username: str, path: str) -> None:
        prog = self.ensure_creator(username)
        if prog.status in ("queued", "scanning"):
            prog.status = "running"
        self.active_creator = username
        filename = Path(path).name if path else ""
        label = f"{username}: saved {filename}" if filename else f"{username}: saved"
        if len(label) > 80:
            label = label[:77] + "..."
        self.active_transfer = label
        self.add_log("INFO", f"Downloaded [{username}] {path}")

    def record_item_finished(
        self,
        username: str,
        *,
        media_id: str = "",
        post_id: str = "",
        media_type: str = "",
        result: str = "downloaded",
        reason: str | None = None,
    ) -> None:
        prog = self.ensure_creator(username)
        if prog.status in ("queued", "scanning"):
            prog.status = "running"
        self.active_creator = username
        key = (username, str(media_id))

        item_part = f" {media_id}" if media_id else ""
        if result == "downloaded":
            prog.downloaded += 1
            self._failed_by_key.pop(key, None)
        elif result == "skipped":
            prog.skipped += 1
            self._failed_by_key.pop(key, None)
            if reason:
                self.add_log("DEBUG", f"Skipped [{username}]{item_part}: {reason}")
        elif result == "failed":
            prog.failed += 1
            reason_text = str(reason or "Unknown failure")
            self._failed_by_key[key] = FailedItem(
                username=username,
                media_id=str(media_id),
                post_id=str(post_id),
                media_type=str(media_type),
                reason=reason_text,
            )
            self.add_log("WARNING", f"Failed [{username}]{item_part}: {reason_text}")
        elif result == "stopped":
            prog.stopped += 1
            self.add_log("INFO", f"Stopped [{username}]{item_part}")

        if prog.total < prog.completed:
            prog.total = prog.completed

    def add_log(self, level: str, message: str, *, markup: bool = False) -> None:
        norm = str(level).upper()
        if norm not in LOG_LEVEL_ORDER:
            norm = "INFO"
        self.logs.append(LogEntry(level=norm, message=str(message), markup=markup))

    @property
    def failed_items(self) -> list[FailedItem]:
        return list(self._failed_by_key.values())

    def failed_usernames(self) -> list[str]:
        return list(dict.fromkeys(item.username for item in self._failed_by_key.values()))

    def filtered_logs(self, min_level: str = "INFO") -> list[LogEntry]:
        threshold = LOG_LEVEL_ORDER.get(min_level.upper(), LOG_LEVEL_ORDER["INFO"])
        return [
            entry
            for entry in self.logs
            if LOG_LEVEL_ORDER.get(entry.level, 20) >= threshold
        ]

    def overall_progress(self) -> tuple[int, int]:
        completed = sum(p.completed for p in self.creators.values())
        total = sum(max(p.total, p.completed) for p in self.creators.values())
        return completed, total
