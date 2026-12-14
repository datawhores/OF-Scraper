"""Old OnlyFans posts that list a photo twice, once as an empty file.

Some 2017-2018 posts list a photo under two media ids with the same uploaded
file name. One copy is the photo; the other is a zero-byte file on OnlyFans'
storage (its storage key is often d41d8cd98f00b204e9800998ecf8427e, the MD5
of nothing), which the CDN answers with 200 and no body. The empty copy
can't download, but the photo does, through its twin, so the run counts the
empty copy as skipped instead of failed. A photo with no working copy stays
failed, unless download_options.photo_preview_fallback (on by default)
saves its preview.

Found and fixed by cjb900 in the GUI patch (v540, v541).

The download loop, the result counting and the database are the app's own;
only the transfer is faked: a working copy is recorded as downloaded, and an
empty one goes through the downloader's real check of the reply.
"""

import asyncio
import contextlib
import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.classes.placeholder as placeholder
import ofscraper.commands.scraper.actions.download.download as download
import ofscraper.commands.scraper.actions.download.run as run
import ofscraper.db.operations as operations
import ofscraper.utils.config.data as config_data
import ofscraper.utils.events as events
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.classes.of.posts import Post
from ofscraper.commands.scraper.actions.download import stop
from ofscraper.commands.scraper.actions.download.utils import empty_twins
from ofscraper.commands.scraper.actions.download.managers.main_download import (
    MainDownloadManager,
)
from ofscraper.db.operations_.media import batch_mediainsert, mark_media_as_downloaded

MODEL_ID = 12345
USERNAME = "a-creator"
CDN = "https://cdn2.onlyfans.com/files/"
EMPTY_KEY = "d/d4/d41/d41d8cd98f00b204e9800998ecf8427e/"
SIGNED = "?Policy=p&Signature=s&Key-Pair-Id=k"


def photo(media_id, path, preview=None):
    files = {"full": {"url": CDN + path + SIGNED}}
    if preview:
        files["preview"] = {"url": CDN + preview + SIGNED}
    return {"id": media_id, "type": "photo", "canView": True, "files": files}


def post(post_id, *media):
    return Post(
        {
            "id": post_id,
            "postedAt": "2017-06-28T03:04:05+00:00",
            "text": "",
            "media": list(media),
        },
        MODEL_ID, USERNAME, responsetype="timeline",
    )


@pytest.fixture
def env(monkeypatch, tmp_path):
    real = settings.get_settings()
    # the preview fallback is on by default; tests of it turn it on here
    stub = SimpleNamespace(
        **{**dict(real), "text": False, "text_only": False, "photo_preview_fallback": False}
    )
    monkeypatch.setattr(settings, "get_settings", lambda *a, **k: stub)
    db = tmp_path / "user_data.db"
    monkeypatch.setattr(
        placeholder.databasePlaceholder,
        "databasePathHelper",
        lambda self, model_id, model_username: db,
    )
    monkeypatch.setattr(operations, "create_backup", lambda *a, **k: None)
    monkeypatch.setattr(stop, "requested", threading.Event())

    async def create():
        await operations.create_tables(db_path=db)

    asyncio.run(create())

    @asynccontextmanager
    async def session():
        yield object()

    progress = SimpleNamespace(
        add_overall_task=Mock(return_value=1),
        remove_overall_task=Mock(),
        update_overall_task=Mock(),
    )
    monkeypatch.setattr(
        download.manager,
        "Manager",
        SimpleNamespace(session=SimpleNamespace(get_download_session=session)),
    )
    monkeypatch.setattr(download.progress_utils, "setup_live", lambda _: nullcontext())
    monkeypatch.setattr(download.progress_updater, "download", progress)
    monkeypatch.setattr(download, "setDirectoriesDate", Mock())

    def init():
        # the run's counters and pool, without the log file handlers
        g = download.common_globals
        g.set_up_contexvars()
        for name in ("photo_count", "video_count", "audio_count", "skipped",
                     "forced_skipped", "stopped", "total_bytes", "total_bytes_downloaded"):
            monkeypatch.setattr(g, name, 0, raising=False)
        monkeypatch.setattr(g, "thread", ThreadPoolExecutor(1), raising=False)
        monkeypatch.setattr(g, "sem", asyncio.Semaphore(6), raising=False)
        monkeypatch.setattr(g, "log", logging.getLogger("shared"), raising=False)

    monkeypatch.setattr(download.common_globals, "mainProcessVariableInit", init)
    monkeypatch.setattr(run, "log_download_progress", Mock())
    # no pause between items
    real_sleep = asyncio.sleep
    monkeypatch.setattr(run.asyncio, "sleep", lambda s: real_sleep(0))

    fetched = []
    # what the CDN holds: a link's path -> its bytes (b"" for an empty file)
    cdn = {}
    # paths a filter skips, as a size limit does
    filtered = set()
    # paths being fetched when the user stops the run
    stopping = set()

    async def main_download(self, c, ele, username, model_id):
        """The transfer: an empty file goes through the downloader's own
        check of the reply; any other file is recorded as downloaded."""
        path = ele.url.split("?")[0].removeprefix(CDN)
        fetched.append((ele.id, path))
        if path in stopping:
            stop.request()  # Ctrl+C while this file is coming in
            await asyncio.sleep(0)
        if path in filtered:
            ele.mediatype = "forced_skipped"
            ele.download_reason = "smaller than size_min"
            return "forced_skipped", 0
        body = cdn[path]
        reply = SimpleNamespace(status=200, headers={"content-length": str(len(body))})
        self._check_status(reply, ele, {})
        await mark_media_as_downloaded(
            ele, model_id=model_id, username=username, downloaded=True,
            filename=f"{await ele.final_filename}.jpg", directory="out", size=len(body),
        )
        return ele.mediatype, len(body)

    monkeypatch.setattr(MainDownloadManager, "main_download", main_download)
    return SimpleNamespace(stub=stub, db=db, cdn=cdn, fetched=fetched, filtered=filtered, stopping=stopping)


