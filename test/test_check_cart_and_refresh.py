"""Check-table cart batching and failed-post refresh."""

# ----------------------------------------------------------------------
# From test_check_cart_batch.py
# Cart batches report each file as it finishes, and retry only failures (#439).
# ----------------------------------------------------------------------

import asyncio
import logging
import queue
import threading
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import ofscraper.commands.check as check
from ofscraper.commands.scraper.actions.download import download
from ofscraper.commands.scraper.actions.download import run as workers


def _media(mid):
    return SimpleNamespace(
        id=mid, filename=f"file{mid}.jpg", post=object(),
        mark_download_succeeded=Mock(), mark_download_skipped=Mock(),
        mark_download_failed=Mock(),
    )


@pytest.fixture
def batch(monkeypatch):
    updates = Mock()
    refill = Mock()
    cdm = Mock(return_value=True)
    record = Mock()
    monkeypatch.setattr(check.app, "app", SimpleNamespace(update_cell_state=updates), raising=False)
    monkeypatch.setattr(check, "_record_row_file", record)
    monkeypatch.setattr(check, "data_refill", refill)
    # Faked like data_refill: the real one fetches posts over the network.
    monkeypatch.setattr(check, "_refresh_failed_posts", lambda *a: False)
    monkeypatch.setattr(check, "time", SimpleNamespace(sleep=Mock()))
    monkeypatch.setattr(check.network, "check_cdm", cdm)
    monkeypatch.setattr(check.operations, "table_init_create", Mock())
    monkeypatch.setattr(check.manager, "Manager", SimpleNamespace(
        current_model_manager=SimpleNamespace(get_model=lambda _: SimpleNamespace(
            active=True, expired_string=None))))
    monkeypatch.setattr(check.process_user_batch, "counter", 0)
    media = [_media(i) for i in range(4)]
    fresh = [_media(i) for i in range(4)]
    collection = SimpleNamespace(find_media_item=lambda mid, post_id=None: media[mid])
    monkeypatch.setitem(check.check_user_dict, "1", {"collection": collection})

    def refresh(_):
        collection.find_media_item = lambda mid, post_id=None: fresh[mid]
    refill.side_effect = refresh

    def go():
        posts = [m.post for m in media]
        rows = [(str(m.id), {}) for m in media]
        state.totals = check.process_user_batch("a creator", 1, media, posts, rows)
        return posts

    state = SimpleNamespace(go=go, media=media, fresh=fresh, updates=updates,
                            refill=refill, cdm=cdm, record=record)
    return state


def test_cart_sends_all_files_and_updates_each_row_before_batch_returns(monkeypatch, batch):
    calls = []

    def process(username, model_id, media, posts, on_result=None):
        calls.append(list(media))
        # Completion order differs from cart order.
        for m, result, style in [(media[3], "downloaded", "bold green"),
                                 (media[1], "skipped", "bold bright_yellow"),
                                 (media[0], "downloaded", "bold green"),
                                 (media[2], "downloaded", "bold green")]:
            on_result(m, result)
            batch.updates.assert_called_with(str(m.id), f"[{result}]", style)
        return (0, 0, 3, 1, 0)

    monkeypatch.setattr(check, "process_dicts", process)
    batch.go()
    assert calls == [batch.media]
    assert batch.updates.call_count == 4
    assert batch.record.call_count == 3
    batch.refill.assert_not_called()
    batch.go()
    batch.cdm.assert_called_once()


@pytest.mark.parametrize("typed_keys", [False, True])
def test_cart_keeps_selected_post_for_shared_media(monkeypatch, typed_keys):
    from ofscraper.managers.postcollection import PostCollection

    collection = PostCollection()
    for pid in (101, 202):
        key = ("post", pid) if typed_keys else pid
        collection._posts_map[key] = SimpleNamespace(
            all_media=[SimpleNamespace(id=5, post_id=pid, post=SimpleNamespace(id=pid))]
        )
    monkeypatch.setitem(check.check_user_dict, "1", {"collection": collection})
    models = SimpleNamespace(add_models=Mock(), get_model=lambda _: SimpleNamespace(id=1))
    monkeypatch.setattr(check.manager, "Manager", SimpleNamespace(current_model_manager=models))
    media, post, *_ = check._get_data_from_row(dict(username="a_creator", media_id=5, post_id=202))
    assert (media.post_id, post.id) == (202, 202)


