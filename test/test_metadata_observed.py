"""Metadata filters must not turn observed items into missing files."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import ofscraper.commands.metadata.metadata as metadata
from ofscraper.data.api.common import incomplete
from ofscraper.main.close import exit_status

MODEL_ID = 3


@pytest.fixture
def run(monkeypatch):
    monkeypatch.setattr(incomplete, "_stopped_early", set())
    monkeypatch.setattr(exit_status, "_status", exit_status.OK)
    monkeypatch.setattr(metadata.operations, "table_init_create", AsyncMock())
    monkeypatch.setattr(metadata, "metadata_process", AsyncMock())
    monkeypatch.setattr(metadata.manager, "Manager", Mock())
    monkeypatch.setattr(metadata.progress_updater.activity, "update_task", Mock())

    def go(targeted=False, scanned=("Timeline",)):
        visible = SimpleNamespace(id=1, post_id=2)
        collection = SimpleNamespace(
            all_media=[visible], get_media_for_metadata=lambda: [], scanned_areas=set(scanned),
        )
        args = SimpleNamespace(mark_stray=True, post_id=[2] if targeted else [])
        monkeypatch.setattr(metadata.settings, "get_settings", lambda: args)
        manager = metadata.MetadataCommandManager()
        mark = AsyncMock()
        monkeypatch.setattr(manager, "_metadata_stray_media", mark)
        asyncio.run(manager._execute_metadata_action_on_user(
            SimpleNamespace(name="a creator", id=MODEL_ID), collection
        ))
        if mark.await_count:
            assert mark.await_args.args[2] == [visible]
        return mark

    return go


def test_marking_uses_observed_items_before_filters(run):
    mark = run()
    assert mark.await_count == 1
    assert mark.await_args.kwargs["areas"] == {"Timeline"}


def test_a_targeted_run_marks_nothing(run):
    assert run(targeted=True).await_count == 0


def test_an_area_that_stopped_early_is_left_out(run):
    incomplete.mark_incomplete(MODEL_ID, "Timeline", "HTTP 500")
    assert run(scanned=("Timeline", "Messages")).await_args.kwargs["areas"] == {"Messages"}
    assert run(scanned=("Timeline",)).await_count == 0


def test_another_creators_failure_does_not_stop_marking(run):
    incomplete.mark_incomplete(MODEL_ID + 1, "Timeline", "HTTP 500")
    exit_status.record(exit_status.PARTIAL)
    assert run().await_args.kwargs["areas"] == {"Timeline"}


def test_a_new_scan_of_the_area_clears_the_early_stop(run):
    incomplete.mark_incomplete(MODEL_ID, "Timeline", "HTTP 500")
    incomplete.start_scan(MODEL_ID, "Timeline", 0)
    assert run().await_args.kwargs["areas"] == {"Timeline"}


def test_timeline_strict_marks_nothing(run, monkeypatch):
    mark = AsyncMock()
    manager = metadata.MetadataCommandManager()
    monkeypatch.setattr(manager, "_metadata_stray_media", mark)
    monkeypatch.setattr(
        metadata.settings,
        "get_settings",
        lambda: SimpleNamespace(mark_stray=True, post_id=[], timeline_strict=True),
    )
    collection = SimpleNamespace(
        all_media=[], get_media_for_metadata=lambda: [], scanned_areas={"Timeline"}
    )
    asyncio.run(manager._execute_metadata_action_on_user(
        SimpleNamespace(name="a creator", id=MODEL_ID), collection
    ))
    assert mark.await_count == 0


def test_marking_scans_each_area_from_the_start(monkeypatch):
    import ofscraper.data.api.common.after as after

    monkeypatch.setattr(
        after.settings,
        "get_settings",
        lambda: SimpleNamespace(after=None, mark_stray=True, incremental_downloads=True),
    )
    monkeypatch.setattr(after, "read_full_after_scan_check", lambda *a: False)
    assert after.get_after_pre_checks(MODEL_ID, "Timeline") == 0
