"""Opt-in OnlyFans media-only list scans (/posts/medias and /chats/{id}/media/) (#1254)."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import arrow
import pytest

import ofscraper.data.api.archive as archive
import ofscraper.data.api.common.cache.write as cache_write
import ofscraper.data.api.common.incomplete as incomplete
import ofscraper.data.api.common.media_only as media_only
import ofscraper.data.api.messages as messages
import ofscraper.data.api.timeline as timeline
import ofscraper.utils.of_env.of_env as of_env


class _FakeCache:
    def __init__(self):
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value, **kwargs):
        self.values[key] = value


@pytest.fixture(autouse=True)
def fake_cache(monkeypatch):
    store = _FakeCache()
    monkeypatch.setattr(media_only, "cache", store)
    monkeypatch.setattr(incomplete, "cache", store)
    monkeypatch.setattr(cache_write, "cache", store)
    media_only._full_scans.clear()
    incomplete._scans.clear()
    yield store
    media_only._full_scans.clear()
    incomplete._scans.clear()


@pytest.fixture
def env_flag(monkeypatch):
    state = {"MEDIA_ONLY_SCAN": False}
    real = of_env.getattr
    monkeypatch.setattr(
        of_env,
        "getattr",
        lambda key, default=None: state.get(key, real(key, default)),
    )
    return state


def test_media_only_enabled_requires_opt_in_and_no_text_saving(env_flag, patch_settings):
    patch_settings(text=False, text_only=False)
    assert media_only.enabled() is False

    env_flag["MEDIA_ONLY_SCAN"] = True
    assert media_only.enabled() is True

    patch_settings(text=True, text_only=False)
    assert media_only.enabled() is False

    patch_settings(text=False, text_only=True)
    assert media_only.enabled() is False


def _post(post_id, ts):
    return {
        "id": post_id,
        "responseType": "post",
        "postedAt": arrow.get(ts).isoformat(),
        "postedAtPrecise": f"{ts:.6f}",
        "isOpened": True,
        "media": [{"id": post_id * 10, "type": "photo", "canView": True, "files": {}, "videoSources": {}, "duration": 0, "createdAt": None}],
    }


def _message(msg_id, ts):
    return {
        "id": msg_id,
        "responseType": "message",
        "createdAt": arrow.get(ts).isoformat(),
        "text": "",
        "price": 0,
        "isOpened": True,
        "isFromQueue": False,
        "fromUser": {"id": 42},
        "media": [{"id": msg_id * 10, "type": "photo", "canView": True, "files": {}, "videoSources": {}, "duration": 0, "createdAt": None}],
    }


def test_timeline_uses_posts_medias_skips_ghosts_and_stops_at_chunk_end(
    env_flag, patch_settings, monkeypatch
):
    env_flag["MEDIA_ONLY_SCAN"] = True
    patch_settings(text=False, text_only=False, before=None)

    urls = []
    deleted_calls = []

    async def record_deleted(**kwargs):
        deleted_calls.append(kwargs)

    monkeypatch.setattr(timeline, "mark_post_as_deleted", record_deleted)

    pages = [
        {"list": [_post(10, 1000.0), _post(20, 2000.0)], "hasMore": True},
        {"list": [_post(30, 3000.0)], "hasMore": True},
        {"list": [_post(40, 4000.0)], "hasMore": False},
    ]

    @asynccontextmanager
    async def respond(url=None, **kwargs):
        urls.append(url)
        payload = pages.pop(0)

        async def body():
            return payload

        yield SimpleNamespace(status=200, json_=body)

    # Cached chunk includes a text-only post (id=15 at ts=1500.0) that is absent
    # from /posts/medias, plus the chunk's tail at ts=3000.0.
    required_posts = [
        {"post_id": 15, "timestamp": 1500.0},
        {"post_id": 30, "timestamp": 3000.0},
    ]

    async def go():
        batches = []
        async for batch in timeline.scrape_timeline_posts(
            SimpleNamespace(requests_async=respond),
            model_id=99,
            username="a_creator",
            required_posts=required_posts,
            is_last_chunk=False,
        ):
            batches.extend(batch)
        return batches

    got = asyncio.run(go())
    assert [p["id"] for p in got] == [10, 20, 30]
    assert len(urls) == 2
    assert "/users/99/posts/medias?" in urls[0]
    assert "/users/99/posts/medias?" in urls[1]
    assert "afterPublishTime=2000.0" in urls[1]
    # Saved text-only post 15 must NOT be flagged as deleted
    assert deleted_calls == []


def test_timeline_falls_back_to_full_posts_when_text_enabled_and_archive_unchanged(
    env_flag, patch_settings
):
    env_flag["MEDIA_ONLY_SCAN"] = True
    patch_settings(text=True, text_only=False, before=None)

    urls = []

    @asynccontextmanager
    async def respond(url=None, **kwargs):
        urls.append(url)

        async def body():
            return {"list": [_post(1, 1000.0)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    async def go():
        async for _ in timeline.scrape_timeline_posts(
            SimpleNamespace(requests_async=respond), model_id=99, username="a_creator"
        ):
            pass
        patch_settings(text=False, text_only=False, before=None)
        async for _ in archive.scrape_archived_posts(
            SimpleNamespace(requests_async=respond), model_id=99, username="a_creator"
        ):
            pass

    asyncio.run(go())
    assert "/users/99/posts?" in urls[0]
    assert "/posts/medias" not in urls[0]
    assert "/users/99/posts/archived?" in urls[1]


def test_messages_media_only_pages_by_next_last_id_filters_bounds_and_skips_ghosts(
    env_flag, patch_settings, monkeypatch
):
    env_flag["MEDIA_ONLY_SCAN"] = True
    patch_settings(text=False, text_only=False, before=arrow.get(3500.0), post_id=None)

    urls = []
    deleted_calls = []

    async def record_deleted(**kwargs):
        deleted_calls.append(kwargs)

    monkeypatch.setattr(messages, "mark_message_as_deleted", record_deleted)
    monkeypatch.setattr(
        messages,
        "get_split_array",
        lambda *a, **k: pytest.fail("media-only message scan must not chunk by DB message IDs"),
    )
    monkeypatch.setattr(messages, "get_after", lambda *a, **k: asyncio.sleep(0, 1500.0))
    monkeypatch.setattr(messages, "update_check", lambda *a, **k: None)
    monkeypatch.setattr(incomplete, "start_scan", lambda m, api, after: after)
    monkeypatch.setattr(incomplete, "save_scan", lambda *a, **k: None)

    pages = [
        # Page 1: msg 400 is above `before` (3500), msg 300 is in range;
        # nextLastId is an opaque cursor different from msg id 300.
        {
            "list": [_message(400, 4000.0), _message(300, 3000.0)],
            "hasMore": True,
            "nextLastId": "opaque-cursor-1",
        },
        # Page 2: msg 200 is in range, msg 100 is below `after` (1500) -> stop!
        {
            "list": [_message(200, 2000.0), _message(100, 1000.0)],
            "hasMore": True,
            "nextLastId": "opaque-cursor-2",
        },
    ]

    @asynccontextmanager
    async def respond(url=None, **kwargs):
        urls.append(url)
        payload = pages.pop(0)

        async def body():
            return payload

        yield SimpleNamespace(status=200, json_=body)

    async def go():
        return await messages.get_messages(
            model_id=77, username="a_creator", c=SimpleNamespace(requests_async=respond)
        )

    got = asyncio.run(go())
    assert [m["id"] for m in got] == [300, 200]
    assert len(urls) == 2
    assert "/chats/77/media/?" in urls[0] and "last_id=" not in urls[0]
    assert "/chats/77/media/?" in urls[1] and "last_id=opaque-cursor-1" in urls[1]
    assert deleted_calls == []


def test_messages_media_only_marks_incomplete_when_next_last_id_missing(
    env_flag, patch_settings, monkeypatch
):
    env_flag["MEDIA_ONLY_SCAN"] = True
    patch_settings(text=False, text_only=False, before=None)

    marked = []
    monkeypatch.setattr(
        incomplete, "mark_incomplete", lambda m, api, reason: marked.append((m, api, reason))
    )

    @asynccontextmanager
    async def respond(url=None, **kwargs):
        async def body():
            return {"list": [_message(10, 2000.0)], "hasMore": True, "nextLastId": None}

        yield SimpleNamespace(status=200, json_=body)

    async def go():
        out = []
        async for batch in messages.scrape_messages(
            SimpleNamespace(requests_async=respond),
            model_id=77,
            username="a_creator",
            is_last_chunk=True,
            after=0,
            media_only=True,
        ):
            out.extend(batch)
        return out

    got = asyncio.run(go())
    assert [m["id"] for m in got] == [10]
    assert marked == [(77, "Messages", "page cursor did not advance")]


def test_timeline_media_only_middle_chunk_keeps_posts_sharing_chunk_end_ts(
    env_flag, patch_settings, monkeypatch
):
    """Posts sharing a chunk's end timestamp are not dropped by a middle chunk."""
    env_flag["MEDIA_ONLY_SCAN"] = True
    patch_settings(
        text=False,
        text_only=False,
        before=None,
        api_cached_disabled=False,
        command=None,
    )

    # 3 chunks of size 2: [1@1000, 2@2000], [3@2000, 4@3000], [5@3000, 6@4000]
    # Post 2 (chunk 0 tail) and Post 3 (middle chunk 1 head) share ts=2000.0;
    # Post 4 (middle chunk 1 tail) and Post 5 (final chunk 2 head) share ts=3000.0.
    cached = [
        {"post_id": 1, "created_at": 1000.0},
        {"post_id": 2, "created_at": 2000.0},
        {"post_id": 3, "created_at": 2000.0},
        {"post_id": 4, "created_at": 3000.0},
        {"post_id": 5, "created_at": 3000.0},
        {"post_id": 6, "created_at": 4000.0},
    ]
    live_posts = [
        _post(1, 1000.0),
        _post(2, 2000.0),
        _post(3, 2000.0),
        _post(4, 3000.0),
        _post(5, 3000.0),
        _post(6, 4000.0),
    ]

    async def fake_cache_rows(**kwargs):
        return cached

    monkeypatch.setattr(timeline, "get_timeline_posts_info", fake_cache_rows)
    monkeypatch.setattr(timeline, "get_min_posts_batch", lambda total, api: 2)
    monkeypatch.setattr(
        timeline.progress_utils,
        "api",
        SimpleNamespace(
            add_overall_task=lambda *a, **k: 1,
            update_overall_task=lambda *a, **k: None,
            remove_overall_task=lambda *a, **k: None,
        ),
    )

    urls = []

    @asynccontextmanager
    async def respond(url=None, **kwargs):
        urls.append(url)
        start = parse_qs(urlsplit(url).query).get("afterPublishTime", [None])[0]
        # Strict > mirrors OnlyFans' afterPublishTime pagination.
        newer = [
            p
            for p in live_posts
            if start is None or float(p["postedAtPrecise"]) > float(start)
        ]
        page = newer[:2]

        async def body():
            return {"list": page, "hasMore": len(newer) > 2}

        yield SimpleNamespace(status=200, json_=body)

    async def go():
        split = await timeline.get_split_array(99, "a_creator", after=1000.0)
        assert len(split) == 3
        tasks = timeline.get_tasks(
            split, SimpleNamespace(requests_async=respond), 99, "a_creator", after=1000.0
        )
        return await timeline.process_tasks(tasks)

    got = asyncio.run(go())
    assert sorted(p["id"] for p in got) == [1, 2, 3, 4, 5, 6]
    assert all("/users/99/posts/medias?" in u for u in urls)


