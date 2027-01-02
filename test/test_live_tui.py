"""Unit tests for the interactive Live TUI, LiveWatcher controls, OnlyFans
extra-target polling, synchronous event dispatch, and the ``live_tui`` CLI.
"""

import asyncio
import functools
import logging
import queue
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import click
import pytest
from textual.dom import NoActiveAppError
from textual.widgets import Button, Input, RichLog, SelectionList, Static

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.classes.placeholder as placeholder
import ofscraper.classes.table.utils.open_folder as open_folder
import ofscraper.data.api.init as init
import ofscraper.data.api.subscriptions.individual as individual
import ofscraper.data.api.subscriptions.subscriptions as subscriptions
import ofscraper.data.models.utils.retriver as retriver
import ofscraper.managers.manager as manager
import ofscraper.sites as sites
import ofscraper.utils.args.parse.commands.live_tui as live_tui_cmd
import ofscraper.utils.args.parse.commands.main as main_cmd
import ofscraper.utils.auth.recent as recent
import ofscraper.utils.checkers as checkers
import ofscraper.utils.console as console_mod
import ofscraper.utils.events as events
import ofscraper.utils.logs.logger as logger_mod
import ofscraper.utils.menu as menu
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.settings as settings
from ofscraper.classes.live_tui.app import LiveStreamApp, StreamRowState
from ofscraper.classes.live_tui.compose import LiveConsole
from ofscraper.sites.fansly import live as fansly_live
from ofscraper.sites.onlyfans import live as onlyfans_live
from ofscraper.tui.run_config import CreatorRow


_worked_recently = recent.worked_recently  # tui_env replaces it


async def _idle_runner(watch, stop):
    await stop.wait()


@pytest.fixture
def tui_env(monkeypatch):
    """Isolate global events, console, logger widgets, and options for TUI tests."""
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(recent, "worked_recently", lambda *_: False)
    monkeypatch.setattr(logger_mod, "add_widget", lambda *a, **k: None)
    monkeypatch.setattr(logger_mod, "remove_widget", lambda *a, **k: None)
    shared_console = console_mod.get_shared_console()
    was_quiet = shared_console.quiet
    monkeypatch.setattr(
        fansly_live,
        "options",
        lambda s=None: {
            "once": False,
            "watch": True,
            "tui": True,
            "interval": 60,
            "max_concurrent": 2,
            "jitter": 0,
            "max_failures": 3,
            "check_concurrency": 5,
            "chat": False,
            "usernames": None,
            "excluded": None,
            "username_search": None,
            "has_filters": False,
        },
    )
    monkeypatch.setattr(sites, "is_fansly", lambda: True)
    yield
    shared_console.quiet = was_quiet


# ------------------------------------------------------------------ the login check inside the screen


def test_the_screen_is_up_while_the_login_is_checked(tui_env):
    checking, answer = threading.Event(), threading.Event()

    def login_check():
        checking.set()
        assert answer.wait(10)

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner, login_check=login_check)
        async with app.run_test() as pilot:
            assert await asyncio.to_thread(checking.wait, 10)
            assert "Checking your login" in str(app.query_one("#telemetry_mid", Static).render()) + str(
                app.query_one("#telemetry_left", Static).render()
            ) + str(app.query_one("#telemetry_right", Static).render())
            assert app._live_thread is None
            answer.set()
            while app._live_thread is None:
                await pilot.pause()
            app._live_thread.stop(timeout=5)

    asyncio.run(asyncio.wait_for(run(), 20))


def test_leaving_during_the_login_check_never_starts_watching(tui_env):
    checking, answer = threading.Event(), threading.Event()

    def login_check():
        checking.set()
        assert answer.wait(10)

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner, login_check=login_check)
        async with app.run_test() as pilot:
            assert await asyncio.to_thread(checking.wait, 10)
            await pilot.press("q")
            app._start_watching()  # the check's answer, already on its way
            assert app._live_thread is None
        answer.set()
        assert app.login_error is None

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.fixture
def headless(tui_env, monkeypatch):
    monkeypatch.setattr(LiveStreamApp, "run", functools.partialmethod(LiveStreamApp.run, headless=True))


def test_a_rejected_login_closes_the_screen_without_a_prompt(headless, monkeypatch, caplog):
    from ofscraper.classes.live_tui import run_live_tui
    import ofscraper.utils.console as console_mod

    printed = []
    other = SimpleNamespace(print=lambda *a, **k: printed.append(a))
    # OnlyFans, with a saved login the site refuses; everything after that is real
    monkeypatch.setattr(sites, "is_fansly", lambda: False)
    monkeypatch.setattr(checkers, "_need_login", lambda: None)
    monkeypatch.setattr(init, "auth_status", lambda: ("DOWN", None))
    monkeypatch.setattr(checkers.auth_file, "read_auth", lambda: {})
    monkeypatch.setattr(console_mod, "get_other_console", lambda: other)
    with caplog.at_level("ERROR", logger="shared"):
        with pytest.raises(checkers.LoginNeeded, match="OnlyFans didn't accept the saved login"):
            run_live_tui(watch=True, runner=_idle_runner, menu=True, login_check=checkers.check_auth)
    assert printed == []
    assert "no interactive console" not in caplog.text


def test_fansly_manual_auth_refuses_to_print_when_tui_owns_terminal(monkeypatch):
    import ofscraper.sites.fansly.auth as fansly_auth
    import ofscraper.utils.interactive as interactive

    printed = []
    con = SimpleNamespace(print=lambda *a, **k: printed.append(a))
    with interactive.tui_owns_terminal(), pytest.raises(interactive.NoConsoleError):
        fansly_auth._manual_auth({}, con)
    assert printed == []


@pytest.mark.parametrize(
    "bad_auth",
    [None, "{not json", "{}", "blank"],
    ids=["missing", "corrupt", "empty-dict", "blank-fields"],
)
def test_missing_or_corrupt_onlyfans_auth_never_prints_under_tui(
    headless, monkeypatch, tmp_path, caplog, bad_auth
):
    import json

    from ofscraper.classes.live_tui import run_live_tui
    import ofscraper.utils.auth.utils.dict as auth_dict
    import ofscraper.utils.console as console_mod
    import ofscraper.utils.paths.common as common_paths

    auth_file = tmp_path / "auth.json"
    if bad_auth == "blank":
        auth_file.write_text(json.dumps(auth_dict.get_empty()), encoding="utf-8")
    elif bad_auth is not None:
        auth_file.write_text(bad_auth, encoding="utf-8")
    printed = []
    other = SimpleNamespace(print=lambda *a, **k: printed.append(a))
    monkeypatch.setattr(sites, "is_fansly", lambda: False)
    monkeypatch.setattr(common_paths, "get_auth_file", lambda *a, **k: auth_file)
    monkeypatch.setattr(console_mod, "get_other_console", lambda: other)
    with caplog.at_level("ERROR", logger="shared"):
        with pytest.raises(checkers.LoginNeeded, match="OnlyFans didn't accept the saved login"):
            run_live_tui(watch=True, runner=_idle_runner, menu=True, login_check=checkers.check_auth)
    assert printed == []
    assert "no interactive console" not in caplog.text


def test_a_login_that_cant_be_checked_says_why(headless, monkeypatch):
    from ofscraper.classes.live_tui import run_live_tui

    monkeypatch.setattr(sites, "is_fansly", lambda: False)
    monkeypatch.setattr(checkers, "_need_login", lambda: None)
    monkeypatch.setattr(init, "auth_status", lambda: ("UNAVAILABLE", "timed out"))
    with pytest.raises(checkers.AuthCheckUnavailable, match="timed out"):
        run_live_tui(watch=True, runner=_idle_runner, menu=True, login_check=checkers.check_auth)


def _login_refused(url):
    """One API request, answered by url, through the real session and its error handling."""
    from ofscraper.managers.sessionmanager.ofsession import OFSessionManager

    with OFSessionManager(retries=1) as c, c.requests(url, actions=[]):
        pass


@pytest.fixture
def refusing_site(monkeypatch):
    import http.server

    import ofscraper.managers.sessionmanager.sessionmanager as sm

    class Refuses(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    monkeypatch.setattr(sm, "_sleep", lambda _s: None)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Refuses) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}/"
        server.shutdown()


def test_a_login_that_just_worked_isnt_checked_again(tui_env, monkeypatch):
    monkeypatch.setattr(recent, "worked_recently", lambda *_: True)
    checks = []

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner, login_check=lambda: checks.append(1))
        async with app.run_test():
            assert app._live_thread is not None
            app._live_thread.stop(timeout=5)

    asyncio.run(run())
    assert checks == []