def insert(medialist):
    async def scrape():
        await batch_mediainsert(medialist, model_id=MODEL_ID, username=USERNAME)

    asyncio.run(scrape())


def mark(ele, **kwargs):
    async def save():
        await mark_media_as_downloaded(
            ele, model_id=MODEL_ID, username=USERNAME, downloaded=True, **kwargs
        )

    asyncio.run(save())


def go(env, posts, on_result=None):
    medialist = [m for p in posts for m in p.media]
    insert(medialist)
    counts = download.process_dicts(USERNAME, MODEL_ID, medialist, posts, on_result=on_result)
    return counts, medialist


def rows(env):
    with contextlib.closing(sqlite3.connect(env.db)) as conn:
        found = conn.execute(
            "SELECT media_id, downloaded, skip_permanent FROM medias ORDER BY media_id"
        ).fetchall()
        conn.commit()
        return {media_id: (bool(done), bool(skip)) for media_id, done, skip in found}


# a post with a photo listed twice, as in the report: same uploaded name,
# different storage keys; the first is the photo, the second is empty
def twins_post(env, post_id=500):
    env.cdn["a/ab/abc/abcdefgh/11111111-IMG-0001.jpg"] = b"x" * 2000000
    env.cdn[EMPTY_KEY + "11111111-IMG-0001.jpg"] = b""
    return post(
        post_id,
        photo(5001, "a/ab/abc/abcdefgh/11111111-IMG-0001.jpg"),
        photo(5002, EMPTY_KEY + "11111111-IMG-0001.jpg"),
    )


# (videos, audios, photos, forced_skipped, skipped): skipped is a failure,
# forced_skipped an intended skip
@pytest.mark.parametrize("order", ["twin first", "empty first"])
def test_an_empty_copy_with_a_downloaded_twin_counts_as_skipped(env, order, caplog):
    p = twins_post(env)
    if order == "empty first":
        p._post["media"].reverse()
    results = []
    finished = []

    def on_finished(ele, username, result, reason):
        finished.append((ele.id, result, reason))

    events.subscribe("item_finished", on_finished)
    try:
        with caplog.at_level(logging.INFO, logger="shared"):
            counts, media = go(env, [p], on_result=lambda m, r: results.append((m.id, r)))
    finally:
        events.unsubscribe("item_finished", on_finished)

    assert counts == (0, 0, 1, 1, 0)
    empty = next(m for m in media if m.id == 5002)
    assert empty.download_succeeded is None
    assert empty.media["download_status"] == "skipped"
    # saved as a permanent skip, so the next run leaves it out
    assert rows(env) == {5001: (True, False), 5002: (True, True)}
    # the empty copy is reported as failed, then as skipped once the twin is in
    assert results[-1] == (5002, "skipped")
    assert finished[-1][:2] == (5002, "skipped")
    assert "IMG-0001" in finished[-1][2]
    assert "media 5001 in the same post is downloaded" in caplog.text


def test_a_twin_downloaded_by_an_earlier_run_counts(env):
    p = twins_post(env)
    # the earlier run downloaded the photo; this run has only the empty copy
    insert(p.media)
    mark(p.media[0], filename="11111111-IMG-0001.jpg", directory="out", size=1)
    medialist = [p.media[1]]
    counts = download.process_dicts(USERNAME, MODEL_ID, medialist, [p])

    assert counts == (0, 0, 0, 1, 0)
    assert rows(env)[5002] == (True, True)