def test_failed_files_retry_together_once_with_fresh_media(monkeypatch, batch):
    calls = []
    original = list(batch.media)

    def process(username, model_id, media, posts, on_result=None):
        calls.append(list(media))
        if len(calls) == 1:
            for m, result in zip(media, ["downloaded", "skipped", "failed", "failed"]):
                on_result(m, result)
        else:
            batch.refill.assert_called_once_with(1)
            check.time.sleep.assert_called_once_with(1)
            assert media == batch.fresh[2:]
            assert posts == [m.post for m in batch.fresh[2:]]
            on_result(media[0], "downloaded")
            on_result(media[1], "failed")
        return (0, 0, 1, 0, 1)

    monkeypatch.setattr(check, "process_dicts", process)
    posts = batch.go()
    assert calls == [original, batch.fresh[2:]]
    assert batch.updates.call_args_list == [
        (("0", "[downloaded]", "bold green"),),
        (("1", "[skipped]", "bold bright_yellow"),),
        (("2", "[downloaded]", "bold green"),),
        (("3", "[failed]", "bold red"),),
    ]
    assert batch.media == original[:2] + [batch.fresh[2], original[3]]
    assert posts == [m.post for m in batch.media]


def test_a_retried_failure_reported_again_as_skipped_isnt_counted_as_failed(
    monkeypatch, batch
):
    # an empty copy of a photo whose twin is downloaded is reported as
    # failed, then as skipped once the run's downloads are done
    def process(username, model_id, media, posts, on_result=None):
        for m in media:
            on_result(m, "failed" if m.id == 3 else "downloaded")
        if len(media) == 1:
            on_result(media[0], "skipped")
        return (0, 0, 0, 0, 0)

    monkeypatch.setattr(check, "process_dicts", process)
    batch.go()
    assert batch.updates.call_args_list[-2:] == [
        (("3", "[failed]", "bold red"),),
        (("3", "[skipped]", "bold bright_yellow"),),
    ]
    assert batch.totals["failed"] == 0


def test_text_only_is_not_a_failed_media_batch(monkeypatch, batch):
    from unittest.mock import AsyncMock

    # Real batch, retry and process_dicts. Replace text I/O and network.
    for media in batch.media:
        media.post = SimpleNamespace(id=media.id, text_status="saved")
    monkeypatch.setattr(
        download.settings, "get_settings", lambda: SimpleNamespace(text=True, text_only=True)
    )
    write_text = AsyncMock()
    monkeypatch.setattr(download, "textDownloader", write_text)
    with asyncio.Runner() as runner:
        runner.get_loop()
        batch.go()
    assert (
        write_text.await_count,
        batch.refill.call_count,
        batch.totals["failed"],
    ) == (1, 0, 0)


def test_text_only_reports_failed_writes_for_every_row_of_the_post(monkeypatch, batch):
    import ofscraper.utils.text as text
    from ofscraper.classes.of.posts import Post

    for media, pid in zip(batch.media, (10, 10, 20, 30), strict=True):
        media.post = Post(
            {"id": pid, "text": "caption" if pid != 30 else ""}, 1, "a_creator", "timeline"
        )
    monkeypatch.setattr(check.manager.Manager, "stats_manager", Mock(), raising=False)
    monkeypatch.setattr(
        download.settings, "get_settings",
        lambda: SimpleNamespace(text=True, text_only=True, force_all=False, force_model_unique=False),
    )
    monkeypatch.setattr(text, "logging", Mock())
    monkeypatch.setattr(text, "file_text", lambda value: value)
    original_write = text._write_text

    async def write(post):
        if post.id == 20:
            post.mark_text("saved")
        else:
            await original_write(post)

    monkeypatch.setattr(text, "_write_text", write)
    paths = Mock(side_effect=PermissionError("directory is read-only"))
    monkeypatch.setattr(text.placeholder, "Textholders", paths)
    with asyncio.Runner() as runner:
        runner.get_loop()
        batch.go()
    paths.assert_called_once()
    assert batch.media[0].post.text_status == "failed"
    assert [call.args[1] for call in batch.updates.call_args_list] == [
        "[failed]", "[failed]", "[skipped]", "[skipped]",
    ]
    assert batch.totals["failed"] == 2
    batch.refill.assert_not_called()
    batch.record.assert_not_called()


