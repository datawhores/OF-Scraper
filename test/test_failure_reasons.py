"""The end-of-run summary says why files failed.

Given/When/Then:
1. Given OnlyFans refuses the request for a video's DRM key, when the item is
   downloaded and the run ends, then the summary says the key was refused, with
   the status, not only that a file failed.
2. Given files fail for different reasons, then the summary counts each reason
   once, most common first, and an unrecognised one points to the log.
3. Given protected videos were skipped because no DRM keys are set up, then the
   summary says so.
4. Given nothing failed, then there is no such part.
"""

import asyncio
import errno
import logging
from contextlib import asynccontextmanager
from types import SimpleNamespace

import aiohttp
import pytest
from yarl import URL

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.commands.scraper.actions.download.run as run_mod
import ofscraper.commands.scraper.actions.download.utils.keyhelpers as keyhelpers
import ofscraper.commands.scraper.actions.utils.globals as common_globals
import ofscraper.managers.manager as manager
from ofscraper.commands.scraper.actions.download.managers.downloadmanager import ErrorReply
from ofscraper.managers.stats import StatsManager
from ofscraper.managers.utils.state import EActivity

DOWNLOAD = EActivity.ScrapeActivity.DOWNLOAD


class Log(logging.LoggerAdapter):
    def traceback_(self, *a, **k):
        pass


def refused(status, url="https://onlyfans.com/api2/v2/users/media/1/drm/post/2?type=widevine"):
    info = aiohttp.RequestInfo(URL(url), "POST", {}, URL(url))
    return aiohttp.ClientResponseError(info, (), status=status, message="no")


def error_reply(status):
    error = ErrorReply(f"the server answered {status}, not downloaded")
    error.reply_status = status
    return error


@pytest.fixture
def download(monkeypatch):
    """Runs run.download for one protected video whose downloader does ``work``."""
    common_globals.set_up_contexvars()
    monkeypatch.setattr(common_globals, "log", Log(logging.getLogger("t"), {}), raising=False)
    monkeypatch.setattr(run_mod.fansly_video, "uses_stream", lambda ele: False)

    monkeypatch.setattr(run_mod, "get_medialog", lambda ele: "Media")

    async def fresh(ele):
        return None

    monkeypatch.setattr(run_mod, "fresh_before_download", fresh)

    def run(work):
        ele = SimpleNamespace(
            id=1, url=None, mpd="https://cdn3.onlyfans.com/x.mpd", mediatype="Videos", size=0,
            download_attempted=True, download_succeeded=False, download_stopped=False,
            username="alice", model_id=2, postid=3, responsetype="Timeline",
        )

        class Alt:
            async def alt_download(self, c, ele, username, model_id):
                return await work(ele)

        monkeypatch.setattr(run_mod, "AltDownloadManager", Alt)
        media_type, _ = asyncio.run(run_mod.download(None, ele, 2, "alice"))
        if media_type == "forced_skipped":
            ele.download_attempted, ele.download_succeeded = False, None
        return ele

    return run


def summary(caplog, *media):
    stats = StatsManager()
    stats.update_stats("alice", DOWNLOAD, list(media))
    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        stats.print_global_summary()
    return "\n".join(r.getMessage() for r in caplog.records)


def test_a_refused_drm_key_is_named(download, monkeypatch, caplog):
    @asynccontextmanager
    async def requests_async(**kwargs):
        raise refused(403)
        yield

    @asynccontextmanager
    async def session():
        yield SimpleNamespace(requests_async=requests_async)

    cdm = SimpleNamespace(open=lambda: b"1", get_license_challenge=lambda *a: b"c")
    monkeypatch.setattr(keyhelpers, "PSSH", lambda pssh: pssh)
    monkeypatch.setattr(keyhelpers, "load_device", lambda *a: None)
    monkeypatch.setattr(keyhelpers, "Cdm", SimpleNamespace(from_device=lambda d: cdm))
    monkeypatch.setattr(keyhelpers, "get_cmd_download_req_retries", lambda: 1)
    monkeypatch.setattr(keyhelpers, "log", Log(logging.getLogger("t"), {}))
    monkeypatch.setattr(
        keyhelpers.settings, "get_settings",
        lambda: SimpleNamespace(private_key="p", client_id="c"),
    )
    monkeypatch.setattr(
        manager, "Manager",
        SimpleNamespace(session=SimpleNamespace(get_cdm_session_manual=session)),
    )

    async def work(ele):
        await keyhelpers.key_helper_manual(None, "pssh", "https://onlyfans.com/lic", 1)

    text = summary(caplog, download(work))
    assert "Why files failed:" in text
    assert "1: OnlyFans refused the request for the DRM key (403)" in text


def failing(error):
    async def work(ele):
        raise error

    return work


@pytest.mark.parametrize("error, expected", [
    (refused(403, "https://cdn2.onlyfans.com/f.mp4"), "refused the download (403)"),
    (refused(404, "https://cdn2.onlyfans.com/f.mp4"), "no longer there (404)"),
    (refused(429, "https://cdn2.onlyfans.com/f.mp4"), "too many requests (429)"),
    (refused(502, "https://cdn2.onlyfans.com/f.mp4"), "had an error (502)"),
    (aiohttp.ServerDisconnectedError(), "connection"),
    (asyncio.TimeoutError(), "connection"),
    (OSError(errno.ENOSPC, "No space left on device"), "disk is full"),
    (PermissionError(errno.EACCES, "Permission denied"), "be written"),
    (error_reply(404), "no longer there (404)"),
    (ValueError("anything else"), "another reason: see the log"),
])
def test_each_failure_gets_a_plain_reason(download, caplog, error, expected):
    assert expected in summary(caplog, download(failing(error)))


def test_reasons_are_counted_most_common_first(download, caplog):
    gone = lambda: download(failing(refused(404)))  # noqa: E731
    text = summary(caplog, download(failing(ValueError("x"))), gone(), gone())
    assert text.index("2: the file is no longer there (404)") < text.index("1: another reason")


def test_the_reason_never_holds_the_errors_own_text(download, caplog):
    error = ValueError("https://cdn2.onlyfans.com/f.mp4?Signature=secret")
    assert "secret" not in summary(caplog, download(failing(error)))


def test_videos_skipped_for_missing_keys_are_explained(download, caplog):
    async def work(ele):
        ele.download_reason = "CDM keys not found"
        return "forced_skipped", 0

    text = summary(caplog, download(work))
    assert "1 protected video skipped: no DRM keys are set up" in text
    assert "Why files failed:" not in text


def test_nothing_failed_nothing_said(caplog):
    saved = SimpleNamespace(
        mediatype="Videos", size=5, download_attempted=True, download_succeeded=True,
        download_stopped=False,
    )
    text = summary(caplog, saved)
    assert "TOTAL ITEMS: 1" in text
    assert "Why files failed" not in text and "protected video" not in text
