import asyncio
from types import SimpleNamespace

import pytest

import ofscraper.data.api.common.dated_posts as dated_posts


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(dated_posts, "trace_log_raw", lambda *a, **k: None)


def run(rows, cache_disabled=False, monkeypatch=None):
    monkeypatch.setattr(
        dated_posts.settings,
        "get_settings",
        lambda: SimpleNamespace(api_cached_disabled=cache_disabled),
    )
    area_mod = SimpleNamespace(
        AREA=SimpleNamespace(api="Timeline", cache_trace="Timeline Cache")
    )

    async def db_function(model_id, username):
        return rows

    return asyncio.run(
        dated_posts.get_old_posts(area_mod, db_function, 1, "a_creator")
    )


def test_dedupes_by_post_id_and_drops_none(monkeypatch):
    rows = [{"post_id": 1}, None, {"post_id": 1}, {"post_id": 2}]
    assert run(rows, monkeypatch=monkeypatch) == [{"post_id": 1}, {"post_id": 2}]


def test_cache_disabled_skips_db(monkeypatch):
    assert run([{"post_id": 1}], cache_disabled=True, monkeypatch=monkeypatch) == []