def test_unreported_file_is_failed_after_one_refill_and_retry(monkeypatch, batch, caplog):
    calls = []

    def process(username, model_id, media, posts, on_result=None):
        calls.append([m.id for m in media])
        for m in media:
            if m.id != 3:
                on_result(m, "downloaded")
        return (0, 0, 0, 0, 0)

    monkeypatch.setattr(check, "process_dicts", process)
    with caplog.at_level(logging.INFO, logger="shared"):
        batch.go()
    assert calls == [[0, 1, 2, 3], [3]]
    batch.refill.assert_called_once_with(1)
    check.time.sleep.assert_called_once_with(1)
    assert batch.updates.call_args_list == [
        (("0", "[downloaded]", "bold green"),),
        (("1", "[downloaded]", "bold green"),),
        (("2", "[downloaded]", "bold green"),),
        (("3", "[failed]", "bold red"),),
    ]
    assert caplog.messages.count("Download failed for file3.jpg.") == 1


def test_batch_totals_add_up_both_passes_with_bytes_and_failures(monkeypatch, batch):
    from ofscraper.commands.scraper.actions.utils import globals as common_globals

    calls = []

    def process(username, model_id, media, posts, on_result=None):
        calls.append(len(media))
        # a real call resets the counters, then counts this pass only
        if len(calls) == 1:
            common_globals.total_bytes_downloaded = 300
            for m, result in zip(media, ["downloaded", "downloaded", "skipped", "failed"]):
                on_result(m, result)
            return (1, 0, 1, 1, 1)
        common_globals.total_bytes_downloaded = 50
        on_result(media[0], "failed")
        return (0, 0, 0, 0, 1)

    monkeypatch.setattr(check, "process_dicts", process)
    monkeypatch.setattr(common_globals, "total_bytes_downloaded", 0)
    batch.go()
    assert calls == [4, 1]
    # the retry's reset can't lose the first pass's bytes; a file failed in
    # the first pass and again in the retry counts once
    assert batch.totals == {"videos": 1, "audios": 0, "photos": 1,
                            "forced": 1, "failed": 1, "bytes": 350}


def test_batch_totals_skip_the_last_batchs_bytes_when_nothing_downloads(monkeypatch, batch):
    from ofscraper.commands.scraper.actions.utils import globals as common_globals

    def process(username, model_id, media, posts, on_result=None):
        # returned before downloading (e.g. text only): counters untouched
        return (0, 0, 0, 0, 0)

    monkeypatch.setattr(check, "process_dicts", process)
    monkeypatch.setattr(common_globals, "total_bytes_downloaded", 999)
    batch.go()
    assert batch.totals == {"videos": 0, "audios": 0, "photos": 0,
                            "forced": 0, "failed": 4, "bytes": 0}


def test_old_batch_name_still_works_for_the_gui_patch():
    assert check._process_user_batch is check.process_user_batch