def test_a_refused_request_checks_a_login_that_wasnt(headless, refusing_site, monkeypatch):
    from ofscraper.classes.live_tui import run_live_tui

    monkeypatch.setattr(sites, "is_fansly", lambda: False)
    monkeypatch.setattr(recent, "worked_recently", lambda *_: True)
    monkeypatch.setattr(checkers, "_need_login", lambda: None)
    monkeypatch.setattr(init, "auth_status", lambda: ("DOWN", None))
    monkeypatch.setattr(checkers.auth_file, "read_auth", lambda: {})
    stopped = []

    async def runner(watch, stop):
        # the per-creator lookups count a refused request as offline, and go on
        with pytest.raises(Exception, match="401"):
            await asyncio.to_thread(_login_refused, refusing_site)
        await stop.wait()
        stopped.append(True)

    with pytest.raises(checkers.LoginNeeded):
        run_live_tui(watch=True, runner=runner, menu=True, login_check=checkers.check_auth)
    assert stopped == [True]


def test_watching_goes_on_when_the_login_still_works_or_cant_be_checked(tui_env, monkeypatch):
    worked = [True]
    monkeypatch.setattr(recent, "worked_recently", lambda *_: worked[0])
    asked = threading.Semaphore(0)
    answers = queue.Queue()

    def login_check():
        asked.release()
        answer = answers.get(timeout=5)
        if answer:
            raise answer

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner, login_check=login_check)
        async with app.run_test() as pilot:
            watching = app._live_thread

            async def refused(times=1):
                await asyncio.gather(*(asyncio.to_thread(events.emit_sync, "login_refused") for _ in range(times)))

            async def answered(answer):
                answers.put(answer)
                while app._checking_login:
                    await pilot.pause()

            # several requests refused at once: one check
            await refused(times=4)
            assert asked.acquire(timeout=5)
            await refused()
            assert not asked.acquire(blocking=False)
            await answered(checkers.AuthCheckUnavailable("timed out"))

            # it couldn't be checked, so the next one asks again
            await refused()
            assert asked.acquire(timeout=5)
            await answered(None)

            # the login works: not again while that is recent
            await refused()
            assert not app._checking_login
            assert not asked.acquire(blocking=False)

            # hours later it may have ended
            worked[0] = False
            await refused()
            assert asked.acquire(timeout=5)
            assert app.login_error is None
            assert app._live_thread is watching
            assert not watching.finished.is_set()
            await answered(SystemExit(4))
            assert isinstance(app.login_error, SystemExit)
            watching.stop(timeout=5)

    asyncio.run(asyncio.wait_for(run(), 20))


def test_a_login_checked_at_the_start_is_checked_again_when_refused_later(tui_env, monkeypatch):
    monkeypatch.setattr(recent, "worked_recently", lambda *_: False)
    asked = threading.Semaphore(0)

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner, login_check=asked.release)
        async with app.run_test() as pilot:
            while app._live_thread is None:
                await pilot.pause()
            assert asked.acquire(timeout=5)
            await asyncio.to_thread(events.emit_sync, "login_refused")
            assert await asyncio.to_thread(asked.acquire, timeout=5)
            app._live_thread.stop(timeout=5)

    asyncio.run(asyncio.wait_for(run(), 20))


def test_a_login_revoked_after_a_passed_check_is_noticed_within_minutes(tui_env, monkeypatch):
    """Requests refused right after a check don't ask again each time, but ones a little later do."""
    now = [1000.0]
    monkeypatch.setattr(recent, "worked_recently", _worked_recently)
    monkeypatch.setattr(recent, "_now", lambda: now[0])
    monkeypatch.setattr(recent, "_current", lambda: "a login")
    monkeypatch.setattr(recent, "_worked", None)
    checks = []

    def login_check():
        checks.append(now[0])
        if len(checks) == 3:
            recent.rejected()
            raise SystemExit(4)
        recent.worked()

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner, login_check=login_check)
        async with app.run_test() as pilot:
            while app._live_thread is None:
                await pilot.pause()

            async def refused_at(when):
                now[0] = when
                await asyncio.to_thread(events.emit_sync, "login_refused")
                while app._checking_login:
                    await pilot.pause()

            await refused_at(1119.0)
            assert checks == [1000.0]
            await refused_at(1120.0)  # still works, so the two minutes start again
            await refused_at(1239.0)
            assert checks == [1000.0, 1120.0]
            await refused_at(1240.0)
            assert checks == [1000.0, 1120.0, 1240.0]
            assert isinstance(app.login_error, SystemExit)
            app._live_thread.stop(timeout=5)

    asyncio.run(asyncio.wait_for(run(), 20))


# ------------------------------------------------------------------ LiveStreamApp UI & telemetry


