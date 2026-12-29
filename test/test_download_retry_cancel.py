"""Cancelling a download must stop it, not start another attempt.

download_retry, the downloaders' retry loop, retried every exception except
KeyboardInterrupt and the out-of-space message. tenacity's attempt swallows
asyncio.CancelledError, so a Ctrl+C (or a cancelled task) during a transfer
started the download again (same cause as #155).
"""

import asyncio

from tenacity import stop_after_attempt, wait_none

from ofscraper.commands.scraper.actions.download.utils.retries import download_retry


def test_cancel_during_a_download_attempt_stops_it():
    attempts = []

    async def download():
        # the default retry condition is what's under test
        async for attempt in download_retry(stop=stop_after_attempt(3), wait=wait_none()):
            with attempt:
                attempts.append(1)
                await asyncio.sleep(10)

    async def run():
        task = asyncio.create_task(download())
        await asyncio.sleep(0.1)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=3)
        stopped = task in done and task.cancelled()
        count = len(attempts)
        while not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=1)
        return stopped, count

    stopped, count = asyncio.run(run())
    assert stopped, f"the cancel was swallowed; {count} attempts were started"
    assert count == 1


def test_a_failed_download_attempt_is_still_retried():
    attempts = []

    async def download():
        async for attempt in download_retry(stop=stop_after_attempt(3), wait=wait_none()):
            with attempt:
                attempts.append(1)
                if len(attempts) < 3:
                    raise OSError("connection reset")

    asyncio.run(download())
    assert len(attempts) == 3


# ----------------------------------------------------------------------
# From test_download_job_task_id_0.py and test_progress_task_id_0.py
# ----------------------------------------------------------------------

from contextlib import asynccontextmanager

import pytest
from rich.progress import Progress

import ofscraper.commands.scraper.actions.download.managers.downloadmanager as dm
import ofscraper.data.api.highlights as highlights
import ofscraper.data.api.subscriptions.lists as lists
import ofscraper.utils.live.updater as progress_updater


def test_first_download_job_task_is_removed(monkeypatch):
    job = Progress()
    monkeypatch.setattr(progress_updater.download, "job", job)
    task = job.add_task("first")
    assert task == 0

    asyncio.run(dm.DownloadManager()._remove_download_job_task(task, None))

    assert job.tasks == []


def test_no_task_is_a_no_op(monkeypatch):
    job = Progress()
    monkeypatch.setattr(progress_updater.download, "job", job)
    job.add_task("other")

    asyncio.run(dm.DownloadManager()._remove_download_job_task(None, None))

    assert [t.id for t in job.tasks] == [0]


class _ProgressResponse:
    status = 200

    def __init__(self, data):
        self._data = data

    async def json_(self):
        return self._data


class _ProgressClient:
    def __init__(self, data):
        self.data = data

    @asynccontextmanager
    async def requests_async(self, url):
        yield _ProgressResponse(self.data)


@pytest.fixture
def removed(monkeypatch):
    seen = []
    for manager in (progress_updater.api, progress_updater.userlist):
        monkeypatch.setattr(manager, "add_job_task", lambda *a, **k: 0, raising=False)
        monkeypatch.setattr(manager, "remove_job_task", seen.append, raising=False)
    return seen


def _drain(gen):
    async def run():
        return [batch async for batch in gen]

    return asyncio.run(run())


@pytest.mark.parametrize(
    "scan,data",
    [
        (lambda c: highlights.scrape_stories(c, 1), [{"id": 1}]),
        (lambda c: highlights.scrape_highlights_from_list(c, 1), {"stories": []}),
        (lambda c: lists.scrape_for_list(c), {"list": [], "hasMore": False}),
        (
            lambda c: lists.scrape_list_members(c, {"id": 1, "name": "list1"}),
            {"list": [], "hasMore": False},
        ),
    ],
    ids=["stories", "highlight-stories", "user-lists", "list-members"],
)
def test_task_with_id_0_is_removed(removed, scan, data):
    _drain(scan(_ProgressClient(data)))
    assert removed == [0]