@pytest.mark.parametrize(
    "command", ["post_check", "msg_check", "paid_check", "story_check"]
)
def test_media_only_disabled_in_check_modes(env_flag, patch_settings, command):
    env_flag["MEDIA_ONLY_SCAN"] = True
    patch_settings(text=False, text_only=False, command=command)
    assert media_only.enabled() is False


def test_post_check_and_msg_check_fetch_full_endpoints_not_media_only(
    env_flag, patch_settings, monkeypatch
):
    """post_check and msg_check must use full endpoints so the 3-day check cache
    is never poisoned with media-only payloads."""
    env_flag["MEDIA_ONLY_SCAN"] = True

    urls = []

    @asynccontextmanager
    async def respond_posts(url=None, **kwargs):
        urls.append(url)

        async def body():
            return {"list": [_post(1, 1000.0)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    @asynccontextmanager
    async def respond_msgs(url=None, **kwargs):
        urls.append(url)

        async def body():
            return {"list": [_message(2, 2000.0)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    monkeypatch.setattr(timeline, "get_after", lambda *a, **k: asyncio.sleep(0, 1000.0))
    monkeypatch.setattr(timeline, "get_split_array", lambda *a, **k: asyncio.sleep(0, []))
    monkeypatch.setattr(timeline, "update_check", lambda *a, **k: None)
    monkeypatch.setattr(messages, "get_after", lambda *a, **k: asyncio.sleep(0, 1000.0))
    monkeypatch.setattr(
        messages, "get_split_array", lambda *a, **k: asyncio.sleep(0, ([], None))
    )
    monkeypatch.setattr(messages, "update_check", lambda *a, **k: None)

    async def run_checks():
        patch_settings(text=False, text_only=False, before=None, command="post_check")
        await timeline.get_timeline_posts(
            model_id=99, username="a_creator", c=SimpleNamespace(requests_async=respond_posts)
        )

        patch_settings(text=False, text_only=False, before=None, command="msg_check")
        await messages.get_messages(
            model_id=77, username="a_creator", c=SimpleNamespace(requests_async=respond_msgs)
        )

    asyncio.run(run_checks())

    assert "/users/99/posts?" in urls[0]
    assert "/posts/medias" not in urls[0]
    assert "/chats/77/messages?" in urls[1]
    assert "/chats/77/media/" not in urls[1]


def test_media_only_scrape_never_writes_check_cache(env_flag, patch_settings, monkeypatch):
    env_flag["MEDIA_ONLY_SCAN"] = True
    patch_settings(text=False, text_only=False, before=None, command=None)

    check_writes = []
    monkeypatch.setattr(
        timeline, "update_check", lambda *a, **k: check_writes.append(("timeline", a))
    )
    monkeypatch.setattr(
        messages, "update_check", lambda *a, **k: check_writes.append(("messages", a))
    )
    monkeypatch.setattr(timeline, "get_after", lambda *a, **k: asyncio.sleep(0, 0))
    monkeypatch.setattr(timeline, "get_split_array", lambda *a, **k: asyncio.sleep(0, []))
    monkeypatch.setattr(messages, "get_after", lambda *a, **k: asyncio.sleep(0, 0))

    @asynccontextmanager
    async def respond_post(url=None, **kwargs):
        async def body():
            return {"list": [_post(1, 1000.0)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    @asynccontextmanager
    async def respond_msg(url=None, **kwargs):
        async def body():
            return {"list": [_message(2, 2000.0)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    async def run_scrapes():
        await timeline.get_timeline_posts(
            model_id=99, username="a_creator", c=SimpleNamespace(requests_async=respond_post)
        )
        await messages.get_messages(
            model_id=77, username="a_creator", c=SimpleNamespace(requests_async=respond_msg)
        )

    asyncio.run(run_scrapes())
    assert check_writes == []


def test_text_run_after_media_only_scan_rescans_historical_timeline_and_clears_on_commit(
    env_flag, patch_settings, monkeypatch
):
    """Running --text after an earlier OFSC_MEDIA_ONLY_SCAN=true run pulls `after`
    back to the media-only scan start instead of using the DB's newest timestamp."""
    t_initial = arrow.get("2000").float_timestamp
    t_now = arrow.get("2025-06-01").float_timestamp
    db_state = {"has_media": False, "youngest": t_now}

    async def fake_media(**kwargs):
        return [{"post_id": 1, "media_id": 10, "posted_at": t_now}] if db_state["has_media"] else []

    async def fake_deleted(**kwargs):
        return set()

    async def fake_downloaded(**kwargs):
        return {10}

    async def fake_youngest(**kwargs):
        return db_state["youngest"]

    monkeypatch.setattr(timeline, "get_timeline_media", fake_media)
    monkeypatch.setattr(timeline, "get_deleted_post_ids", fake_deleted)
    monkeypatch.setattr(timeline, "get_media_ids_downloaded_model", fake_downloaded)
    monkeypatch.setattr(timeline, "get_youngest_timeline_date", fake_youngest)
    monkeypatch.setattr(timeline, "get_after_pre_checks", lambda m, api: None)
    monkeypatch.setattr(timeline, "get_split_array", lambda *a, **k: asyncio.sleep(0, []))

    @asynccontextmanager
    async def respond(url=None, **kwargs):
        async def body():
            return {"list": [_post(1, t_now)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    async def scenario():
        # Run 1: media-only scan on empty DB (starts from 2000, saves media at t_now)
        env_flag["MEDIA_ONLY_SCAN"] = True
        patch_settings(text=False, text_only=False, after=None, before=None, command=None)
        await timeline.get_timeline_posts(
            model_id=99, username="a_creator", c=SimpleNamespace(requests_async=respond)
        )
        cache_write.set_after_checks(99, timeline.API)
        db_state["has_media"] = True

        # Run 2: incremental non-text scan starts at t_now and must NOT clear the marker
        env_flag["MEDIA_ONLY_SCAN"] = False
        patch_settings(text=False, text_only=False, after=None, before=None, command=None)
        assert await timeline.get_after(99, "a_creator") == t_now
        await timeline.get_timeline_posts(
            model_id=99, username="a_creator", c=SimpleNamespace(requests_async=respond)
        )
        cache_write.set_after_checks(99, timeline.API)

        # Run 3: --text (even with OFSC_MEDIA_ONLY_SCAN still true) pulls `after` back to t_initial
        env_flag["MEDIA_ONLY_SCAN"] = True
        patch_settings(text=True, text_only=False, after=None, before=None, command=None)
        assert await timeline.get_after(99, "a_creator") == t_initial

        # Explicit --after is still honored as given
        explicit = arrow.get("2024-01-01")
        patch_settings(text=True, text_only=False, after=explicit, before=None, command=None)
        assert media_only.adjust_after(99, timeline.API, t_now) == t_now

        # Complete full --text scan and commit -> clears the marker
        patch_settings(text=True, text_only=False, after=None, before=None, command=None)
        await timeline.get_timeline_posts(
            model_id=99, username="a_creator", c=SimpleNamespace(requests_async=respond)
        )
        cache_write.set_after_checks(99, timeline.API)

        # Run 4: subsequent --text run now resumes incrementally at t_now
        assert await timeline.get_after(99, "a_creator") == t_now

    asyncio.run(scenario())


def test_text_run_after_media_only_messages_scan_rescans_historical_messages(
    env_flag, patch_settings, monkeypatch
):
    """Running --text-only after an earlier media-only messages scan pulls `after`
    back to the media-only scan start until a complete full scan commits."""
    t_initial = arrow.get("2000").float_timestamp
    t_now = arrow.get("2025-06-01").float_timestamp
    db_state = {"has_media": False}

    async def fake_media(**kwargs):
        return [{"post_id": 2, "media_id": 20, "posted_at": t_now}] if db_state["has_media"] else []

    async def fake_deleted(**kwargs):
        return set()

    async def fake_downloaded(**kwargs):
        return {20}

    async def fake_newest(**kwargs):
        return t_now

    monkeypatch.setattr(messages, "get_messages_media", fake_media)
    monkeypatch.setattr(messages, "get_deleted_messages_ids", fake_deleted)
    monkeypatch.setattr(messages, "get_media_ids_downloaded_model", fake_downloaded)
    monkeypatch.setattr(messages, "get_newest_message_date", fake_newest)
    monkeypatch.setattr(messages, "get_after_pre_checks", lambda m, api: None)
    monkeypatch.setattr(
        messages, "get_split_array", lambda *a, **k: asyncio.sleep(0, ([], None))
    )

    @asynccontextmanager
    async def respond(url=None, **kwargs):
        async def body():
            return {"list": [_message(2, t_now)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    async def scenario():
        # Run 1: media-only messages scan from t_initial
        env_flag["MEDIA_ONLY_SCAN"] = True
        patch_settings(text=False, text_only=False, after=None, before=None, command=None)
        await messages.get_messages(
            model_id=77, username="a_creator", c=SimpleNamespace(requests_async=respond)
        )
        cache_write.set_after_checks(77, messages.API)
        db_state["has_media"] = True

        # Run 2: --text-only pulls `after` back to t_initial instead of t_now
        patch_settings(text=False, text_only=True, after=None, before=None, command=None)
        assert await messages.get_after(77, "a_creator") == t_initial

        # Complete full scan and commit -> clears the marker
        await messages.get_messages(
            model_id=77, username="a_creator", c=SimpleNamespace(requests_async=respond)
        )
        cache_write.set_after_checks(77, messages.API)
        assert await messages.get_after(77, "a_creator") == t_now

    asyncio.run(scenario())