@pytest.mark.parametrize("callback", [False, True], ids=["normal-scrape", "callback"])
def test_downloader_results_totals_concurrency_and_log(monkeypatch, caplog, callback):
    media = [_media(i) for i in range(5)]
    # Exercise successful media types, intentional skip, and a raised failure.
    outcomes = {0: "images", 1: "videos", 2: "audios", 3: "forced_skipped"}
    received = []
    active = 0
    peak = 0
    release = None

    async def fake_download(c, item, model_id, username):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 2:
            release.set()
        await asyncio.wait_for(release.wait(), timeout=2)
        await asyncio.sleep(0)
        active -= 1
        if item.id == 4:
            raise RuntimeError("transfer failed")
        return outcomes[item.id], 10

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(download.settings, "get_settings", lambda: SimpleNamespace(text=False, text_only=False))
    monkeypatch.setattr(download, "get_max_workers", lambda: 2)
    monkeypatch.setattr(download.manager, "Manager", SimpleNamespace(session=SimpleNamespace(get_download_session=session)))
    monkeypatch.setattr(download.progress_utils, "setup_live", lambda _: nullcontext())
    monkeypatch.setattr(download, "setDirectoriesDate", Mock())
    monkeypatch.setattr(download.cache, "close", Mock())
    monkeypatch.setattr(download.progress_updater, "download", SimpleNamespace(
        add_overall_task=Mock(return_value=1), update_overall_task=Mock(), remove_overall_task=Mock()))
    monkeypatch.setattr(workers, "download", fake_download)
    monkeypatch.setattr(workers, "get_medialog", lambda _: "file")
    monkeypatch.setattr(workers, "log_download_progress", Mock())

    def init():
        for attr in ("video_count", "audio_count", "photo_count", "forced_skipped", "skipped", "total_bytes_downloaded", "total_bytes"):
            monkeypatch.setattr(download.common_globals, attr, 0, raising=False)
        # Executor cleanup is still exercised by process_dicts.
        from concurrent.futures import ThreadPoolExecutor
        monkeypatch.setattr(download.common_globals, "thread", ThreadPoolExecutor(1), raising=False)
        monkeypatch.setattr(download.common_globals, "log", Mock())

    monkeypatch.setattr(download.common_globals, "mainProcessVariableInit", init)

    async def go():
        nonlocal release
        release = asyncio.Event()
        kwargs = {"on_result": lambda m, result: received.append((m.id, result))} if callback else {}
        return await download.process_dicts("a creator", 1, media, [], **kwargs)

    with caplog.at_level(logging.INFO, logger="shared"):
        totals = asyncio.run(go())
    assert totals == (1, 1, 1, 1, 1)
    assert peak == 2
    assert caplog.messages == ["Downloading up to 2 files at a time"]
    assert sorted(received) == ([(0, "downloaded"), (1, "downloaded"), (2, "downloaded"),
                                 (3, "skipped"), (4, "failed")] if callback else [])
    media[0].mark_download_succeeded.assert_called_once()
    media[3].mark_download_skipped.assert_called_once()
    media[4].mark_download_failed.assert_called_once()


def test_stopped_result_is_not_downloaded_or_retried(monkeypatch, batch):
    def process(username, model_id, media, posts, on_result=None):
        for m in media:
            on_result(m, "stopped")
    monkeypatch.setattr(check, "process_dicts", process)
    batch.go()
    assert batch.updates.call_args_list == [
        ((str(i), "[stopped]", "bold cyan"),) for i in range(4)
    ]
    batch.record.assert_not_called()
    batch.refill.assert_not_called()


def test_missing_queue_row_leaves_downloading_state(monkeypatch):
    table = check.app
    app = table.InputApp()
    row = dict(index=1, downloaded=False, download_cart="[added]")
    app.table_data = [row]
    monkeypatch.setattr(table, "app", app, raising=False)
    monkeypatch.setattr(table, "row_queue", queue.Queue())
    table.row_queue.put(app.cart.take_for_download()[0])
    monkeypatch.setattr(
        check, "_get_data_from_row", Mock(side_effect=ValueError("missing"))
    )
    monkeypatch.setattr(check, "log", Mock())
    monkeypatch.setattr(check, "final_action", Mock())
    monkeypatch.setattr(check.manager, "Manager", Mock())
    check._process_queued_rows()
    assert row["download_cart"] in ("[failed]", "[added]")


