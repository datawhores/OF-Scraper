"""A download job task with id 0 is removed like any other (rich ids start at 0)."""

import asyncio

from rich.progress import Progress

import ofscraper.commands.scraper.actions.download.managers.downloadmanager as dm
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