def test_refresh_telemetry_escapes_last_error_markup(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            # Bracketed errno + closing tag would raise rich.errors.MarkupError if unescaped
            app._last_error = "[Errno 104] Connection reset [/bad]"
            app._refresh_telemetry()
            mid = app.query_one("#telemetry_mid", Static)
            rendered = str(mid.render())
            assert "[Errno 104] Connection reset [/bad]" in rendered
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_tick_updates_live_app_and_ignores_shutdown(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            app._live_thread.stop(timeout=5)
            app._on_tick()
            assert app._poll_state == "finished"
            timer = app._tick_timer
            stop = MagicMock(wraps=timer.stop)
            timer.stop = stop

        # Deliver a late tick deterministically, after Textual removes the table.
        app._on_tick()
        # and the app stopped its own interval when it unmounted
        stop.assert_called()

    asyncio.run(run())


def test_watching_only_posts_turns_off_the_livestream_controls(tui_env, monkeypatch):
    from ofscraper.sites.fansly import live as shared_live

    opts = {**shared_live.options(), "watch_areas": ("posts", "messages")}
    monkeypatch.setattr(shared_live, "options", lambda: opts)

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test(size=(160, 40)) as pilot:
            await pilot.pause()
            events.emit_sync("live_poll", site="onlyfans", state="idle", count=0)
            await pilot.pause()
            telemetry = str(app.query_one("#telemetry_mid", Static).render())
            assert "Watching for new posts and messages" in telemetry
            for button in ("btn_poll", "btn_pause", "btn_show_add_user", "btn_toggle_following", "btn_toggle_chat"):
                assert app.query_one(f"#{button}", Button).disabled
            assert not app.query_one("#btn_quit", Button).disabled
            offered = {binding.action for _, binding, _, _ in app.screen.active_bindings.values()}
            assert "quit_tui" in offered
            assert not offered & {"poll_now", "toggle_pause", "toggle_chat"}
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_compose_sets_max_lines_on_log_widgets(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            console_widget = app.query_one("#live_console", LiveConsole)
            chat_widget = app.query_one("#live_chat_log", RichLog)
            assert console_widget.max_lines == 1000
            assert chat_widget.max_lines == 1000
            # it gets plain text: a "[creator]" isn't formatting, and ReprHighlighter stays off
            assert not console_widget.markup
            assert not console_widget.highlight
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_live_console_formats_and_separates_records(tui_env):
    from ofscraper.utils.logs.classes.handlers.text import TextHandler

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test(size=(120, 40)) as pilot:
            console_widget = app.query_one("#live_console", LiveConsole)
            handler = TextHandler()
            handler.widget = console_widget

            handler.emit(
                logging.LogRecord("shared", logging.INFO, __file__, 1, "Watching [a_creator]", None, None)
            )
            handler.emit(
                logging.LogRecord("shared", logging.WARNING, __file__, 1, "Live alerts muted for a_creator", None, None)
            )
            handler.emit(
                logging.LogRecord("shared", logging.ERROR, __file__, 1, "Stream failed", None, None)
            )
            await pilot.pause()

            rendered = [line.text for line in console_widget.lines]
            assert len(rendered) == 5
            assert rendered[0].endswith("Watching [a_creator]")
            assert rendered[1] == ""
            assert "WARN Live alerts muted for a_creator" in rendered[2]
            assert rendered[3] == ""
            assert "ERR Stream failed" in rendered[4]
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_long_log_and_chat_lines_wrap_inside_their_panes(tui_env):
    # RichLog lays a line out at least min_width (78) wide, so in a narrower
    # pane the right of every long line was cut off
    message = " ".join(f"word{i}" for i in range(60))

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test(size=(100, 40)) as pilot:
            for widget in (app.query_one("#live_console", LiveConsole), app.query_one("#live_chat_log", RichLog)):
                widget.write(message)
                await pilot.pause()
                width = widget.scrollable_content_region.width
                assert 0 < width < 78
                assert all(line.cell_length <= width for line in widget.lines), widget.id
                assert " ".join(line.text.strip() for line in widget.lines).endswith("word59")
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_live_console_write_suppresses_no_active_app_error(monkeypatch):
    widget = LiveConsole()
    monkeypatch.setattr(LiveConsole, "is_mounted", property(lambda self: True))
    monkeypatch.setattr(
        LiveConsole,
        "app",
        property(lambda self: (_ for _ in ()).throw(NoActiveAppError("no active app"))),
    )
    assert widget.write("background log during teardown") is widget


def test_action_stop_all_marks_recording_rows_stopping_and_preserves_slot_floor(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            watcher = MagicMock()
            app._watcher = watcher
            app._watcher_loop = asyncio.get_running_loop()
            app._max_concurrent = 2

            rec_a = StreamRowState(
                key="fansly:1", site="Fansly", account_id="1", username="creator_a",
                status="recording", is_online=True,
            )
            rec_b = StreamRowState(
                key="fansly:2", site="Fansly", account_id="2", username="creator_b",
                status="recording", is_online=True,
            )
            queued_c = StreamRowState(
                key="fansly:3", site="Fansly", account_id="3", username="creator_c",
                status="queued", is_online=True,
            )
            app._streams = {"fansly:1": rec_a, "fansly:2": rec_b, "fansly:3": queued_c}

            app.action_stop_all()

            assert rec_a.status == "stopping"
            assert rec_b.status == "stopping"
            assert queued_c.status == "stopped"

            # Both actively recording rows are still flushing ("stopping"), so
            # Slots - must not drop below 2.
            app.action_slots_down()
            assert app._max_concurrent == 2

            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_action_toggle_following_handles_none_extra_and_prunes_index(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            watcher = SimpleNamespace(
                include_following=True,
                extra_usernames=None,
                set_include_following=MagicMock(),
            )
            app._watcher = watcher
            app._watcher_loop = asyncio.get_running_loop()
            app._include_following = True

            offline = StreamRowState(
                key="fansly:10", site="Fansly", account_id="10", username="creator_off",
                status="offline", is_online=False,
            )
            app._streams = {"fansly:10": offline}
            app._username_index = {("fansly", "creator_off"): "fansly:10"}

            app.action_toggle_following()

            assert "fansly:10" not in app._streams
            assert ("fansly", "creator_off") not in app._username_index
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_open_entry_folder_uses_live_recording_path(tui_env, tmp_path, monkeypatch):
    custom_dir = tmp_path / "custom_live" / "creator_a"
    custom_dir.mkdir(parents=True)
    expected_file = custom_dir / "creator_a_20260101_000000_live.mp4"

    monkeypatch.setattr(common_paths, "get_save_location", lambda *a, **k: str(tmp_path))
    monkeypatch.setattr(
        placeholder,
        "live_recording_path",
        lambda save_loc, username, started_at, **kw: expected_file,
    )
    opened = []
    monkeypatch.setattr(open_folder, "open_target", lambda target: opened.append(target))

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            entry = StreamRowState(
                key="fansly:10", site="Fansly", account_id="10", username="creator_a",
                status="online", is_online=True,
            )
            app._open_entry_folder(entry)
            assert len(opened) == 1
            assert opened[0].folder == custom_dir.resolve()
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


# ------------------------------------------------------------------ Remove & re-add creator


def test_remove_and_readd_creator_in_watcher_and_app(tui_env):
    async def run():
        async def fetch_online():
            return []

        async def record(stream, stop_event):
            pass

        watcher = fansly_live.LiveWatcher(fetch_online, record, site="fansly")

        # Direct LiveWatcher remove -> add cycle
        watcher.remove_username("Creator_A", account_id="12345")
        assert "creator_a" in watcher.excluded_usernames
        assert "12345" in watcher.excluded_usernames
        assert "12345" in watcher.suppressed

        watcher.add_usernames(["creator_a"])
        assert "creator_a" in watcher.extra_usernames
        assert "creator_a" not in watcher.excluded_usernames
        assert "12345" not in watcher.excluded_usernames
        assert "12345" not in watcher.suppressed

        # Full LiveStreamApp remove -> re-add cycle
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            app._watcher = watcher
            app._watcher_loop = asyncio.get_running_loop()

            app._handle_poll({
                "state": "ok",
                "site": "fansly",
                "online": [{"accountId": "12345", "username": "Creator_A"}],
            })
            assert "fansly:12345" in app._streams

            app._remove_entry(app._streams["fansly:12345"])
            await asyncio.sleep(0)
            assert "fansly:12345" in app._removed_keys
            assert "fansly:12345" not in app._streams
            assert "12345" in watcher.excluded_usernames
            assert "12345" in watcher.suppressed

            app._add_creators(["Creator_A"])
            await asyncio.sleep(0)

            assert "fansly:12345" not in app._removed_keys
            assert "12345" not in watcher.excluded_usernames
            assert "12345" not in watcher.suppressed

            # Subsequent poll event for the same accountId must re-populate the row
            app._handle_poll({
                "state": "ok",
                "site": "fansly",
                "online": [{"accountId": "12345", "username": "Creator_A"}],
            })
            assert "fansly:12345" in app._streams

            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


# ------------------------------------------------------------------ LiveWatcher pause & resume_all


def test_live_watcher_paused_does_not_start_queued_recordings(monkeypatch):
    monkeypatch.setattr(events, "_subscribers", {})

    async def run():
        started = []
        first_started = asyncio.Event()
        finish_first = asyncio.Event()
        streams = [
            {"accountId": "p1", "username": "creator_1"},
            {"accountId": "p2", "username": "creator_2"},
        ]

        async def fetch_online():
            return list(streams)

        async def record(stream, stop_event):
            started.append(stream["accountId"])
            if stream["accountId"] == "p1":
                first_started.set()
                await finish_first.wait()
            else:
                await stop_event.wait()

        stop = asyncio.Event()
        watcher = fansly_live.LiveWatcher(
            fetch_online, record, max_concurrent=1, interval=60, jitter=0, site="fansly"
        )
        task = asyncio.create_task(watcher.run(stop))
        try:
            await asyncio.wait_for(first_started.wait(), timeout=2.0)
            assert started == ["p1"]

            # Pause polls, then let p1 finish so a slot frees up
            watcher.set_paused(True)
            finish_first.set()
            await asyncio.sleep(0.1)

            # Queued stream p2 must NOT start while paused
            assert started == ["p1"]
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(run())


def test_live_watcher_resume_all_does_not_unsuppress_removed_creators(monkeypatch):
    monkeypatch.setattr(events, "_subscribers", {})
    emitted = []
    events.subscribe("live_stream", lambda **kw: emitted.append(kw))

    async def fetch_online():
        return []

    async def record(stream, stop_event):
        pass

    watcher = fansly_live.LiveWatcher(fetch_online, record, site="fansly")
    watcher._last_online["111"] = {"accountId": "111", "username": "stopped_user"}
    watcher._last_online["222"] = {"accountId": "222", "username": "removed_user"}

    watcher.stop_creator("111")
    watcher.remove_username("removed_user", account_id="222")
    emitted.clear()

    watcher.resume_all()

    assert "111" not in watcher.suppressed
    assert "222" in watcher.suppressed
    assert "222" in watcher.excluded_usernames
    assert "removed_user" in watcher.excluded_usernames
    resumed_ids = [e["account_id"] for e in emitted if e.get("status") == "queued"]
    assert resumed_ids == ["111"]


@pytest.mark.parametrize("still_live", [True, False])
def test_live_watcher_readd_by_account_id_forgets_the_removed_name(monkeypatch, still_live):
    """A creator removed from the watch and added back by account id was still
    left out by the username the removal recorded, so never recorded again."""
    monkeypatch.setattr(events, "_subscribers", {})

    async def fetch_online():
        return []

    async def record(stream, stop_event):
        pass

    watcher = fansly_live.LiveWatcher(fetch_online, record, site="fansly")
    watcher._last_online["123"] = {"accountId": "123", "username": "Alice"}
    watcher.remove_username("Alice", account_id="123")
    if not still_live:
        # a poll that no longer finds the creator live forgets the stop
        watcher.suppressed.clear()

    watcher.add_usernames(["123"])

    assert watcher.excluded_usernames == set()
    assert watcher._removed_ids == {}
    assert "123" not in watcher.suppressed
    stream = {"accountId": "123", "username": "Alice"}
    assert fansly_live.select_streams([stream], None, watcher.excluded_usernames) == [stream]


def test_live_watcher_readd_by_account_id_keeps_other_removed_creators(monkeypatch):
    monkeypatch.setattr(events, "_subscribers", {})

    async def fetch_online():
        return []

    async def record(stream, stop_event):
        pass

    watcher = fansly_live.LiveWatcher(fetch_online, record, site="fansly")
    watcher.remove_username("Alice", account_id="123")
    watcher.remove_username("Bob", account_id="456")

    watcher.add_usernames(["123"])

    assert watcher.excluded_usernames == {"bob", "456"}
    assert watcher._removed_ids == {"bob": {"456"}}
    assert watcher.suppressed == {"456"}


def test_live_watcher_readd_while_the_old_recording_closes_restarts_at_once(monkeypatch):
    """Removing a creator stops their recording, which takes a moment to
    close. Added back meanwhile, they are recorded again as soon as it has
    closed, not on the next interval (a minute or more of the stream)."""
    monkeypatch.setattr(events, "_subscribers", {})

    async def run():
        starts = []
        first_started = asyncio.Event()
        second_started = asyncio.Event()
        closed = asyncio.Event()

        async def fetch_online():
            return [{"accountId": "readd-7", "username": "alice"}]

        async def record(stream, stop_event):
            starts.append(stream["accountId"])
            if len(starts) == 1:
                first_started.set()
                await stop_event.wait()
                await closed.wait()
            else:
                second_started.set()
                await stop_event.wait()

        stop = asyncio.Event()
        watcher = fansly_live.LiveWatcher(
            fetch_online, record, max_concurrent=1, interval=60, jitter=0, site="fansly"
        )
        task = asyncio.create_task(watcher.run(stop))
        try:
            await asyncio.wait_for(first_started.wait(), timeout=2.0)

            watcher.remove_username("alice", account_id="readd-7")
            await asyncio.sleep(0.05)
            watcher.add_usernames(["alice"])
            # the check add_usernames asks for runs while the recording closes
            await asyncio.sleep(0.05)
            assert starts == ["readd-7"]

            closed.set()
            await asyncio.wait_for(second_started.wait(), timeout=2.0)
            assert starts == ["readd-7", "readd-7"]
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(run())


def test_live_watcher_paused_queue_says_it_is_paused(monkeypatch):
    """While polls are paused a waiting creator isn't short of a recording
    slot: the row says the pause is what holds it."""
    monkeypatch.setattr(events, "_subscribers", {})
    emitted = []
    events.subscribe("live_stream", lambda **kw: emitted.append(kw))

    async def run():
        async def fetch_online():
            return [{"accountId": "paused-1", "username": "creator_1"}]

        async def record(stream, stop_event):
            await stop_event.wait()

        stop = asyncio.Event()
        watcher = fansly_live.LiveWatcher(
            fetch_online, record, max_concurrent=2, interval=60, jitter=0, site="fansly"
        )
        watcher.paused = True
        task = asyncio.create_task(watcher.run(stop))
        try:
            await asyncio.sleep(0.1)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(run())

    reasons = [e["reason"] for e in emitted if e.get("status") == "queued"]
    assert reasons == ["Polls paused; starts when resumed"]


def test_app_readd_by_account_id_forgets_the_removed_username(tui_env):
    async def run():
        async def fetch_online():
            return []

        async def record(stream, stop_event):
            pass

        watcher = fansly_live.LiveWatcher(fetch_online, record, site="fansly")
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            app._watcher = watcher
            app._watcher_loop = asyncio.get_running_loop()
            app._handle_poll({
                "state": "ok",
                "site": "fansly",
                "online": [{"accountId": "12345", "username": "Creator_A"}],
            })
            app._remove_entry(app._streams["fansly:12345"])
            await asyncio.sleep(0)
            assert app._removed_user_ids == {("fansly", "creator_a"): "12345"}

            app._add_creators(["12345"])
            await asyncio.sleep(0)

            assert app._removed_keys == set()
            assert app._removed_user_ids == {}
            assert watcher.excluded_usernames == set()
            assert "12345" not in watcher.suppressed

            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


# ------------------------------------------------------------------ OnlyFans get_online_streams


class _FakeResponse:
    def __init__(self, status, data=None):
        self.status = status
        self.data = data

    async def json_(self):
        return self.data


class _FakeSession:
    def __init__(self, active_by_user):
        self.active_by_user = active_by_user
        self.checked_urls = []

    def requests_async(self, url=None, **kwargs):
        self.checked_urls.append(url)
        user = next((u for u in self.active_by_user if f"/{u}/" in (url or "")), None)
        is_active = self.active_by_user.get(user, False)

        class _Ctx:
            async def __aenter__(self_inner):
                return _FakeResponse(200, {"isActive": is_active})

            async def __aexit__(self_inner, *exc):
                return False

        return _Ctx()


def test_onlyfans_get_online_streams_all_users_with_filters_and_extra(monkeypatch):
    monkeypatch.setattr(events, "_subscribers", {})
    poll_targets = []
    events.subscribe(
        "live_poll",
        lambda **kw: poll_targets.append(kw["targets"]) if kw.get("state") == "targets" else None,
    )

    monkeypatch.setattr(
        settings,
        "get_settings",
        lambda: SimpleNamespace(
            usernames=None,
            excluded_username=None,
            username_search=None,
            blacklist=None,
            userlist=["vip"],
            live_watch=True,
        ),
    )
    monkeypatch.setattr(
        onlyfans_live.shared,
        "options",
        lambda s=None: {
            "usernames": None,
            "excluded": None,
            "username_search": None,
        },
    )
    monkeypatch.setattr(onlyfans_live.shared, "has_custom_user_filters", lambda s=None: True)

    async def fake_list_members(names, **kwargs):
        return []

    async def fake_active_helper(_a, _c, strict=True):
        return [{"id": 1, "username": "sub_creator", "hasStream": False}]

    async def fake_expired_helper(_a, _c, strict=True):
        return []

    async def fake_scrape_active(_c, strict=False):
        yield [{"id": 1, "username": "sub_creator", "hasStream": False}]

    async def fake_get_subscription(names):
        return [
            {"id": 99, "username": "extra_creator", "hasStream": True}
            for n in names
            if n.lower() == "extra_creator"
        ]

    monkeypatch.setattr(onlyfans_live, "_list_members", fake_list_members)
    monkeypatch.setattr(subscriptions, "activeHelper", fake_active_helper)
    monkeypatch.setattr(subscriptions, "expiredHelper", fake_expired_helper)
    monkeypatch.setattr(subscriptions, "scrape_subscriptions_active", fake_scrape_active)
    monkeypatch.setattr(individual, "get_subscription", fake_get_subscription)
    monkeypatch.setattr(
        manager,
        "Manager",
        SimpleNamespace(
            model_manager=SimpleNamespace(
                filter_models=lambda models: [m for m in models if m.name == "sub_creator"]
            )
        ),
    )

    watcher = SimpleNamespace(
        include_following=True,
        extra_usernames={"extra_creator"},
        excluded_usernames=set(),
    )
    c = _FakeSession({"sub_creator": False, "extra_creator": True})

    cache_tok = onlyfans_live._TARGET_CACHE.set({})
    watcher_tok = onlyfans_live._WATCHER.set(watcher)
    try:
        result = asyncio.run(onlyfans_live.get_online_streams(c, checks=c))
    finally:
        onlyfans_live._WATCHER.reset(watcher_tok)
        onlyfans_live._TARGET_CACHE.reset(cache_tok)

    assert any(r["username"] == "extra_creator" for r in result)
    assert poll_targets
    emitted_names = {t["username"] for t in poll_targets[-1]}
    assert "extra_creator" in emitted_names
    assert "sub_creator" in emitted_names


def test_onlyfans_get_online_streams_all_users_no_filters_caches_extra(monkeypatch):
    monkeypatch.setattr(events, "_subscribers", {})
    monkeypatch.setattr(
        settings,
        "get_settings",
        lambda: SimpleNamespace(
            usernames=None,
            excluded_username=None,
            username_search=None,
            blacklist=None,
            live_watch=True,
        ),
    )
    monkeypatch.setattr(
        onlyfans_live.shared,
        "options",
        lambda s=None: {
            "usernames": None,
            "excluded": None,
            "username_search": None,
        },
    )
    monkeypatch.setattr(onlyfans_live.shared, "has_custom_user_filters", lambda s=None: False)

    async def fake_list_members(names, **kwargs):
        return []

    async def fake_scrape_active(_c, strict=False):
        yield []

    lookup_calls = []

    async def fake_get_subscription(names):
        lookup_calls.append(list(names))
        return [
            {"id": 77, "username": "extra_one", "hasStream": False}
            for n in names
            if n.lower() == "extra_one"
        ]

    monkeypatch.setattr(onlyfans_live, "_list_members", fake_list_members)
    monkeypatch.setattr(subscriptions, "scrape_subscriptions_active", fake_scrape_active)
    monkeypatch.setattr(individual, "get_subscription", fake_get_subscription)

    watcher = SimpleNamespace(
        include_following=True,
        extra_usernames={"extra_one"},
        excluded_usernames=set(),
    )
    c = _FakeSession({"extra_one": True})

    cache_tok = onlyfans_live._TARGET_CACHE.set({})
    watcher_tok = onlyfans_live._WATCHER.set(watcher)
    try:
        res1 = asyncio.run(onlyfans_live.get_online_streams(c, checks=c))
        res2 = asyncio.run(onlyfans_live.get_online_streams(c, checks=c))
    finally:
        onlyfans_live._WATCHER.reset(watcher_tok)
        onlyfans_live._TARGET_CACHE.reset(cache_tok)

    assert [r["username"] for r in res1] == ["extra_one"]
    assert [r["username"] for r in res2] == ["extra_one"]
    # Individual lookup must be cached across polls when extra/excluded did not change
    assert len(lookup_calls) == 1


# ------------------------------------------------------------------ events.emit_sync


def test_emit_sync_dispatches_sync_isolates_errors_and_closes_async(monkeypatch, caplog):
    monkeypatch.setattr(events, "_subscribers", {})
    received = []
    async_ran = []

    def failing_sub(**kw):
        raise RuntimeError("subscriber boom")

    async def async_sub(**kw):
        async_ran.append(kw)

    def good_sub(**kw):
        received.append(kw)

    events.subscribe("live_stream", failing_sub)
    events.subscribe("live_stream", async_sub)
    events.subscribe("live_stream", good_sub)

    with caplog.at_level(logging.DEBUG, logger="shared"):
        events.emit_sync("live_stream", username="creator_a", status="recording")

    assert received == [{"username": "creator_a", "status": "recording"}]
    assert async_ran == []
    assert any("skipped in emit_sync" in r.message for r in caplog.records)
    assert any("subscriber boom" in r.message for r in caplog.records)


# ------------------------------------------------------------------ live_tui CLI command


def test_live_tui_cli_sets_flags_and_rejects_no_rich():
    # the program may already have the command: adding it twice raises
    if "live_tui" not in main_cmd.program.commands:
        main_cmd.program.add_command(live_tui_cmd.live_tui, "live_tui")

    params, _ = main_cmd.program(standalone_mode=False, prog_name="OF-Scraper", args=["live_tui"])
    assert params["live_tui"] is True
    assert params["live_watch"] is True
    assert params["live"] is False

    params_once, _ = main_cmd.program(
        standalone_mode=False, prog_name="OF-Scraper", args=["live_tui", "--once"]
    )
    assert params_once["live_tui"] is True
    assert params_once["live_watch"] is False
    assert params_once["live"] is True

    # the watch options added since: off unless given
    assert params["live_jitter"] is None
    assert params["refresh_users"] is False
    params_watch, _ = main_cmd.program(
        standalone_mode=False,
        prog_name="OF-Scraper",
        args=["live_tui", "--live-jitter", "2.5", "--refresh-users"],
    )
    assert params_watch["live_jitter"] == 2.5
    assert params_watch["refresh_users"] is True

    with pytest.raises(click.UsageError, match="no-rich"):
        main_cmd.program(
            standalone_mode=False, prog_name="OF-Scraper", args=["--no-rich", "live_tui"]
        )

    with pytest.raises(click.UsageError, match="no-rich"):
        main_cmd.program(
            standalone_mode=False, prog_name="OF-Scraper", args=["live_tui", "--no-rich"]
        )


def test_live_tui_cli_keeps_runtime_option_groups():
    param_names = {p.name for p in live_tui_cmd.live_tui.params}
    for required in (
        "username_search",
        "dynamic_rules",
        "auth_fail",
        "no_cache",
        "no_api_cache",
        "update_profile",
        "desc",
    ):
        assert required in param_names


def test_live_store_stop_resume_and_index_pruning():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.apply_poll_ok(
        "fansly",
        [
            {"accountId": "1", "username": "creator_a"},
            {"accountId": "2", "username": "creator_b"},
        ],
    )
    store.streams["fansly:1"].status = "recording"

    stopped = store.stop_all()
    assert len(stopped) == 2
    assert store.streams["fansly:1"].status == "stopping"
    assert store.streams["fansly:1"].reason == "Finalizing recording..."
    assert store.streams["fansly:2"].status == "stopped"

    resumed = store.resume_all()
    assert len(resumed) == 2
    assert all(e.status == "queued" and not e.user_stopped for e in resumed)

    store.streams["fansly:2"].status = "ended"
    assert store.clear_ended() == 1
    assert "fansly:2" not in store.streams
    assert ("fansly", "creator_b") not in store.username_index
    assert ("fansly", "creator_a") in store.username_index


def test_formatters_epoch_seconds_and_helpers():
    import datetime

    from ofscraper.classes.live_tui.formatters import (
        _epoch_seconds,
        _fmt_bytes,
        _fmt_hms,
    )

    assert _epoch_seconds(None) is None
    assert _epoch_seconds("") is None
    assert _epoch_seconds(0) is None
    assert _epoch_seconds(-10) is None
    assert _epoch_seconds(float("inf")) is None
    assert _epoch_seconds(float("-inf")) is None
    assert _epoch_seconds(float("nan")) is None
    assert _epoch_seconds("not-a-date") is None
    assert _epoch_seconds(1_700_000_000) == pytest.approx(1_700_000_000.0)
    assert _epoch_seconds(1_700_000_000_000) == pytest.approx(1_700_000_000.0)
    dt = datetime.datetime(2026, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
    assert _epoch_seconds(dt) == pytest.approx(dt.timestamp())
    assert _epoch_seconds("2026-01-01T00:00:00+00:00") == pytest.approx(dt.timestamp())
    assert _fmt_bytes(0) == "0 B"
    assert _fmt_bytes(1536) == "1.5 KB"
    assert _fmt_hms(3661) == "1:01:01"



# ------------------------------------------------------------------ PR #2 state & telemetry tests


def test_removed_creator_does_not_resurrect_on_stream_event():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.apply_targets("fansly", [{"accountId": "101", "username": "alice"}])
    entry = store.get("fansly:101")
    assert entry is not None

    store.remove_entry(entry)
    assert "fansly:101" not in store.streams

    # Subsequent stream event with account_id must not resurrect the row
    res, _, _ = store.apply_stream_event(
        "fansly", {"account_id": "101", "username": "alice", "status": "recording"}
    )
    assert res is None
    assert "fansly:101" not in store.streams

    # Placeholder-only removal must also block later stream events with account_id
    store.removed_keys.add("fansly:bob")
    res_bob, _, _ = store.apply_stream_event(
        "fansly", {"account_id": "202", "username": "bob", "status": "recording"}
    )
    assert res_bob is None
    assert "fansly:202" not in store.streams
    assert "fansly:bob" not in store.streams


def test_explicit_creator_persists_across_offline_polls_when_following_off():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.mark_explicit("fansly", ["alice"])

    # Stream event arrives before targets event
    entry, _, _ = store.apply_stream_event(
        "fansly", {"account_id": "101", "username": "alice", "status": "online"}
    )
    assert entry is not None
    assert entry.explicit is True

    # Non-explicit creator also appears
    store.apply_stream_event(
        "fansly", {"account_id": "202", "username": "bob", "status": "online"}
    )

    # Offline poll with Following OFF keeps explicit alice and drops non-explicit bob
    store.apply_poll_ok("fansly", [], include_following=False)
    assert "fansly:101" in store.streams
    assert store.streams["fansly:101"].status == "offline"
    assert "fansly:202" not in store.streams


def test_explicit_renamed_creator_persists_when_following_off_and_cleans_aliases_on_remove():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.mark_explicit("onlyfans", ["@oldname"])
    store.apply_targets(
        "onlyfans",
        [{"accountId": 5, "username": "newname", "looked_up_as": ["oldname"]}],
    )
    assert "onlyfans:5" in store.streams
    assert store.streams["onlyfans:5"].explicit is True

    store.apply_poll_ok("onlyfans", [], include_following=False)
    assert "onlyfans:5" in store.streams

    store.remove_entry(store.streams["onlyfans:5"])
    assert ("onlyfans", "oldname") not in store.explicit_names
    assert ("onlyfans", "newname") not in store.explicit_names
    assert ("onlyfans", "5") not in store.explicit_names


def test_monitored_count_includes_recording_ended_and_failed_excludes_stopped():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    statuses = {
        "1": "offline",
        "2": "online",
        "3": "queued",
        "4": "recording",
        "5": "stopped",
        "6": "stopping",
        "7": "ended",
        "8": "failed",
    }
    for aid, st in statuses.items():
        store.streams[f"fansly:{aid}"] = StreamRowState(
            key=f"fansly:{aid}",
            site="Fansly",
            account_id=aid,
            username=f"user{aid}",
            status=st,
        )

    # every creator still watched: only a stopped (or stopping) one isn't
    assert store.monitored_count() == 6
    assert store.should_show(store.streams["fansly:8"], "online") is True


def test_monitoring_and_ended_badges_have_distinct_glyphs():
    from ofscraper.classes.live_tui.formatters import format_cells

    monitoring = StreamRowState(
        key="fansly:1", site="Fansly", account_id="1", username="alice", status="offline"
    )
    ended = StreamRowState(
        key="fansly:2", site="Fansly", account_id="2", username="bob", status="ended"
    )
    mon_cell = format_cells(monitoring, 1000.0, chat_enabled=False)["status"].plain
    end_cell = format_cells(ended, 1000.0, chat_enabled=False)["status"].plain
    assert "[MONITORING]" in mon_cell and "○" in mon_cell
    assert "[ENDED]" in end_cell and "■" in end_cell


def test_app_handle_poll_updates_lookup_backoffs_without_error_state(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            app._filter_mode = "all"
            app._handle_poll({
                "state": "backoff",
                "site": "fansly",
                "poll": 3,
                "lookup_backoffs": [{"name": "ghost_user", "misses": 3, "poll": 3, "period": 10}],
            })
            assert app._poll_state != "error"
            assert app._poll_count == 0
            assert any(r.username == "ghost_user" and r.status == "backoff" for r in app._visible_entries())

    asyncio.run(run())


# ------------------------------------------------------------------ review follow-ups


def test_poll_moves_a_name_keyed_row_to_its_account_id():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.apply_targets("onlyfans", [{"username": "creator_a"}])
    assert list(store.streams) == ["onlyfans:creator_a"]

    store.apply_poll_ok("onlyfans", [{"accountId": 7, "username": "creator_a"}])

    assert list(store.streams) == ["onlyfans:7"]
    assert store.monitored_count() == 1


@pytest.mark.parametrize("via", ["targets", "poll"])
def test_a_removed_creator_stays_removed_when_it_comes_back_without_an_id(via):
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.apply_targets("onlyfans", [{"accountId": 7, "username": "creator_a"}])
    store.remove_entry(store.streams["onlyfans:7"])

    if via == "targets":
        store.apply_targets("onlyfans", [{"username": "creator_a"}])
    else:
        store.apply_poll_ok("onlyfans", [{"username": "creator_a"}])

    assert store.streams == {}


def test_a_removed_renamed_creator_comes_back_when_added_by_the_old_name():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    target = {"accountId": 5, "username": "newname", "looked_up_as": ["oldname"]}
    store.apply_targets("onlyfans", [target])
    store.remove_entry(store.streams["onlyfans:5"])

    # + Add User with the name the creator was looked up as
    store.restore_usernames("onlyfans", ["oldname"])
    store.apply_targets("onlyfans", [target])

    assert "onlyfans:5" in store.streams


@pytest.mark.parametrize(
    "added_as,row",
    [
        ("oldname", {"username": "newname", "looked_up_as": ["oldname"]}),
        ("10", {"username": "creator_a"}),
    ],
)
def test_turning_following_off_keeps_a_creator_added_by_alias_or_id(added_as, row):
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.streams["fansly:10"] = StreamRowState(
        key="fansly:10", site="Fansly", account_id="10", status="offline", **row
    )
    store.mark_explicit("fansly", [added_as])

    store.drop_offline_except({added_as})

    assert "fansly:10" in store.streams


def test_a_u_name_given_with_all_is_kept_after_following_is_turned_off(tui_env, monkeypatch):
    opts = fansly_live.options()
    monkeypatch.setattr(fansly_live, "options", lambda s=None: {**opts, "usernames": ["ALL", "creator_a"]})

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            app._store.apply_targets("fansly", [{"accountId": "10", "username": "creator_a"}])
            # Following turned off later (w): an offline poll keeps the -u creator
            app._store.apply_poll_ok("fansly", [], include_following=False)
            assert "fansly:10" in app._streams
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_lookup_backoff_monitored_and_all_filter():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.streams["fansly:1"] = StreamRowState(
        key="fansly:1", site="Fansly", account_id="1", username="failed_user", status="failed"
    )
    store.set_lookup_backoff("fansly", "missing_user", misses=3, poll=3, period=10)

    # 1 failed stream is monitored; lookup backoffs are excluded from monitored_count()
    assert store.monitored_count() == 1

    backoff_row = store.lookup_backoff_rows()[0]
    assert store.should_show(backoff_row, "online") is False
    assert store.should_show(backoff_row, "recording") is False
    assert store.should_show(backoff_row, "all") is True
    assert store.should_show(backoff_row, "all", "missing") is True
    assert store.should_show(backoff_row, "all", "other") is False

    store.clear_lookup_backoff("fansly", "missing_user")
    assert store.monitored_count() == 1


def test_lookup_missing_then_backoff_status_transition():
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.set_lookup_backoff("fansly", "dda", misses=1, poll=1, period=10, backed_off=False)
    missing_row = store.lookup_backoff_rows()[0]
    assert missing_row.status == "missing"
    assert store.should_show(missing_row, "online") is False
    assert store.should_show(missing_row, "recording") is False
    assert store.should_show(missing_row, "all") is True

    store.set_lookup_backoff("fansly", "dda", misses=3, poll=3, period=10, backed_off=True)
    backoff_row = store.lookup_backoff_rows()[0]
    assert backoff_row.status == "backoff"
    assert store.should_show(backoff_row, "all") is True


def test_toggling_following_updates_the_monitored_count_at_once(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            app._watcher = SimpleNamespace(
                include_following=True, extra_usernames=None, set_include_following=MagicMock()
            )
            app._watcher_loop = asyncio.get_running_loop()
            app._include_following = True
            app._streams["fansly:10"] = StreamRowState(
                key="fansly:10", site="Fansly", account_id="10", username="creator_off",
                status="offline",
            )
            app._refresh_telemetry()
            assert "Monitored: 1" in str(app.query_one("#telemetry_mid", Static).render())

            app.action_toggle_following()

            assert "Monitored: 0" in str(app.query_one("#telemetry_mid", Static).render())
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


@pytest.mark.parametrize("via", ["targets", "poll", "stream"])
def test_a_creator_that_turns_up_clears_its_lookup_row(via):
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.set_lookup_backoff("fansly", "@Late_Creator", misses=3, poll=3)
    if via == "targets":
        store.apply_targets("fansly", [{"accountId": "9", "username": "late_creator"}])
    elif via == "poll":
        store.apply_poll_ok("fansly", [{"accountId": "9", "username": "newname", "looked_up_as": ["late_creator"]}])
    else:
        store.apply_stream_event("fansly", {"username": "late_creator", "account_id": "9", "status": "recording"})

    assert store.lookup_backoff_rows() == []


def test_lookup_rows_sort_after_failed_and_by_name():
    from ofscraper.classes.live_tui.formatters import sort_key_for_entry
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    failed = StreamRowState(key="fansly:1", site="Fansly", account_id="1", username="zed", status="failed")
    store.set_lookup_backoff("fansly", "bravo", misses=3, poll=3)
    store.set_lookup_backoff("fansly", "alpha", misses=1, poll=1, backed_off=False)
    first = store.lookup_backoff_rows()
    rows = sorted([*first, failed], key=lambda r: sort_key_for_entry(r, "status", 0.0))
    # built again on every table rebuild: the order mustn't follow build time
    again = sorted([*reversed(store.lookup_backoff_rows()), failed],
                   key=lambda r: sort_key_for_entry(r, "status", 0.0))

    assert [r.username for r in rows] == ["zed", "alpha", "bravo"]
    assert [r.username for r in again] == ["zed", "alpha", "bravo"]


def test_a_lookup_row_has_no_folder_button():
    from ofscraper.classes.live_tui.formatters import format_cells
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    store.set_lookup_backoff("fansly", "ghost_user", misses=3, poll=3)
    cells = format_cells(store.lookup_backoff_rows()[0], 0.0, chat_enabled=False)

    assert cells["act_folder"].plain == "—"
    assert cells["act_remove"].plain == "[Remove]"


def test_removing_a_lookup_row_stops_watching_the_name(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test() as pilot:
            app._watcher = SimpleNamespace(remove_username=MagicMock())
            app._watcher_loop = asyncio.get_running_loop()
            app._filter_mode = "all"
            app._handle_poll({
                "state": "backoff", "site": "fansly", "poll": 3,
                "lookup_backoffs": [{"name": "ghost_user", "misses": 3, "poll": 3, "backed_off": True}],
            })
            entry = app._store.get("fansly:backoff:ghost_user")
            assert entry is not None

            app._remove_entry(entry)
            await pilot.pause()

            assert app._store.lookup_backoff_rows() == []
            app._watcher.remove_username.assert_called_once_with("ghost_user", None)
            if app._live_thread:
                app._live_thread.stop(timeout=5)

    asyncio.run(run())


@pytest.mark.parametrize("status", ["backoff", "missing"])
def test_a_lookup_row_has_no_folder_to_open(status, monkeypatch):
    import ofscraper.classes.live_tui.app as app_mod

    opened = []
    monkeypatch.setattr(app_mod, "_resolve_entry_target", lambda entry: opened.append(entry))
    app = LiveStreamApp.__new__(LiveStreamApp)
    app.notify = lambda *a, **k: opened.append(("notify", a))
    entry = StreamRowState(
        key=f"fansly:{status}", site="fansly", account_id="", username="ghost_user", status=status
    )

    app._open_entry_folder(entry)

    assert opened == []


@pytest.mark.parametrize("status", ["backoff", "missing"])
@pytest.mark.parametrize("filter_mode", ["online", "recording"])
def test_a_lookup_row_shows_only_in_the_all_filter(status, filter_mode):
    from ofscraper.classes.live_tui.state import LiveStore

    store = LiveStore()
    entry = StreamRowState(
        key=f"fansly:{status}", site="fansly", account_id="", username="ghost_user", status=status
    )
    assert store.should_show(entry, "all")
    assert not store.should_show(entry, filter_mode)


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("poll_again", [False, True])
def test_removal_prunes_queue_without_requesting_a_poll(tui_env, once, poll_again):
    async def scenario():
        polls = 0
        started = []
        stop = asyncio.Event()

        async def fetch():
            nonlocal polls
            polls += 1
            names = ["active", "removed", "waiting"] if polls == 1 else ["waiting", "later"]
            return [{"accountId": f"id-{name}", "username": name} for name in names]

        async def record(stream, creator_stop):
            started.append(stream["username"])
            if stream["username"] == "active":
                watcher.remove_username("removed")
                if once:
                    watcher.remove_username("active", account_id="id-active")
                if poll_again:
                    watcher.request_poll()
            elif not once and stream["username"] == ("later" if poll_again else "waiting"):
                stop.set()

        watcher = fansly_live.LiveWatcher(fetch, record, max_concurrent=1, once=once)
        await watcher.run(stop)
        assert polls == (2 if poll_again else 1)
        assert started == ["active", "waiting"] + (["later"] if poll_again else [])

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("during_fetch", [False, True])
def test_removal_while_paused_does_not_poll(tui_env, during_fetch):
    async def scenario():
        polls = 0
        started = []
        stop = asyncio.Event()

        def pause_and_remove():
            watcher.set_paused(True)
            watcher.remove_username("active", account_id="id-active")

        async def fetch():
            nonlocal polls
            polls += 1
            if during_fetch and polls == 1:
                pause_and_remove()
            return [{"accountId": f"id-{name}", "username": name} for name in ("active", "waiting")]

        async def record(stream, creator_stop):
            started.append(stream["username"])
            pause_and_remove()

        def on_poll(state, **kw):
            if state == "waiting" and kw["paused"]:
                stop.set()

        events.subscribe("live_poll", on_poll)
        watcher = fansly_live.LiveWatcher(fetch, record, max_concurrent=1)
        await watcher.run(stop)
        assert polls == 1
        assert started == ([] if during_fetch else ["active"])

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("once", [False, True])
@pytest.mark.parametrize("fails", [False, True])
def test_scope_change_during_poll_does_not_start_old_targets(tui_env, fails, once):
    async def scenario():
        started = []
        polls = []
        stop = asyncio.Event()
        fetching = asyncio.Event()
        release = asyncio.Event()

        def on_poll(**kw):
            polls.append(kw)
            if kw["state"] == "waiting":
                stop.set()

        events.subscribe("live_poll", on_poll)

        async def fetch():
            if not watcher.include_following:
                fansly_live.runtime.emit_targets("fansly")
                return []
            targets = [{"accountId": "41", "username": "a_creator"}]
            fansly_live.runtime.emit_targets("fansly", targets)
            fetching.set()
            await release.wait()
            if fails:
                raise RuntimeError("obsolete lookup")
            return targets

        async def record(stream, creator_stop):
            started.append(stream["accountId"])

        watcher = fansly_live.LiveWatcher(fetch, record, include_following=True, once=once)
        task = asyncio.create_task(watcher.run(stop))
        await fetching.wait()
        watcher.set_include_following(False)
        release.set()
        await task
        assert started == []
        assert not [p for p in polls if p["state"] == "error"]
        assert [p["targets"] for p in polls if p["state"] == "targets"] == [[]]
        assert [p["online"] for p in polls if p["state"] == "ok"] == [[]]

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("stopped", [False, True])
def test_poll_error_only_shown_while_watching(tui_env, stopped):
    polls = []
    events.subscribe("live_poll", lambda **kw: polls.append(kw))
    stop = asyncio.Event()

    async def fetch():
        if stopped:
            stop.set()
        raise RuntimeError("lookup failed")

    watcher = fansly_live.LiveWatcher(fetch, None, once=True)
    asyncio.run(watcher.run(stop))
    errors = [p["error"] for p in polls if p["state"] == "error"]
    assert errors == ([] if stopped else ["lookup failed"])


def test_lookup_backoffs_from_an_obsolete_poll_are_not_shown(tui_env):
    async def scenario():
        polls = []
        shown = {"earlier"}
        stop = asyncio.Event()
        fetching = asyncio.Event()
        release = asyncio.Event()

        def on_poll(**kw):
            polls.append(kw)
            if kw["state"] == "waiting":
                stop.set()

        events.subscribe("live_poll", on_poll)

        async def fetch():
            if not watcher.include_following:
                return []
            fansly_live.runtime.emit_lookup_backoffs("fansly", [({"gone": 3}, 1)], shown)
            fetching.set()
            await release.wait()
            return []

        watcher = fansly_live.LiveWatcher(fetch, None, include_following=True)
        task = asyncio.create_task(watcher.run(stop))
        await fetching.wait()
        watcher.set_include_following(False)
        release.set()
        await task
        assert not [p for p in polls if p["state"] == "backoff"]
        # what the screen shows is unchanged, so the next poll can clear it
        assert shown == {"earlier"}

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_a_scope_change_from_a_poll_subscriber_does_not_poll_again_while_paused(tui_env):
    async def scenario():
        polls = 0
        stop = asyncio.Event()

        def on_poll(state, **kw):
            if state == "ok" and not watcher.paused:
                watcher.set_paused(True)
                watcher.remove_username("waiting", account_id="id-waiting")
            if state == "waiting" and kw["paused"]:
                stop.set()

        events.subscribe("live_poll", on_poll)

        async def fetch():
            nonlocal polls
            polls += 1
            return [{"accountId": "id-waiting", "username": "waiting"}]

        watcher = fansly_live.LiveWatcher(fetch, None)
        await watcher.run(stop)
        assert polls == 1

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_a_failed_current_poll_still_shows_its_lookup_backoffs(tui_env):
    polls = []
    events.subscribe("live_poll", lambda **kw: polls.append(kw))

    async def fetch():
        fansly_live.runtime.emit_lookup_backoffs("fansly", [({"gone": 3}, 1)], set())
        raise RuntimeError("lookup failed")

    watcher = fansly_live.LiveWatcher(fetch, None, once=True)
    asyncio.run(watcher.run(asyncio.Event()))
    assert [p["state"] for p in polls if p["state"] in ("backoff", "error")] == ["backoff", "error"]


def test_the_chat_can_be_turned_on_for_onlyfans(tui_env, monkeypatch):
    monkeypatch.setattr(sites, "is_fansly", lambda: False)

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            button = app.query_one("#btn_toggle_chat")
            assert "OFF" in str(button.label) and not button.disabled
            told = []
            monkeypatch.setattr(app, "_call_watcher", lambda *args: told.append(args) or True)
            app.action_toggle_chat()
            assert told == [("set_chat_enabled", True)] and "ON" in str(button.label)
            entry = StreamRowState(key="onlyfans:7", site="OnlyFans", account_id="7", username="ann", status="recording", chat_count=3)
            app._update_chat_title(entry)
            assert "@ann (3 msg)" in str(app.query_one("#chat_pane_title", Static).render())
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


# ------------------------------------------------------------------ Watch


def test_watch_shows_the_highlighted_stream_with_the_chat_if_its_on(tui_env, monkeypatch, tmp_path):
    from ofscraper.classes.live_tui.formatters import COLUMNS
    from ofscraper.utils.live import view

    asked, notes = [], []

    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test(size=(200, 50)) as pilot:
            monkeypatch.setattr(app, "notify", lambda text, **kw: notes.append(text))
            app._handle_stream({"site": "onlyfans", "account_id": "1", "username": "ann", "status": "joining"})
            await pilot.pause()
            app.action_watch_creator()
            assert not asked, "there's nothing to show yet"
            path = tmp_path / "ann.mkv"
            app._handle_stream({"site": "onlyfans", "account_id": "1", "username": "ann", "status": "recording",
                                "part_path": path})
            monkeypatch.setattr(view, "watch", lambda *a, **kw: asked.append((a, kw)) or True)
            await pilot.press("v")
            app._chat_enabled = True
            table = app.query_one("#streams_table")
            table.move_cursor(row=0, column=[key for key, _, _ in COLUMNS].index("act_watch"))
            await pilot.press("enter")
            assert asked == [(("onlyfans", "ann", path), {"chat": False}), (("onlyfans", "ann", path), {"chat": True})]

            def missing(*a, **kw):
                raise FileNotFoundError("VLC wasn't found")

            monkeypatch.setattr(view, "watch", missing)
            app.action_watch_creator()
            assert notes[-1] == "VLC wasn't found"
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


def _creator(name, active=True):
    return CreatorRow(username=name, active=active)


async def _picker_app(monkeypatch, load, saved=()):
    monkeypatch.setattr(menu, "_load_cached_creator_rows", lambda: list(saved))
    monkeypatch.setattr(menu, "load_every_creator_row", load)
    app = LiveStreamApp(watch=True, runner=_idle_runner)
    app.added = []
    app._call_watcher = lambda method, *args: app.added.append((method, *args)) or True
    return app


def _names(app):
    options = app.screen.query_one("#pick_list", SelectionList)
    return [options.get_option_at_index(i).value for i in range(options.option_count)]


def test_add_creators_picks_from_the_list(tui_env, monkeypatch):
    async def run():
        rows = [_creator("dave", active=False), _creator("bob"), _creator("alice"), _creator("carol")]
        app = await _picker_app(monkeypatch, lambda: rows)
        async with app.run_test(size=(120, 40)) as pilot:
            app._store.mark_explicit(app._site_label.lower(), ["alice"])
            await pilot.press("u")
            await app.workers.wait_for_complete()
            await pilot.pause()
            # expired ones come after the active ones, the ones watched last
            assert _names(app) == ["bob", "carol", "dave", "alice"]

            await pilot.press("down", "space")
            await pilot.pause()
            search = app.screen.query_one("#pick_search", Input)
            search.focus()
            await pilot.press(*"car")
            await pilot.pause()
            assert _names(app) == ["carol"]
            await pilot.press("down", "space")
            search.value = ""
            await pilot.pause()
            await pilot.click("#pick_add")
            await pilot.pause()

            # the one ticked before searching is still added
            assert app.added == [("add_usernames", ["bob", "carol"])]
            assert app._store.is_explicit(app._site_label.lower(), "bob")
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_add_creators_takes_a_typed_name_when_the_list_does_not_load(tui_env, monkeypatch):
    async def run():
        def load():
            raise OSError("offline")

        app = await _picker_app(monkeypatch, load)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("u")
            await app.workers.wait_for_complete()
            await pilot.pause()
            note = str(app.screen.query_one("#pick_note", Static).render())
            assert note == "Couldn't load your creators. Type a username instead."
            app.screen.query_one("#pick_search", Input).value = "@erin, frank"
            await pilot.press("enter")
            await pilot.pause()
            assert app.added == [("add_usernames", ["erin", "frank"])]
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_the_creator_list_fits_a_small_terminal(tui_env, monkeypatch):
    async def run():
        app = await _picker_app(monkeypatch, lambda: [_creator(f"creator_{i}") for i in range(50)])
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("u")
            await app.workers.wait_for_complete()
            await pilot.pause()
            box = app.screen.query_one(".ofsc_modal_box").content_region
            for name in ("#pick_search", "#pick_list", "#pick_note", "#pick_add"):
                assert box.contains_region(app.screen.query_one(name).region), name
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_part_of_a_listed_name_is_not_added(tui_env, monkeypatch):
    async def run():
        app = await _picker_app(monkeypatch, lambda: [_creator("alice")])
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("u")
            await app.workers.wait_for_complete()
            await pilot.press(*"ali", "enter")
            await pilot.pause()
            assert app.added == []
            assert app.focused.id == "pick_list"
            # the dashboard's own shortcuts don't run behind the list
            await pilot.press("S", "q")
            assert app.added == [] and not app._stopping
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen.id == "_default" and app.added == []
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_every_creator_is_listed_when_the_command_names_one(monkeypatch):
    bob = SimpleNamespace(name="bob")
    saved = []

    async def get_models(all_main_models=False):
        assert all_main_models
        return [bob]

    monkeypatch.setattr(settings, "get_settings", lambda *a, **k: SimpleNamespace(usernames=["alice"]))
    monkeypatch.setattr(sites, "is_fansly", lambda: False)
    monkeypatch.setattr(retriver, "get_models", get_models)
    monkeypatch.setattr(menu.tui, "creator_row_from_model", lambda m: _creator(m.name))
    monkeypatch.setattr(menu, "_save_cached_creator_rows", saved.append)
    assert [row.username for row in menu.load_every_creator_row()] == ["bob"]
    assert saved == []


@pytest.mark.parametrize(("key", "leaves"), [("y", True), ("n", False), ("escape", False)])
def test_esc_asks_before_leaving(tui_env, key, leaves):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test(size=(120, 40)) as pilot:
            app._streams["onlyfans:1"] = StreamRowState(
                key="onlyfans:1", site="OnlyFans", account_id="1", username="ann", status="recording"
            )
            # Esc closes an open search first
            await pilot.press("slash", "escape")
            assert app.screen.id == "_default"
            await pilot.press("escape")
            await pilot.pause()
            text = " ".join(str(s.render()) for s in app.screen.query(Static))
            assert "Leave livestreams?" in text and "1 recording will stop" in text
            assert not app._stopping

            await pilot.press(key)
            await pilot.pause()
            assert app._stopping is leaves
            app._live_thread.stop(timeout=5)

    asyncio.run(run())


def test_the_help_line_names_row_shortcuts(tui_env):
    async def run():
        app = LiveStreamApp(watch=True, runner=_idle_runner)
        async with app.run_test():
            line = str(app.query_one("#keybind_footer", Static).render())
            app._live_thread.stop(timeout=5)
        assert line == "[s] Stop [r] Resume [v] Watch [d] Remove [o] Folder [+/-] Slots [Esc] Leave"

    asyncio.run(run())


def test_only_a_stream_being_recorded_can_be_watched():
    from ofscraper.classes.live_tui.formatters import format_cells

    def cell(status):
        row = StreamRowState(key="onlyfans:1", site="OnlyFans", account_id="1", username="ann", status=status)
        return format_cells(row, 0, chat_enabled=False)["act_watch"].plain

    assert cell("recording") == "[Watch]"
    assert {cell(s) for s in ("offline", "joining", "queued", "ended", "backoff")} == {"—"}