def test_failed_refill_does_not_release_a_new_send_of_a_finished_row(monkeypatch, batch):
    table = check.app
    app = table.InputApp()
    first, second = app.table_data = [
        dict(index=i, downloaded=False, download_cart="[added]", unlocked=True)
        for i in range(2)
    ]
    monkeypatch.setattr(table, "app", app)
    monkeypatch.setattr(table, "row_queue", queue.Queue())
    monkeypatch.setattr(check, "log", Mock())
    monkeypatch.setattr(check, "final_action", Mock())
    monkeypatch.setattr(check.manager, "Manager", Mock())

    def prepare(row):
        media = batch.media[row["index"]]
        return media, media.post, "a_creator", 1

    def process(username, model_id, media, posts, on_result):
        on_result(media[0], "skipped")
        on_result(media[1], "failed")

    def refill(model_id):
        # The first row can be sent again while the second is retrying.
        assert app.cart.toggle_media(first)
        table.row_queue.put(app.cart.take_for_download()[0])
        raise OSError("could not refresh the second post")

    monkeypatch.setattr(check, "_get_data_from_row", prepare)
    monkeypatch.setattr(check, "process_dicts", process)
    batch.refill.side_effect = refill
    for entry in app.cart.take_for_download():
        table.row_queue.put(entry)
    check._process_queued_rows()
    assert second["download_cart"] == "[failed]"
    assert first["download_cart"] == "[downloading]"
    assert not app.cart.toggle_media(first)
    assert table.row_queue.get_nowait() == ("0", first)
    assert table.row_queue.empty()


def test_stop_restores_unstarted_batch_rows_without_retry(monkeypatch, batch):
    from ofscraper.commands.scraper.actions.download import stop
    stop.clear()
    def process(username, model_id, media, posts, on_result=None):
        on_result(media[0], "downloaded")
        stop.request()
        on_result(media[1], "stopped")
    monkeypatch.setattr(check, "process_dicts", process)
    try:
        batch.go()
        assert batch.updates.call_args_list == [
            (("0", "[downloaded]", "bold green"),),
            (("1", "[stopped]", "bold cyan"),),
            (("2", "[added]", "bold light_goldenrod2"),),
            (("3", "[added]", "bold light_goldenrod2"),),
        ]
        batch.refill.assert_not_called()
    finally:
        stop.clear()


def test_stop_during_refill_keeps_worker_alive_for_next_cart(monkeypatch, batch):
    from ofscraper.commands.scraper.actions.download import stop

    stop.clear()
    fetching = threading.Event()
    completed = threading.Event()
    wake = threading.Event()
    shutdown = threading.Event()
    errors = []
    calls = []
    rows = [(str(m.id), {"media_id": m.id}) for m in batch.media]
    cart = queue.Queue()
    for row in rows:
        cart.put(row)

    @stop.fetching
    async def fetch():
        fetching.set()
        await asyncio.Event().wait()

    batch.refill.side_effect = lambda _: asyncio.run(fetch())

    def process(username, model_id, media, posts, on_result=None):
        calls.append([m.id for m in media])
        for m in media:
            on_result(m, "downloaded" if len(calls) > 1 or m.id == 0 else "failed")

    class WorkerDone(BaseException):
        pass

    def idle(_):
        wake.wait(2)
        wake.clear()
        if shutdown.is_set():
            raise WorkerDone

    clear = stop.clear

    def batch_done():
        clear()
        completed.set()

    def worker():
        try:
            check.process_download_queue()
        except WorkerDone:
            pass
        except BaseException as exc:
            errors.append(exc)
        finally:
            completed.set()

    model_manager = check.manager.Manager.current_model_manager
    monkeypatch.setattr(model_manager, "mark_as_processed", Mock(), raising=False)
    monkeypatch.setattr(model_manager, "clear_scrape_queues", Mock(), raising=False)
    monkeypatch.setattr(check.manager.Manager, "stats_manager", Mock(), raising=False)
    after = Mock()
    monkeypatch.setattr(check, "after_download_action_script", after)
    monkeypatch.setattr(check, "final_action", Mock())
    monkeypatch.setattr(check.app, "row_queue", cart)
    monkeypatch.setattr(check, "_get_data_from_row", lambda row: (
        batch.media[row["media_id"]], batch.media[row["media_id"]].post, "a creator", 1))
    monkeypatch.setattr(check, "process_dicts", process)
    monkeypatch.setattr(check.time, "sleep", idle)
    monkeypatch.setattr(stop, "clear", batch_done)
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        assert fetching.wait(2)
        stop.request()
        assert completed.wait(2)
        assert thread.is_alive()
        assert errors == []
        assert not stop.requested.is_set()
        assert not check._downloading.is_set()
        assert calls == [[0, 1, 2, 3]]
        assert batch.updates.call_args_list == [
            (("0", "[downloaded]", "bold green"),),
            *[((str(i), "[added]", "bold light_goldenrod2"),) for i in range(1, 4)],
        ]
        after.assert_not_called()
        completed.clear()
        batch.updates.reset_mock()
        for row in rows[1:]:
            cart.put(row)
        wake.set()
        assert completed.wait(2)
        assert thread.is_alive()
        assert errors == []
        assert calls == [[0, 1, 2, 3], [1, 2, 3]]
        assert batch.updates.call_args_list == [
            ((str(i), "[downloaded]", "bold green"),) for i in range(1, 4)
        ]
        batch.refill.assert_called_once_with(1)
        after.assert_called_once()
    finally:
        shutdown.set()
        stop.request()
        wake.set()
        thread.join(3)
        clear()
    assert not thread.is_alive()

