"""Metadata mode: the download's cached reply headers are found, the reply
body isn't read to learn its content type, DRM media need no request, update
mode records a
filename (not a path), and metadata_paid_all puts the arguments back."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

import ofscraper.commands.metadata.manager as metadata_manager
import ofscraper.commands.metadata.metadata as metadata_command
import ofscraper.utils.settings as settings
from ofscraper.commands.scraper.actions.download.managers.main_download import (
    MainDownloadManager,
)

ELE = SimpleNamespace(
    id=11, username="creator_a", content_type="video", url="https://cdn2.onlyfans.com/f.mp4", mpd=None
)


@pytest.fixture
def placeholders(monkeypatch):
    made = []

    def fake(ele, ext=None):
        made.append(ext)
        return SimpleNamespace(ext=ext)

    monkeypatch.setattr(metadata_manager.placeholder, "Placeholders", fake)
    monkeypatch.setattr(metadata_manager.fansly_video, "uses_stream", lambda ele: False)
    return made


def test_the_download_managers_cached_headers_are_used(monkeypatch, placeholders):
    key = MainDownloadManager._cache_key(ELE)
    monkeypatch.setattr(
        metadata_manager.cache,
        "get",
        lambda k: {"content-type": "video/mp4"} if k == key else None,
    )

    async def no_request(c, ele):
        raise AssertionError("asked the server although the headers were cached")

    mgr = metadata_manager.MetaDataManager()
    monkeypatch.setattr(mgr, "_metadata_helper", no_request)
    asyncio.run(mgr._placeholderObjHelper(None, ELE))
    assert placeholders == ["mp4"]


class _Reply:
    headers = {"content-type": "video/mp4"}

    def iter_chunked(self, size):
        raise AssertionError("read the body only for its content type")


class _Client:
    @asynccontextmanager
    async def requests_async(self, **kwargs):
        yield _Reply()


def test_the_body_is_not_read_for_the_content_type(monkeypatch, placeholders):
    monkeypatch.setattr(metadata_manager.common_globals, "log", SimpleNamespace(debug=lambda *a: None), raising=False)
    monkeypatch.setattr(metadata_manager.common_globals, "attempt", SimpleNamespace(get=lambda: 0, set=lambda v: None), raising=False)
    monkeypatch.setattr(metadata_manager, "get_download_retries", lambda: 1)
    monkeypatch.setattr(metadata_manager, "get_medialog", lambda ele: "")
    asyncio.run(metadata_manager.MetaDataManager()._metadata_helper(_Client(), ELE))
    assert placeholders == ["mp4"]


def test_drm_media_are_mp4_without_requesting_the_manifest(monkeypatch, placeholders):
    drm = SimpleNamespace(**{**vars(ELE), "url": None, "mpd": "https://cdn3.onlyfans.com/m.mpd"})

    class NoRequests:
        def requests_async(self, **kwargs):
            raise AssertionError("requested the manifest")

    asyncio.run(metadata_manager.MetaDataManager()._metadata_helper(NoRequests(), drm))
    assert placeholders == ["mp4"]


def test_metadata_paid_all_restores_the_arguments_when_it_fails(monkeypatch):
    state = {"args": SimpleNamespace(metadata=None, scrape_paid="check")}

    def get_args(copy=False):
        return SimpleNamespace(**vars(state["args"])) if copy else state["args"]

    monkeypatch.setattr(settings, "get_args", get_args)
    monkeypatch.setattr(settings, "update_args", lambda args: state.update(args=args))

    async def fails():
        raise RuntimeError("scan failed")

    monkeypatch.setattr(metadata_command.scrape_paid, "scrape_paid_all", fails)
    with pytest.raises(RuntimeError):
        metadata_command.MetadataCommandManager.metadata_paid_all(
            SimpleNamespace(_force_change_metadata=lambda: metadata_command.MetadataCommandManager._force_change_metadata(None))
        )
    assert state["args"].metadata is None


def test_metadata_process_dicts_cancels_siblings_before_closing_session(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import ofscraper.commands.scraper.actions.utils.globals as common_globals

    events = []

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            events.append("session_closed")

    class FakeLive:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    ctx = common_globals.current()
    monkeypatch.setattr(ctx, "thread", ctx.thread)
    monkeypatch.setattr(
        metadata_command.progress_utils, "setup_live", lambda *_a, **_k: FakeLive()
    )
    monkeypatch.setattr(
        metadata_command.progress_updater.metadata,
        "add_overall_task",
        lambda *_a, **_k: 1,
    )
    monkeypatch.setattr(
        metadata_command.progress_updater.metadata,
        "remove_overall_task",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(metadata_command, "get_max_workers", lambda: 2)
    monkeypatch.setattr(metadata_command, "setDirectoriesDate", lambda: None)
    monkeypatch.setattr(metadata_command.cache, "close", lambda: None)
    monkeypatch.setattr(
        metadata_command.manager,
        "Manager",
        SimpleNamespace(
            session=SimpleNamespace(get_metadata_session=lambda: FakeSession())
        ),
    )

    def fake_init():
        ctx.thread = ThreadPoolExecutor(max_workers=1)

    monkeypatch.setattr(common_globals, "mainProcessVariableInit", fake_init)

    started = 0

    async def fake_consumer(aws, task1, medialist, lock):
        nonlocal started
        started += 1
        if started == 1:
            await asyncio.sleep(0.01)
            raise RuntimeError("boom")
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            events.append("sibling_cancelled")
            raise

    monkeypatch.setattr(metadata_command, "consumer", fake_consumer)

    async def invoke():
        await metadata_command.process_dicts("a_creator", 1, [SimpleNamespace(id=1)])

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(invoke())

    assert events == ["sibling_cancelled", "session_closed"]
