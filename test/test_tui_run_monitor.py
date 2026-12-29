"""Tests for the Phase 6 Interactive Run & Download Monitor TUI and runtime seams."""

from __future__ import annotations

import asyncio
import logging
import threading
from unittest.mock import AsyncMock, create_autospec

import pytest
from textual.widgets import Button, RichLog, Select
from textual.widgets.data_table import ColumnKey

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.commands.scraper.actions.download.download as download_mod
import ofscraper.commands.scraper.actions.download.stop as stop_mod
import ofscraper.commands.utils.command as command_mod
import ofscraper.tui.guard as guard
import ofscraper.utils.args.globals as global_args
import ofscraper.utils.events as events
import ofscraper.utils.menu as menu
import ofscraper.utils.settings as settings
from ofscraper.classes.of.media import Media
from ofscraper.classes.of.posts import Post
from ofscraper.classes.table.sections.table import DataTableExtended
from ofscraper.commands.scraper.scraper import scraperManager
from ofscraper.managers.sessionmanager.sessionmanager import sessionManager
from ofscraper.tui.monitor_state import (
    MAX_LOG_ENTRIES,
    FailedItem,
    RunControl,
    RunMonitorState,
    run_control_scope,
)
from ofscraper.tui.run_builder import RunBuilderResult
from ofscraper.tui.run_config import RunConfig
from ofscraper.tui.run_monitor import RunMonitorApp, RunMonitorScreen
from ofscraper.tui.state import AUTH_OK, StatusSnapshot
from ofscraper.tui.widgets.modals import ConfirmModal
from ofscraper.utils.args.main import AutoDotDict
from ofscraper.utils.args.parse.commands.main import program
from test_size_limit_skip import (  # noqa: F401  (env is a fixture)
    MODEL_ID,
    USERNAME,
    Server,
    env,
    run_async,
)


class _FakeMedia:
    """Minimal media stand-in matching attributes read by RunMonitorScreen."""

    def __init__(self, username: str, media_id: str, post_id: str, mediatype: str = "Videos") -> None:
        self.username = username
        self.id = media_id
        self.post_id = post_id
        self.mediatype = mediatype


class _FakeCreator:
    def __init__(self, name: str) -> None:
        self.name = name
        self.id = 1
        self.avatar = ""
        self.active = True


class _FakeAsyncSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


def _sample_snapshot() -> StatusSnapshot:
    return StatusSnapshot(
        site="OnlyFans",
        profile="main_profile",
        db_backend="SQLite",
        version="3.20.0",
        dist_name="ofscraper-community",
        auth_status="Configured",
        auth_level=AUTH_OK,
    )


# --- Runtime seam tests ---


def test_stop_interrupt_handler_is_safe_in_non_main_worker_thread():
    errors: list[BaseException] = []

    def _worker() -> None:
        try:
            with stop_mod.interrupt_handler():
                assert not stop_mod.requested.is_set()
        except BaseException as exc:  # pragma: no cover - test assertion
            errors.append(exc)

    thread = threading.Thread(target=_worker)
    thread.start()
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    assert errors == []


def test_command_manager_honors_run_control_pause_skip_and_emits_creator_events(monkeypatch):
    recorded_events: list[tuple[str, dict]] = []
    processed: list[str] = []

    def _on_started(**kw):
        recorded_events.append(("creator_started", kw))

    def _on_finished(**kw):
        recorded_events.append(("creator_finished", kw))

    events.subscribe("creator_started", _on_started)
    events.subscribe("creator_finished", _on_finished)

    monkeypatch.setattr(
        command_mod.progress_updater.activity,
        "update_user",
        lambda **_kw: None,
    )

    class _TestCommandManager(command_mod.CommandManager):
        async def _process_user(self, ele, c, action_func):
            processed.append(ele.name)

    ctrl = RunControl(wire_download_stop=False)
    ctrl.skip_creator("skip_me")
    ctrl.pause()

    async def _run():
        cm = _TestCommandManager()
        users = [_FakeCreator("a_creator"), _FakeCreator("skip_me"), _FakeCreator("b_creator")]

        async def _resume_soon():
            await asyncio.sleep(0)
            assert processed == []  # still paused before first creator
            ctrl.resume()

        with run_control_scope(ctrl):
            task = asyncio.create_task(_resume_soon())
            try:
                await cm._process_users_normal(users, _FakeAsyncSession(), lambda **_k: None)
            finally:
                await task

    try:
        asyncio.run(_run())
    finally:
        events.unsubscribe("creator_started", _on_started)
        events.unsubscribe("creator_finished", _on_finished)

    assert processed == ["a_creator", "b_creator"]
    assert ("creator_started", {"username": "a_creator", "total": 0}) in recorded_events
    assert ("creator_finished", {"username": "a_creator", "status": "done"}) in recorded_events
    assert ("creator_finished", {"username": "skip_me", "status": "skipped"}) in recorded_events
    assert ("creator_finished", {"username": "b_creator", "status": "done"}) in recorded_events