# ----------------------------------------------------------------------
# From test_check_refill_382.py
# A failed download in a check table refreshes only its own creator (#382).
# ----------------------------------------------------------------------

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

import ofscraper.commands.check as check

IDS = {"creator_a": "111", "creator_b": "222"}
NAMES = {v: k for k, v in IDS.items()}


def _refill(monkeypatch, command, model_id):
    fetched = []
    processed = []

    def fetch(*args, **kwargs):
        # every API fake records the model id it was asked for
        model = next(str(a) for a in args if str(a) in NAMES)

        async def inner():
            fetched.append(model)
            return []

        return inner()

    async def nothing(*args, **kwargs):
        return None

    async def fake_process(username, model_id, posts):
        processed.append(str(model_id))

    @contextlib.asynccontextmanager
    async def fake_session(**kwargs):
        yield object()

    current = SimpleNamespace(
        command=command,
        force=False,
        file=None,
        url=list(IDS),
        check_usernames=list(IDS),
        file_usernames=None,
        check_area=["Timeline"],
        timeline_strict=False,
    )
    monkeypatch.setattr(check.settings, "get_settings", lambda: current)
    monkeypatch.setattr(check.manager, "Manager", SimpleNamespace(session=SimpleNamespace(aget_ofsession=fake_session)))
    monkeypatch.setattr(check.auth_requests, "make_headers", lambda: None)
    monkeypatch.setattr(check.profile, "get_id", lambda name, **kw: IDS[name])
    monkeypatch.setattr(check.profile, "scrape_profile", lambda name: {"username": NAMES.get(name, name)})
    monkeypatch.setattr(check, "read_check", lambda *a: None)
    monkeypatch.setattr(check, "set_check", lambda *a: None)
    monkeypatch.setattr(check, "process_post_media", fake_process)
    for name in ("table_init_create", "make_post_table_changes", "make_messages_table_changes"):
        monkeypatch.setattr(check.operations, name, nothing)
    monkeypatch.setattr(check.timeline, "get_timeline_posts", fetch)
    monkeypatch.setattr(check.messages_, "get_messages", fetch)
    monkeypatch.setattr(check.paid_, "get_paid_posts", fetch)
    monkeypatch.setattr(check.highlights, "get_stories_post", fetch)
    monkeypatch.setattr(check.highlights, "get_highlight_post", fetch)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        check.data_refill(model_id)
    finally:
        asyncio.set_event_loop(None)
        loop.close()
    return fetched, processed


@pytest.mark.parametrize("command", ["post_check", "msg_check", "paid_check", "story_check"])
def test_refill_fetches_and_processes_only_the_failing_creator(monkeypatch, command):
    fetched, processed = _refill(monkeypatch, command, 222)
    assert fetched and set(fetched) == {"222"}
    assert processed == ["222"]

# ----------------------------------------------------------------------
# From test_check_refresh_failed.py
# Refresh failed cart posts without scanning the creator's whole history.
# ----------------------------------------------------------------------

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import ofscraper.commands.check as check
from ofscraper.commands.scraper.actions.download import stop
from ofscraper.classes.of.media import Media
# batch fixture is defined above (from test_check_cart_batch.py)