def test_an_empty_photo_without_a_twin_still_fails(env):
    env.cdn["q/qr/qrs/qrstuvwx/22222222-IMG-0002.jpg"] = b""
    env.cdn["m/mn/mno/mnopqrst/33333333-IMG-0003.jpg"] = b"x" * 10
    lone = post(
        600,
        photo(6001, "q/qr/qrs/qrstuvwx/22222222-IMG-0002.jpg"),
        photo(6002, "m/mn/mno/mnopqrst/33333333-IMG-0003.jpg"),
    )
    # the same uploaded name in another post isn't a twin
    env.cdn["a/aa/aaa/aaaa/1-IMG-0002.jpg"] = b"x" * 10
    other = post(555, photo(1, "a/aa/aaa/aaaa/1-IMG-0002.jpg"))

    counts, media = go(env, [lone, other])

    assert counts == (0, 0, 2, 0, 1)
    assert rows(env)[6001] == (False, False)
    assert next(m for m in media if m.id == 6001).download_succeeded is False


def test_two_empty_copies_both_fail(env):
    env.cdn["a/1-x.jpg"] = b""
    env.cdn["b/2-x.jpg"] = b""
    p = post(9, photo(101, "a/1-x.jpg"), photo(102, "b/2-x.jpg"))

    counts, _ = go(env, [p])

    assert counts == (0, 0, 0, 0, 2)
    assert rows(env) == {101: (False, False), 102: (False, False)}


def test_a_permanently_skipped_empty_copy_is_not_a_twin(env):
    # run 1 settles copy A against the photo; on a later run, copy B (also
    # empty) must not count A's skip as a download
    env.cdn["a/1-x.jpg"] = b""
    env.cdn["b/2-x.jpg"] = b""
    p = post(9, photo(101, "a/1-x.jpg"), photo(102, "b/2-x.jpg"))
    insert(p.media)
    mark(p.media[0], skip_permanent=True)

    counts = download.process_dicts(USERNAME, MODEL_ID, [p.media[1]], [p])

    assert counts == (0, 0, 0, 0, 1)


def test_another_failure_is_not_settled(env, monkeypatch):
    p = twins_post(env)

    async def refused(self, c, ele, username, model_id):
        if ele.id == 5002:
            raise RuntimeError("the server answered 404, not downloaded")
        return await real(self, c, ele, username, model_id)

    real = MainDownloadManager.main_download
    monkeypatch.setattr(MainDownloadManager, "main_download", refused)

    counts, _ = go(env, [p])

    assert counts == (0, 0, 1, 0, 1)
    assert rows(env)[5002] == (False, False)


def test_a_stopped_run_is_not_settled(env, monkeypatch):
    p = twins_post(env)
    real = MainDownloadManager.main_download

    async def then_stop(self, c, ele, username, model_id):
        try:
            return await real(self, c, ele, username, model_id)
        finally:
            if ele.id == 5002:
                stop.requested.set()

    monkeypatch.setattr(MainDownloadManager, "main_download", then_stop)

    counts, _ = go(env, [p])

    assert rows(env)[5002] == (False, False)
    assert counts[3] == 0


# the preview fallback (download_options.photo_preview_fallback)

def gone_post(env, preview=True):
    env.cdn["q/qr/qrs/qrstuvwx/22222222-IMG-0002.jpg"] = b""
    if preview:
        env.cdn["q/qr/qrs/qrstuvwx/preview.jpg"] = b"p" * 280000
    return post(
        600,
        photo(
            6001, "q/qr/qrs/qrstuvwx/22222222-IMG-0002.jpg",
            preview="q/qr/qrs/qrstuvwx/preview.jpg" if preview else None,
        ),
    )


def test_the_preview_is_saved_when_the_setting_is_on(env, caplog):
    env.stub.photo_preview_fallback = True
    p = gone_post(env)
    results = []

    with caplog.at_level(logging.INFO, logger="shared"):
        counts, media = go(env, [p], on_result=lambda m, r: results.append((m.id, r)))

    assert counts == (0, 0, 1, 0, 0)
    assert env.fetched == [
        (6001, "q/qr/qrs/qrstuvwx/22222222-IMG-0002.jpg"),
        (6001, "q/qr/qrs/qrstuvwx/preview.jpg"),
    ]
    ele = media[0]
    assert ele.download_succeeded is True
    # named as the full-size file, marked as the preview
    assert ele.filename == "22222222-IMG-0002_preview"
    assert results[-1] == (6001, "downloaded")
    assert rows(env)[6001] == (True, False)
    assert "saved its smaller preview instead" in caplog.text


def test_no_preview_without_the_setting(env):
    p = gone_post(env)

    counts, _ = go(env, [p])

    assert counts == (0, 0, 0, 0, 1)
    assert len(env.fetched) == 1