def test_a_creator_whose_posts_are_being_read_shows_scanning(monkeypatch):
    # reading a creator's posts can take minutes (Fansly), and the row said
    # Running or Queued with nothing to show for it
    reading = threading.Event()
    read_done = threading.Event()
    seen: dict[str, str] = {}

    async def _read_posts(ele, c=None):
        reading.set()
        await asyncio.to_thread(read_done.wait, 5.0)
        return None  # nothing found: the turn ends

    monkeypatch.setattr(command_mod, "post_media_process", _read_posts)
    monkeypatch.setattr(command_mod.progress_updater.activity, "update_user", lambda **_kw: None)

    class _Manager(command_mod.CommandManager):
        def _data_helper(self, user):
            pass

    def _worker(_control: RunControl) -> None:
        asyncio.run(
            _Manager()._process_users_normal(
                [_FakeCreator("a_creator")], _FakeAsyncSession(), lambda **_k: None
            )
        )

    async def _exercise():
        app = RunMonitorApp(
            creators=["a_creator", "b_creator"],
            snapshot=_sample_snapshot(),
            worker_fn=_worker,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            screen = app.screen
            assert await asyncio.to_thread(reading.wait, 5.0)
            screen.flush_now()
            await pilot.pause()
            seen["reading"] = screen.monitor_state.creators["a_creator"].status
            seen["waiting"] = screen.monitor_state.creators["b_creator"].status
            seen["header"] = str(screen.query_one("#rm_active_transfer").render())
            seen["cell"] = str(
                screen.query_one("#rm_creator_table", DataTableExtended).get_row("a_creator")
            )
            read_done.set()
            await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()
            seen["after"] = screen.monitor_state.creators["a_creator"].status

    asyncio.run(_exercise())
    assert seen["reading"] == "scanning"
    assert "Scanning" in seen["cell"]
    assert "Scanning a_creator" in seen["header"]
    assert seen["waiting"] == "queued"
    assert seen["after"] == "done"


def test_the_first_download_ends_scanning():
    # a Fansly page downloads as it is read: Running from the first item
    state = RunMonitorState(["a_creator"])
    state.set_creator_status("a_creator", "scanning")
    state.record_item_finished("a_creator", media_id="1", result="downloaded")
    assert state.creators["a_creator"].status == "running"


def test_the_header_names_each_step_before_the_creators_start(monkeypatch, patch_settings):
    # the login check, the purchases scan and getting the creator list took
    # minutes in all, and the monitor showed only "Starting run..."
    import contextlib

    import ofscraper.commands.scraper.scraper as scraper_mod

    patch_settings(scrape_paid=True, users_first=False, actions=["download"])
    steps = {name: threading.Event() for name in ("login", "purchases", "creators")}
    go_on = {name: threading.Event() for name in steps}

    def _step(name, result=None):
        def _held(*_a, **_k):
            steps[name].set()
            go_on[name].wait(5.0)
            return result

        return _held

    monkeypatch.setattr(scraper_mod, "check_auth", _step("login"))
    monkeypatch.setattr(scraper_mod.live, "once_enabled", lambda: False)
    monkeypatch.setattr(scraper_mod, "scrape_context_manager", contextlib.nullcontext)
    monkeypatch.setattr(scraper_mod.progress_utils, "stop_live_screen", lambda **_k: contextlib.nullcontext())
    monkeypatch.setattr(scraper_mod.progress_utils, "setup_live", lambda *_a, **_k: contextlib.nullcontext())
    monkeypatch.setattr(scraper_mod, "scrape_paid_all", _step("purchases"))
    monkeypatch.setattr(scraper_mod, "prepare", _step("creators", ([], None)))
    monkeypatch.setattr(scraper_mod, "final_action", lambda *_a, **_k: None)
    monkeypatch.setattr(
        scraper_mod.scraperManager, "_process_users_actions_normal", lambda self, *_a: None
    )

    def _worker(_control: RunControl) -> None:
        scraper_mod.scraperManager()._runner(menu=True, prebuilt=True)

    seen: dict[str, str] = {}

    async def _exercise():
        app = RunMonitorApp(creators=["a_creator"], snapshot=_sample_snapshot(), worker_fn=_worker)
        async with app.run_test(size=(120, 36)) as pilot:
            screen = app.screen
            for name in steps:
                assert await asyncio.to_thread(steps[name].wait, 5.0)
                screen.flush_now()
                await pilot.pause()
                seen[name] = str(screen.query_one("#rm_active_transfer").render())
                go_on[name].set()
            await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()
            seen["end"] = str(screen.query_one("#rm_active_transfer").render())

    try:
        asyncio.run(_exercise())
    finally:
        for event in go_on.values():
            event.set()
    assert seen == {
        "login": "Checking your login...",
        "purchases": "Scanning your purchases...",
        "creators": "Getting the creators to scrape...",
        "end": "Run complete.",
    }


# --- Pure-Python unit tests ---


def test_run_monitor_state_tracks_progress_empty_twins_and_bounded_logs():
    state = RunMonitorState(["a_creator"])
    state.set_creator_total("a_creator", 3)
    state.record_item_finished("a_creator", media_id="1", post_id="10", media_type="Images", result="downloaded")
    state.record_item_finished(
        "a_creator", media_id="2", post_id="10", media_type="Images", result="failed", reason="HTTP 500"
    )
    assert len(state.failed_items) == 1
    assert state.failed_usernames() == ["a_creator"]

    state.record_item_finished(
        "a_creator", media_id="2", post_id="10", media_type="Images", result="skipped", reason="empty twin"
    )
    assert state.failed_items == []

    for idx in range(MAX_LOG_ENTRIES + 50):
        state.add_log("DEBUG", f"entry {idx}")
    assert len(state.logs) == MAX_LOG_ENTRIES
    assert state.filtered_logs("WARNING") == []
    state.add_log("WARNING", "warn line")
    assert len(state.filtered_logs("WARNING")) == 1


def test_run_control_pause_resume_skip_and_cancel():
    ctrl = RunControl(wire_download_stop=False)
    assert ctrl.paused is False
    assert ctrl.toggle_pause() is True
    assert ctrl.paused is True
    assert ctrl.toggle_pause() is False
    assert ctrl.paused is False

    ctrl.skip_creator("a_creator")
    assert ctrl.is_skipped("a_creator") is True
    assert ctrl.is_skipped("other") is False

    ctrl.pause()
    ctrl.request_cancel()
    assert ctrl.cancelled is True
    assert ctrl.wait_if_paused(timeout=0.05) is False


# --- Textual Pilot tests ---


def test_the_logs_tab_shows_styled_lines_not_their_tags():
    shared_logger = logging.getLogger("shared")
    lines = {
        "styled": r"[bold]\[a_creator][Action Download][/bold] ([bold]4.91 GB[/bold])",
        "broken": "a stray [/bold] tag",
    }

    def _worker(_control: RunControl) -> None:
        for line in lines.values():
            shared_logger.warning(line)

    async def _exercise():
        app = RunMonitorApp(creators=["a_creator"], snapshot=_sample_snapshot(), worker_fn=_worker)
        async with app.run_test(size=(160, 36)) as pilot:
            screen = app.screen
            if screen._worker_thread is not None:
                await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            screen.query_one("#rm_tabs").active = "tab_logs"
            await pilot.pause()
            await pilot.pause()  # the log draws its lines once it has a size
            rich_log = screen.query_one("#rm_log_view", RichLog)
            shown = [line.text for line in rich_log.lines]
            styled = next(line for line in rich_log.lines if "4.91 GB" in line.text)
            assert styled.text == "[WARNING] [a_creator][Action Download] (4.91 GB)"
            assert any(seg.style and seg.style.bold for seg in styled if "4.91" in seg.text)
            # a line Rich can't read is still shown, as it was written
            assert "[WARNING] a stray [/bold] tag" in shown

    asyncio.run(_exercise())


def test_synthetic_log_lines_keep_rich_tag_names_and_color_usernames():
    shared_logger = logging.getLogger("shared")

    def _worker(_control: RunControl) -> None:
        media_ok = _FakeMedia("violet", "1", "10", "Videos")
        events.emit_sync(
            "item_downloaded",
            ele=media_ok,
            path="/downloads/violet/clip [b] [s] [c].mp4",
        )
        media_fail = _FakeMedia("violet", "2", "11", "Images")
        events.emit_sync(
            "item_finished",
            ele=media_fail,
            username="violet",
            result="failed",
            reason="error in [c]conceal and [b]bold[/b]",
        )
        shared_logger.warning("[bold]styled warning[/bold]")

    async def _exercise():
        app = RunMonitorApp(creators=["violet"], snapshot=_sample_snapshot(), worker_fn=_worker)
        async with app.run_test(size=(160, 36)) as pilot:
            screen = app.screen
            if screen._worker_thread is not None:
                await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            screen.query_one("#rm_tabs").active = "tab_logs"
            await pilot.pause()
            await pilot.pause()
            rich_log = screen.query_one("#rm_log_view", RichLog)
            shown = [line.text for line in rich_log.lines]
            assert (
                "[INFO] Downloaded [violet] /downloads/violet/clip [b] [s] [c].mp4"
                in shown
            )
            assert (
                "[WARNING] Failed [violet] 2: error in [c]conceal and [b]bold[/b]"
                in shown
            )
            styled = next(line for line in rich_log.lines if "styled warning" in line.text)
            assert styled.text == "[WARNING] styled warning"
            assert any(
                seg.style and seg.style.bold
                for seg in styled
                if "styled warning" in seg.text
            )

    asyncio.run(_exercise())


def test_run_monitor_500_events_preserves_cursor_and_streams_shared_logs():
    worker_done = threading.Event()
    retried: list[list[FailedItem]] = []
    shared_logger = logging.getLogger("shared")

    def _worker(_control: RunControl) -> None:
        events.emit_sync("creator_started", username="a_creator", total=500)
        shared_logger.warning("shared-logger-canary-warning")
        for idx in range(499):
            m = _FakeMedia("a_creator", str(idx), "5001", "Images")
            events.emit_sync("item_downloaded", ele=m, path=f"/data/a_creator/img_{idx}.jpg")
            events.emit_sync("item_finished", ele=m, username="a_creator", result="downloaded", reason=None)
        m_fail = _FakeMedia("a_creator", "999", "5002", "Videos")
        events.emit_sync("item_finished", ele=m_fail, username="a_creator", result="failed", reason="HTTP 403")
        events.emit_sync("creator_finished", username="a_creator", status="done")
        worker_done.set()

    async def _exercise():
        app = RunMonitorApp(
            creators=["a_creator", "b_creator"],
            snapshot=_sample_snapshot(),
            worker_fn=_worker,
            retry_callback=lambda items: retried.append(list(items)),
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, RunMonitorScreen)
            creator_table = screen.query_one("#rm_creator_table", DataTableExtended)
            # Move cursor to row 1 ("b_creator") and verify in-place updates preserve it
            creator_table.move_cursor(row=1)
            assert creator_table.cursor_row == 1

            assert await asyncio.to_thread(worker_done.wait, 5.0)
            if screen._worker_thread is not None:
                await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()

            assert creator_table.row_count == 2
            assert creator_table.cursor_row == 1  # cursor preserved by in-place update_cell_at_key
            assert screen.monitor_state.creators["a_creator"].downloaded == 499
            assert screen.monitor_state.creators["a_creator"].failed == 1

            failed_table = screen.query_one("#rm_failed_table", DataTableExtended)
            assert failed_table.row_count == 1
            assert screen.monitor_state.finished is True

            # Switch to Logs tab and verify shared logger record + WARNING filter
            screen.query_one("#rm_tabs").active = "tab_logs"
            await pilot.pause()
            screen.query_one("#rm_log_level", Select).value = "WARNING"
            await pilot.pause()
            rich_log = screen.query_one("#rm_log_view", RichLog)
            rendered_lines = "\n".join(line.text for line in rich_log.lines)
            assert "shared-logger-canary-warning" in rendered_lines
            assert "HTTP 403" in rendered_lines

            # Retry Failed is enabled, invokes the callback and closes the
            # monitor so the retry starts straight away
            retry_btn = screen.query_one("#rm_btn_retry", Button)
            assert retry_btn.disabled is False
            await pilot.click("#rm_btn_retry")
            await pilot.pause()
            assert len(retried) == 1
            assert retried[0][0].media_id == "999"
            assert not screen.is_attached

        assert len(app.return_value) == 1
        assert app.return_value[0].media_id == "999"

    handlers_before = len(shared_logger.handlers)
    asyncio.run(_exercise())

    # Subscribers and logging handler cleanly detached on unmount
    assert events._subscribers.get("item_downloaded", ()) == ()
    assert events._subscribers.get("item_finished", ()) == ()
    assert events._subscribers.get("creator_started", ()) == ()
    assert events._subscribers.get("creator_finished", ()) == ()
    assert len(shared_logger.handlers) == handlers_before


def test_run_monitor_pause_skip_and_cancel_controls():
    async def _exercise():
        ctrl = RunControl(wire_download_stop=False)
        app = RunMonitorApp(
            creators=["a_creator", "b_creator"],
            snapshot=_sample_snapshot(),
            control=ctrl,
            subscribe_events=False,
            attach_logger=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen

            await pilot.click("#rm_btn_pause")
            await pilot.pause()
            assert ctrl.paused is True
            assert str(screen.query_one("#rm_btn_pause", Button).label) == "Resume"

            await pilot.press("p")
            await pilot.pause()
            assert ctrl.paused is False

            await pilot.click("#rm_btn_skip")
            await pilot.pause()
            assert ctrl.is_skipped("a_creator") is True
            assert screen.monitor_state.creators["a_creator"].status == "skipped"

            await pilot.click("#rm_btn_cancel")
            await pilot.pause()
            assert ctrl.cancelled is True

            await pilot.click("#rm_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


@pytest.mark.parametrize("status", ["running", "done", "failed", "skipped", "cancelled"])
def test_the_status_column_fits_every_status(status):
    # the column took the width of "Queued", the first value, and a later
    # longer one ("Running") was cut off
    async def _exercise():
        app = RunMonitorApp(
            creators=["a_creator"],
            snapshot=_sample_snapshot(),
            control=RunControl(wire_download_stop=False),
            subscribe_events=False,
            attach_logger=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            screen._on_event_creator_started(username="a_creator", total=3)
            if status != "running":
                screen._on_event_creator_finished(username="a_creator", status=status)
            screen.flush_now()
            await pilot.pause()
            table = screen.query_one("#rm_creator_table", DataTableExtended)
            column = table.columns[ColumnKey("status")]
            room = column.get_render_width(table) - 2 * table.cell_padding
            assert room >= len(status.title())

            await pilot.click("#rm_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


def test_close_during_a_run_asks_first_then_cancels_and_waits_for_the_worker():
    started = threading.Event()
    release = threading.Event()
    ctrl = RunControl(wire_download_stop=False)

    def _worker(_control: RunControl) -> None:
        started.set()
        assert release.wait(5.0)

    async def _exercise():
        app = RunMonitorApp(
            creators=["a_creator"],
            snapshot=_sample_snapshot(),
            control=ctrl,
            worker_fn=_worker,
            subscribe_events=False,
            attach_logger=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, RunMonitorScreen)
            assert await asyncio.to_thread(started.wait, 5.0)

            # Esc mid-run asks first; keeping the run leaves everything as it was
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#modal_cancel")
            await pilot.pause()
            assert app.screen is screen
            assert ctrl.cancelled is False

            # Close mid-run, confirmed: the run is cancelled, but the monitor
            # stays until the worker has really finished
            await pilot.click("#rm_btn_close")
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#modal_confirm")
            await pilot.pause()
            assert ctrl.cancelled is True
            assert app.screen is screen
            assert screen._worker_thread is not None and screen._worker_thread.is_alive()

            release.set()
            await asyncio.to_thread(screen._worker_thread.join, 5.0)
            await pilot.pause()
            assert not screen.is_attached
        assert app.return_value == []

    asyncio.run(_exercise())


def test_app_closed_another_way_mid_run_cancels_and_joins_the_worker():
    started = threading.Event()
    ctrl = RunControl(wire_download_stop=False)
    ctrl.pause()
    outcome: list[bool] = []

    def _worker(control: RunControl) -> None:
        started.set()
        # a paused run waits here until it is resumed, skipped or cancelled
        outcome.append(control.wait_for_turn("a_creator"))

    async def _exercise():
        app = RunMonitorApp(
            creators=["a_creator"],
            snapshot=_sample_snapshot(),
            control=ctrl,
            worker_fn=_worker,
            subscribe_events=False,
            attach_logger=False,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            assert await asyncio.to_thread(started.wait, 5.0)
            app.exit()  # as Ctrl+Q does, without the Close confirmation
            await pilot.pause()
        return app

    app = asyncio.run(_exercise())
    app.stop_run()
    assert ctrl.cancelled is True
    assert outcome == [False]
    assert not app.worker_thread.is_alive()


def test_run_control_wait_for_turn_wakes_on_resume_skip_and_cancel():
    ctrl = RunControl(wire_download_stop=False)
    assert ctrl.wait_for_turn("a_creator", timeout=0) is True

    ctrl.pause()
    assert ctrl.wait_for_turn("a_creator", timeout=0) is False

    results: dict[str, bool] = {}

    def _wait(name: str) -> None:
        results[name] = ctrl.wait_for_turn(name)

    skipped = threading.Thread(target=_wait, args=("skip_me",))
    skipped.start()
    ctrl.skip_creator("skip_me")
    skipped.join(5.0)
    assert not skipped.is_alive()
    assert results["skip_me"] is False

    resumed = threading.Thread(target=_wait, args=("a_creator",))
    resumed.start()
    ctrl.resume()
    resumed.join(5.0)
    assert not resumed.is_alive()
    assert results["a_creator"] is True

    ctrl.pause()
    cancelled = threading.Thread(target=_wait, args=("b_creator",))
    cancelled.start()
    ctrl.request_cancel()
    cancelled.join(5.0)
    assert not cancelled.is_alive()
    assert results["b_creator"] is False


# --- Pause and Skip at the download dispatch point ---


def _photos(base: str, count: int) -> list[Media]:
    post = Post(
        {"id": 1, "postedAt": "2026-01-02T03:04:05+00:00", "text": ""},
        MODEL_ID, USERNAME, responsetype="timeline",
    )
    return [
        Media(
            {"id": 100 + idx, "type": "photo", "canView": True,
             "files": {"full": {"url": f"{base}/photo{idx}.jpg"}}},
            idx, post,
        )
        for idx in range(count)
    ]


def _download_with_control(env, ctrl: RunControl, count: int):
    async def go():
        async with Server() as srv:
            async with sessionManager(
                retries=1, wait_min=0, wait_max=0, log=logging.getLogger("test")
            ) as c:
                items = _photos(srv.base, count)
                for ele in items:
                    ele.download_unstarted = True  # as process_dicts marks them
                with run_control_scope(ctrl):
                    counted, _ = await run_async(env, items, c)
                return counted, items

    return asyncio.run(go())


def test_pause_holds_each_new_media_transfer_until_resumed(env, monkeypatch):
    ctrl = RunControl(wire_download_stop=False)
    ctrl.pause()
    real_wait = ctrl.wait_for_turn
    seen: list[tuple[str, bool, int]] = []

    def _spy(username: str, timeout: float | None = None) -> bool:
        # what had been saved when the paused transfer asked to start
        seen.append((username, ctrl.paused, len(list(env.out.iterdir()))))
        ctrl.resume()
        return real_wait(username, timeout)

    monkeypatch.setattr(ctrl, "wait_for_turn", _spy)
    counted, items = _download_with_control(env, ctrl, 1)

    assert seen == [(USERNAME, True, 0)]
    assert counted["photo_count"] == 1
    assert len(list(env.out.iterdir())) == 1
    assert not items[0].download_unstarted


def test_skip_creator_stops_its_remaining_media(env, monkeypatch):
    ctrl = RunControl(wire_download_stop=False)
    finished: list[tuple[object, str]] = []
    monkeypatch.setattr(events, "_subscribers", {})

    def _on_finished(ele, username, result, reason):
        finished.append((ele.id, result))
        # skipped from the monitor while its first file is being counted
        ctrl.skip_creator(username)

    events.subscribe("item_finished", _on_finished)
    counted, items = _download_with_control(env, ctrl, 3)

    assert len(finished) == 1 and finished[0][1] == "downloaded"
    assert counted["photo_count"] == 1
    assert len(list(env.out.iterdir())) == 1
    # the rest were never started, as with a stop before they began
    assert sum(1 for ele in items if ele.download_unstarted) == 2


def test_downloader_reports_the_creators_media_total(monkeypatch):
    got: list[dict] = []
    monkeypatch.setattr(events, "_subscribers", {})
    events.subscribe("creator_started", lambda **kw: got.append(kw))
    monkeypatch.setattr(download_mod, "save_path_str", lambda **_kw: "")
    process = AsyncMock(spec_set=download_mod.download_process, return_value=(0, 0, 0, 0, 0))
    monkeypatch.setattr(download_mod, "download_process", process)
    media = [object(), object(), object()]

    asyncio.run(download_mod.downloader(username="a_creator", model_id=1, posts=[], media=media))

    assert got == [{"username": "a_creator", "total": 3}]
    process.assert_awaited_once()


class _FakeResettableSession(_FakeAsyncSession):
    def reset_sleep(self) -> None:
        pass


def test_user_first_data_phase_honors_skip_pause_and_cancel(monkeypatch):
    recorded: list[tuple[str, dict]] = []
    fetched: list[str] = []
    monkeypatch.setattr(events, "_subscribers", {})
    events.subscribe("creator_started", lambda **kw: recorded.append(("creator_started", kw)))
    events.subscribe("creator_finished", lambda **kw: recorded.append(("creator_finished", kw)))
    monkeypatch.setattr(command_mod.progress_updater.activity, "update_user", lambda **_kw: None)
    monkeypatch.setattr(command_mod.progress_updater.activity, "update_overall", lambda **_kw: None)

    class _TestCommandManager(command_mod.CommandManager):
        def _data_helper(self, user):
            pass

    ctrl = RunControl(wire_download_stop=False)
    ctrl.skip_creator("skip_me")

    async def _data_func(_c, ele):
        fetched.append(ele.name)
        if ele.name == "a_creator":
            ctrl.request_cancel()  # cancelled while the first creator is fetched
        return {ele.name: {"ele": ele}}

    async def _run():
        users = [_FakeCreator("skip_me"), _FakeCreator("a_creator"), _FakeCreator("b_creator")]
        with run_control_scope(ctrl):
            return await _TestCommandManager()._gather_user_first_data(
                users, _FakeResettableSession(), _data_func
            )

    data = asyncio.run(_run())

    assert fetched == ["a_creator"]
    assert list(data) == ["a_creator"]
    assert ("creator_finished", {"username": "skip_me", "status": "skipped"}) in recorded
    assert ("creator_started", {"username": "a_creator", "total": 0}) in recorded
    assert ("creator_finished", {"username": "b_creator", "status": "cancelled"}) in recorded
    assert all(kw["username"] != "b_creator" for name, kw in recorded if name == "creator_started")


def test_user_first_phase1_failure_stays_failed_after_mark_finished(monkeypatch):
    # a creator that raises during --users-first Phase-1 gathering never enters
    # Phase 2; it must be marked "failed" so mark_finished() does not turn it
    # into green "Done"
    monkeypatch.setattr(command_mod.progress_updater.activity, "update_user", lambda **_kw: None)
    monkeypatch.setattr(command_mod.progress_updater.activity, "update_overall", lambda **_kw: None)
    monkeypatch.setattr(command_mod, "log_user_failure", lambda *_a, **_k: None)

    class _TestCommandManager(command_mod.CommandManager):
        def _data_helper(self, user):
            pass

        def _avatar_helper(self, ele):
            pass

    async def _data_func(_c, ele):
        if ele.name == "a_creator":
            raise RuntimeError("boom during scan")
        return {ele.name: {"ele": ele, "postcollection": object()}}

    async def _action_func(**_kw):
        pass

    def _worker(_control: RunControl) -> None:
        async def _run():
            cm = _TestCommandManager()
            users = [_FakeCreator("a_creator"), _FakeCreator("b_creator")]
            data = await cm._gather_user_first_data(
                users, _FakeResettableSession(), _data_func
            )
            await cm._execute_user_first_actions(data, _action_func)

        asyncio.run(_run())

    async def _exercise():
        app = RunMonitorApp(
            creators=["a_creator", "b_creator"],
            snapshot=_sample_snapshot(),
            worker_fn=_worker,
        )
        async with app.run_test(size=(120, 36)) as pilot:
            screen = app.screen
            assert screen._worker_thread is not None
            await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()

            assert screen.monitor_state.finished is True
            assert screen.monitor_state.creators["a_creator"].status == "failed"
            assert screen.monitor_state.creators["b_creator"].status == "done"

            table = screen.query_one("#rm_creator_table", DataTableExtended)
            failed_cell = table.get_cell("a_creator", "status")
            done_cell = table.get_cell("b_creator", "status")
            assert failed_cell.plain == "Failed"
            assert "red" in str(failed_cell.style)
            assert done_cell.plain == "Done"

            await pilot.click("#rm_btn_close")
            await pilot.pause()

    asyncio.run(_exercise())


# --- Menu wiring: the monitor really opens for a monitored scrape ---


def _use_real_args(monkeypatch) -> None:
    parsed, command = program.main([], standalone_mode=False, prog_name="OF-Scraper")
    monkeypatch.setattr(global_args, "args", AutoDotDict(parsed, command=command))
    monkeypatch.setattr(settings, "settings", {})


def _scrape_result() -> RunBuilderResult:
    return RunBuilderResult(
        config=RunConfig(
            mode="scrape",
            actions=("download",),
            areas=("Timeline",),
            usernames=("a_creator",),
        ),
        dry_run=False,
    )


def _terminal(monkeypatch, *, tty: bool) -> None:
    monkeypatch.delenv("OFSC_CLASSIC_MENU", raising=False)
    monkeypatch.setattr(guard, "classic_menu_requested", lambda env=None: False)
    monkeypatch.setattr(guard.interactive, "is_interactive", lambda: tty)
    monkeypatch.setattr(guard, "_stream_is_tty", lambda _stream: tty)


def test_monitored_scrape_opens_the_run_monitor_in_a_tui_terminal(monkeypatch):
    _use_real_args(monkeypatch)
    _terminal(monkeypatch, tty=True)
    scraper = create_autospec(scraperManager, instance=True, spec_set=True)
    opened: list[list[str]] = []

    def _fake_run(self):
        # the app would take over the terminal here; run its worker in place
        kwargs = self._screen_kwargs
        opened.append(list(kwargs["creators"]))
        kwargs["worker_fn"](RunControl(wire_download_stop=False))
        return []

    monkeypatch.setattr(RunMonitorApp, "run", _fake_run)
    menu._execute_run_builder_result(scraper, _scrape_result(), monitored=True)

    assert opened == [["a_creator"]]
    scraper.runner.assert_called_once_with(menu=True, prebuilt=True)
    assert settings.get_args().usernames == []


def test_monitored_scrape_without_a_tui_keeps_the_rich_live_display(monkeypatch):
    _use_real_args(monkeypatch)
    _terminal(monkeypatch, tty=False)
    scraper = create_autospec(scraperManager, instance=True, spec_set=True)
    during: list[tuple[object, object]] = []

    def _runner(menu=False, prebuilt=False):
        current = settings.get_settings()
        during.append((current.no_live_screen, current.no_rich))

    scraper.runner.side_effect = _runner
    monkeypatch.setattr(
        RunMonitorApp, "run", lambda self: (_ for _ in ()).throw(AssertionError("no TUI here"))
    )
    menu._execute_run_builder_result(scraper, _scrape_result(), monitored=True)

    assert len(during) == 1
    no_live_screen, no_rich = during[0]
    assert not no_live_screen
    assert not no_rich


def test_a_rejected_login_in_the_worker_shows_as_an_error_not_a_finished_run():
    import ofscraper.main.close.exit_status as exit_status

    def _worker(_control):
        # what check_auth does when the site rejects the login and no one can
        # be asked for a new one
        raise SystemExit(exit_status.AUTH)

    async def _exercise():
        app = RunMonitorApp(creators=["a_creator"], snapshot=_sample_snapshot(), worker_fn=_worker)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            if screen._worker_thread is not None:
                await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()
            state = screen.monitor_state
            assert state.finished
            assert "Settings & Auth" in state.active_transfer
            assert state.active_transfer != "Run complete."
            assert any(entry.level == "ERROR" for entry in state.logs)

    asyncio.run(_exercise())


def test_a_prompt_the_worker_cannot_ask_shows_as_an_error():
    import ofscraper.utils.interactive as interactive

    def _worker(_control):
        raise interactive.NoConsoleError("The run needs an answer to 'x'")

    async def _exercise():
        app = RunMonitorApp(creators=["a_creator"], snapshot=_sample_snapshot(), worker_fn=_worker)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            if screen._worker_thread is not None:
                await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()
            assert "needs an answer" in screen.monitor_state.active_transfer

    asyncio.run(_exercise())


def test_an_auth_check_that_could_not_run_shows_as_an_error_not_a_finished_run():
    import ofscraper.utils.checkers as checkers

    def _worker(_control):
        # check_auth when the network or the site is down
        raise checkers.AuthCheckUnavailable("Couldn't check the auth: 503")

    async def _exercise():
        app = RunMonitorApp(creators=["a_creator"], snapshot=_sample_snapshot(), worker_fn=_worker)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            if screen._worker_thread is not None:
                await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()
            assert "Couldn't check the auth" in screen.monitor_state.active_transfer

    asyncio.run(_exercise())


def test_finished_run_ignores_pause_skip_cancel_hotkeys():
    def _worker(_control):
        events.emit_sync("creator_started", username="a_creator", total=1)
        events.emit_sync("creator_finished", username="a_creator", status="done")

    async def _exercise():
        app = RunMonitorApp(creators=["a_creator"], snapshot=_sample_snapshot(), worker_fn=_worker)
        async with app.run_test(size=(120, 36)) as pilot:
            await pilot.pause()
            screen = app.screen
            if screen._worker_thread is not None:
                await asyncio.to_thread(screen._worker_thread.join, 5.0)
            screen.flush_now()
            await pilot.pause()
            assert screen.monitor_state.finished is True

            screen.action_toggle_pause()
            screen.action_skip_creator()
            screen.action_cancel_run()
            await pilot.pause()
            assert screen._control.paused is False
            assert screen._control.cancelled is False
            assert screen.monitor_state.creators["a_creator"].status == "done"

    asyncio.run(_exercise())