# The shared batch fixture fakes the refresh; these tests need the real one.
_real_refresh_failed_posts = check._refresh_failed_posts


def _post(post_id, media_ids, area="post", link="old"):
    return {"id": post_id, "responseType": area, "media": [
        {"id": mid, "type": "photo", "files": {"full": {"url": link}}}
        for mid in media_ids
    ]}


@pytest.fixture
def refresh_batch(monkeypatch, batch):
    stop.clear()
    monkeypatch.setattr(check, "_refresh_failed_posts", _real_refresh_failed_posts)
    collection = check.PostCollection(username="a creator", model_id=1)
    collection.add_posts([_post(100, [0, 1]), _post(101, [2]), _post(102, [3])])
    monkeypatch.setitem(check.check_user_dict, "1", {"collection": collection})
    monkeypatch.setattr(check, "insert_media", AsyncMock())
    monkeypatch.setattr(Media, "filename", property(lambda self: f"file{self.id}.jpg"))
    calls = []

    def process(username, model_id, media, posts, on_result):
        if stop.requested.is_set():
            return
        calls.append(list(media))
        for item in media:
            on_result(item, "failed" if len(calls) == 1 and item.id in batch.failed_ids
                      else "downloaded")

    monkeypatch.setattr(check, "process_dicts", process)

    @asynccontextmanager
    async def session(**kwargs):
        yield "session"

    monkeypatch.setattr(check.manager.Manager, "session", SimpleNamespace(aget_ofsession=session), raising=False)
    batch.calls = calls
    batch.collection = collection
    batch.failed_ids = {0, 1}
    yield batch
    stop.clear()


def test_failed_timeline_fetches_post_once_and_retries_new_link(monkeypatch, refresh_batch):
    batch = refresh_batch
    fetch = Mock(return_value=_post(100, [0, 1], link="fresh"))
    monkeypatch.setattr(check, "get_individual_timeline_post", fetch)
    batch.go()
    fetch.assert_called_once_with(100)
    batch.refill.assert_not_called()
    assert [[m.id for m in call] for call in batch.calls] == [[0, 1, 2, 3], [0, 1]]
    assert [m.url for m in batch.calls[1]] == ["fresh", "fresh"]


def test_failed_message_uses_message_fetcher(monkeypatch, refresh_batch):
    batch = refresh_batch
    batch.collection.add_posts([_post(100, [0, 1], "message")], overwrite=True)
    fetch = AsyncMock(return_value=_post(100, [0, 1], "message", "fresh"))
    monkeypatch.setattr(check.messages_, "get_individual_messages_post", fetch)
    batch.go()
    fetch.assert_awaited_once_with(1, 100, "session")
    batch.refill.assert_not_called()
    assert [m.url for m in batch.calls[1]] == ["fresh", "fresh"]


@pytest.mark.parametrize("area", ["profile", "stories", "highlights"])
def test_unsupported_area_falls_back_once(monkeypatch, refresh_batch, area):
    batch = refresh_batch
    batch.collection.add_posts([check.posts_.Post(_post(100, [0, 1]), 1, "a creator", area)], overwrite=True)
    stories = AsyncMock(return_value=[])
    highlights = AsyncMock(return_value=[])
    monkeypatch.setattr(check.highlights, "get_individual_stories", stories)
    monkeypatch.setattr(check.highlights, "get_individual_highlights", highlights)
    batch.go()
    stories.assert_not_called()
    highlights.assert_not_called()
    batch.refill.assert_called_once_with(1)
    assert len(batch.calls) == 2


@pytest.mark.parametrize("result", [None, {"error": True}, RuntimeError("fetch failed")])
def test_failed_single_fetch_falls_back_once(monkeypatch, refresh_batch, result):
    batch = refresh_batch
    fetch = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
    monkeypatch.setattr(check, "get_individual_timeline_post", fetch)
    batch.go()
    fetch.assert_called_once_with(100)
    batch.refill.assert_called_once_with(1)
    assert len(batch.calls) == 2