def test_the_preview_fallback_is_on_by_default():
    with of_env.builtin_defaults():
        assert config_data.get_photo_preview_fallback(config={}) is True


def test_a_saved_preview_is_logged(env, caplog):
    env.stub.photo_preview_fallback = True
    p = gone_post(env)

    with caplog.at_level(logging.INFO, logger="shared"):
        go(env, [p])

    warnings = [
        r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
    ]
    assert warnings == [
        "Media 6001 in post 600: OnlyFans has no full-size file for this photo; "
        "saved its smaller preview instead (22222222-IMG-0002_preview)"
    ]
    assert (
        "1 photo saved from its preview; set download_options.photo_preview_fallback "
        "to false to leave such photos failed instead"
    ) in caplog.text


def test_nothing_is_logged_without_a_saved_preview(env, caplog):
    env.stub.photo_preview_fallback = True
    p = gone_post(env, preview=False)

    with caplog.at_level(logging.INFO, logger="shared"):
        go(env, [p])

    assert "saved its smaller preview" not in caplog.text
    assert "saved from" not in caplog.text


def test_a_photo_with_no_preview_stays_failed(env):
    env.stub.photo_preview_fallback = True
    p = gone_post(env, preview=False)

    counts, _ = go(env, [p])

    assert counts == (0, 0, 0, 0, 1)
    assert len(env.fetched) == 1


def test_an_empty_preview_stays_failed(env):
    env.stub.photo_preview_fallback = True
    p = gone_post(env)
    env.cdn["q/qr/qrs/qrstuvwx/preview.jpg"] = b""

    counts, media = go(env, [p])

    assert counts == (0, 0, 0, 0, 1)
    assert media[0].download_succeeded is False
    assert rows(env)[6001] == (False, False)
    # a retry fetches the full-size file under its own name
    assert media[0].url.split("?")[0].endswith("/22222222-IMG-0002.jpg")
    assert media[0].filename == "22222222-IMG-0002"


def test_a_photo_with_a_twin_doesnt_use_the_preview(env):
    env.stub.photo_preview_fallback = True
    p = twins_post(env)
    p._post["media"][1]["files"]["preview"] = {"url": CDN + "z/zy/preview.jpg" + SIGNED}
    env.cdn["z/zy/preview.jpg"] = b"p"

    counts, _ = go(env, [p])

    assert counts == (0, 0, 1, 1, 0)
    assert all(not path.endswith("preview.jpg") for _, path in env.fetched)


def test_a_skipped_preview_counts_as_skipped_and_keeps_its_type(env):
    env.stub.photo_preview_fallback = True
    p = gone_post(env)
    env.filtered.add("q/qr/qrs/qrstuvwx/preview.jpg")
    results = []

    counts, media = go(env, [p], on_result=lambda m, r: results.append((m.id, r)))

    assert counts == (0, 0, 0, 1, 0)
    ele = media[0]
    assert ele.mediatype == "Images"
    assert ele.filename == "22222222-IMG-0002"
    assert results[-1] == (6001, "skipped")


@pytest.mark.parametrize(
    "name, uploaded",
    [
        ("22222222-IMG-0002.jpg", "IMG-0002.jpg"),
        ("front-photo.jpg", "front-photo.jpg"),
        ("photo.jpg", "photo.jpg"),
    ],
)
def test_only_a_leading_number_is_left_out_of_the_uploaded_name(name, uploaded):
    ele = SimpleNamespace(files_source={"full": CDN + "a/" + name + SIGNED})
    assert empty_twins.upload_name(ele) == uploaded


def test_fansly_media_are_not_checked(env, monkeypatch):
    monkeypatch.setattr(download.sites, "is_fansly", lambda: True)
    p = twins_post(env)

    counts, _ = go(env, [p])

    assert counts == (0, 0, 1, 0, 1)  # the empty copy stays failed


def test_stopping_during_a_preview_ends_the_previews(env):
    env.stub.photo_preview_fallback = True
    first = gone_post(env)
    env.stopping.add("q/qr/qrs/qrstuvwx/preview.jpg")
    env.cdn["r/rs/rst/rstuvwxy/33333333-IMG-0003.jpg"] = b""
    env.cdn["r/rs/rst/rstuvwxy/preview.jpg"] = b"p"
    second = post(
        700,
        photo(7001, "r/rs/rst/rstuvwxy/33333333-IMG-0003.jpg", preview="r/rs/rst/rstuvwxy/preview.jpg"),
    )

    counts, media = go(env, [first, second])

    # both photos stay failed; the second's preview isn't fetched
    assert counts == (0, 0, 0, 0, 2)
    assert (7001, "r/rs/rst/rstuvwxy/preview.jpg") not in env.fetched
    assert media[0].download_succeeded is False
    assert media[0].filename == "22222222-IMG-0002"
