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


def test_update_mode_records_the_filename_not_the_path(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "get_settings", lambda: SimpleNamespace(metadata="update"))
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "old"
    folder.mkdir()
    (folder / "clip.mp4").write_bytes(b"x")
    planned = SimpleNamespace(
        trunicated_filepath=tmp_path / "missing" / "new.mp4", trunicated_filename="new.mp4"
    )
    prev = {"directory": str(folder), "filename": "clip.mp4"}
    assert metadata_manager.MetaDataManager()._metadata_file_helper(planned, prev) == "clip.mp4"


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
