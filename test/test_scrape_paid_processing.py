"""--scrape-paid hands each creator's purchases to the download or the metadata
update, one creator at a time, and a stop ends the run."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest

import ofscraper.data.posts.scrape_paid as scrape_paid
from ofscraper.commands.scraper.actions.download import stop
from ofscraper.managers.model import ModelManager
from ofscraper.managers.stats import StatsManager

PURCHASES = {
    "1": {"model_id": "1", "username": "a_creator", "posts": ["post a"], "medias": ["media a"]},
    "2": {"model_id": "2", "username": "b_creator", "posts": ["post b"], "medias": ["media b"]},
}


@pytest.fixture
def paid(monkeypatch, patch_settings):
    """Everything around the loop is a stand-in; ``steps`` is what it did, in order."""
    steps = []
    models = create_autospec(ModelManager, instance=True, spec_set=True)
    stats = create_autospec(StatsManager, instance=True, spec_set=True)
    # @run makes these plain functions that return an awaitable
    models.sync_models = AsyncMock(
        spec_set=ModelManager.sync_models, side_effect=lambda **k: steps.append(("sync", k))
    )
    models.add_models = AsyncMock(
        spec_set=ModelManager.add_models,
        side_effect=lambda name, activity: steps.append(("add", name, activity)),
    )
    models.clear_paid_queues.side_effect = lambda: steps.append(("clear queues",))
    stats.clear_paid_stats.side_effect = lambda: steps.append(("clear stats",))
    models.mark_as_processed.side_effect = lambda name, activity: steps.append(("done", name, activity))
    stats.update_and_print_stats.side_effect = lambda name, activity, media: steps.append(
        ("stats", name, activity, media)
    )

    async def process_all_paid():
        return dict(state.purchases)

    async def download(username, model_id, medias, posts):
        steps.append(("download", username, model_id, medias, posts))
        if state.stop_during == username:
            stop.request()

    async def update_metadata(username, model_id, medias):
        steps.append(("metadata", username, model_id, medias))

    state = SimpleNamespace(
        steps=steps, purchases=PURCHASES, stop_during=None, settings=patch_settings
    )
    monkeypatch.setattr(
        scrape_paid,
        "manager",
        SimpleNamespace(Manager=SimpleNamespace(current_model_manager=models, stats_manager=stats)),
    )
    monkeypatch.setattr(scrape_paid.sites, "supports_scrape_paid", lambda: True)
    monkeypatch.setattr(scrape_paid.OF, "process_all_paid", process_all_paid)
    monkeypatch.setattr(scrape_paid.download, "download_process", download)
    monkeypatch.setattr(scrape_paid.metadata, "metadata_process", update_metadata)
    monkeypatch.setattr(
        scrape_paid,
        "after_download_action_script",
        lambda name, medias, posts: steps.append(("script", name, medias, posts)),
    )
    stop.clear()
    yield state
    stop.clear()


START = [("sync", {"all_main_models": True}), ("clear queues",), ("clear stats",)]


def test_each_creators_purchases_are_downloaded_in_turn(paid, caplog):
    paid.settings(command="OF-Scraper")
    with caplog.at_level(logging.WARNING, logger="shared"):
        scrape_paid.scrape_paid_all()

    activity = "scrape_paid_download"
    assert paid.steps == START + [
        step
        for name, model_id, media, post in (
            ("a_creator", "1", ["media a"], ["post a"]),
            ("b_creator", "2", ["media b"], ["post b"]),
        )
        for step in (
            ("add", name, activity),
            ("download", name, model_id, media, post),
            ("stats", name, activity, media),
            ("done", name, activity),
            ("script", name, media, post),
        )
    ]
    progress = [r.getMessage() for r in caplog.records if "Progress" in r.getMessage()]
    assert [line.split("] ")[1] for line in progress] == [
        "Downloading Progress: 1/2 models",
        "Downloading Progress: 2/2 models",
    ]


def test_metadata_mode_updates_records_and_downloads_nothing(paid, caplog):
    paid.settings(command="metadata")
    paid.purchases = {"1": PURCHASES["1"]}
    with caplog.at_level(logging.WARNING, logger="shared"):
        scrape_paid.scrape_paid_all()

    activity = "scrape_paid_metadata"
    assert paid.steps == START + [
        ("add", "a_creator", activity),
        ("metadata", "a_creator", "1", ["media a"]),
        ("stats", "a_creator", activity, ["media a"]),
        ("done", "a_creator", activity),
        ("script", "a_creator", ["media a"], ["post a"]),
    ]
    assert "Metadata Update Progress: 1/1 models" in caplog.text


def test_a_stop_leaves_the_creator_unfinished_and_skips_the_rest(paid):
    paid.settings(command="OF-Scraper")
    paid.stop_during = "a_creator"

    async def run():
        await scrape_paid.scrape_paid_all()

    # asyncio.run also closes the page generators the stop cut short
    with pytest.raises(stop.DownloadsStopped):
        asyncio.run(run())

    # what did download is still counted
    assert [step[:2] for step in paid.steps[len(START):]] == [
        ("add", "a_creator"),
        ("download", "a_creator"),
        ("stats", "a_creator"),
    ]


def test_no_purchases_does_nothing(paid):
    paid.settings(command="OF-Scraper")
    paid.purchases = {}
    scrape_paid.scrape_paid_all()
    assert paid.steps == START