def test_stop_during_refresh_restores_pending_rows(monkeypatch, refresh_batch):
    batch = refresh_batch
    batch.failed_ids = {0, 1, 2}

    def fetch(post_id):
        stop.request()
        return _post(post_id, [0, 1], link="fresh")

    fetch = Mock(side_effect=fetch)
    monkeypatch.setattr(check, "get_individual_timeline_post", fetch)
    batch.go()
    fetch.assert_called_once_with(100)
    assert len(batch.calls) == 1
    batch.refill.assert_not_called()
    assert batch.updates.call_args_list[-3:] == [
        (("0", "[added]", "bold light_goldenrod2"),),
        (("1", "[added]", "bold light_goldenrod2"),),
        (("2", "[added]", "bold light_goldenrod2"),),
    ]


def test_failed_paid_posts_fetch_list_once_and_retry_new_links(monkeypatch, refresh_batch):
    batch = refresh_batch
    batch.failed_ids = {0, 1, 2}
    batch.collection.add_posts([
        check.posts_.Post(_post(100, [0, 1]), 1, "a creator", "paid"),
        check.posts_.Post(_post(101, [2]), 1, "a creator", "paid"),
    ], overwrite=True)
    fetch = Mock(return_value=[
        _post(100, [0, 1], link="fresh"),
        _post(101, [2], link="fresh"),
    ])
    monkeypatch.setattr(check.paid_, "get_paid_posts", fetch)
    batch.go()
    fetch.assert_called_once_with("a creator", 1)
    batch.refill.assert_not_called()
    assert [[m.id for m in call] for call in batch.calls] == [[0, 1, 2, 3], [0, 1, 2]]
    assert [m.url for m in batch.calls[1]] == ["fresh", "fresh", "fresh"]


def test_missing_paid_post_falls_back_once(monkeypatch, refresh_batch):
    batch = refresh_batch
    batch.failed_ids = {0, 1, 2}
    batch.collection.add_posts([
        check.posts_.Post(_post(100, [0, 1]), 1, "a creator", "paid"),
        check.posts_.Post(_post(101, [2]), 1, "a creator", "paid"),
    ], overwrite=True)
    fetch = Mock(return_value=[_post(100, [0, 1], link="fresh")])
    monkeypatch.setattr(check.paid_, "get_paid_posts", fetch)
    batch.go()
    fetch.assert_called_once_with("a creator", 1)
    batch.refill.assert_called_once_with(1)
    assert len(batch.calls) == 2


def test_stop_exception_during_paid_refresh_restores_pending_rows(monkeypatch, refresh_batch):
    batch = refresh_batch
    batch.collection.add_posts([
        check.posts_.Post(_post(100, [0, 1]), 1, "a creator", "paid")
    ], overwrite=True)

    def fetch(username, model_id):
        stop.request()
        raise stop.DownloadsStopped

    fetch = Mock(side_effect=fetch)
    monkeypatch.setattr(check.paid_, "get_paid_posts", fetch)
    batch.go()
    fetch.assert_called_once_with("a creator", 1)
    assert len(batch.calls) == 1
    batch.refill.assert_not_called()
    check.time.sleep.assert_not_called()
    assert batch.updates.call_args_list == [
        (("2", "[downloaded]", "bold green"),),
        (("3", "[downloaded]", "bold green"),),
        (("0", "[added]", "bold light_goldenrod2"),),
        (("1", "[added]", "bold light_goldenrod2"),),
    ]


def test_text_only_turned_on_mid_batch_keeps_downloaded_rows(monkeypatch, batch):
    options = SimpleNamespace(text_only=False)
    monkeypatch.setattr(check.settings, "get_settings", lambda: options)
    for media in batch.media:
        media.post = SimpleNamespace(id=media.id, text_status="saved")

    def process(username, model_id, media, posts, on_result=None):
        for m in media:
            on_result(m, "downloaded")
        # another part of the program changes the setting while the batch runs
        options.text_only = True
        return (0, 0, len(media), 0, 0)

    monkeypatch.setattr(check, "process_dicts", process)
    batch.go()
    states = [call.args[1] for call in batch.updates.call_args_list]
    assert states == ["[downloaded]"] * 4
