"""The fields read from posts, messages, media items, and creators (#1171).

POST, MESSAGE, MEDIA, and MODEL have the names and value types of real OnlyFans
responses (captured in November and December 2026); every value is made up.
When the API changes, put the new response here: the test that fails names the
field.
"""

import logging
from dataclasses import fields

import pytest

import ofscraper.classes.of.fields as api
from ofscraper.classes.of.media import Media
from ofscraper.classes.of.models import Model
from ofscraper.classes.of.posts import Post

CREATOR = 123
MEDIA = {
    "id": 11, "type": "photo", "convertedToVideo": False, "canView": True, "hasError": False,
    "createdAt": None, "isReady": True, "duration": 0, "hasCustomPreview": False,
    "files": {"full": {"url": "https://cdn.example.invalid/11.jpg"}},
    "videoSources": {"720": None, "240": None},
}
# Stories and Highlights media items omit videoSources and duration
STORY_MEDIA = {k: v for k, v in MEDIA.items() if k not in ("videoSources", "duration")}
# what every post has. OnlyFans leaves other fields out when they're empty
POST = {
    "responseType": "post", "id": 1, "postedAt": "2026-11-05T10:00:00+00:00",
    "postedAtPrecise": "1793872800.000000", "author": {"id": CREATOR, "_view": "s"},
    "canReport": True, "canComment": True, "canToggleFavorite": True, "canViewMedia": True,
    "favoritesCount": 3, "mediaCount": 1, "isMediaReady": True, "isOpened": True, "media": [MEDIA],
}
MESSAGE = {
    "responseType": "message", "text": "hello", "giphyId": None, "lockedText": False, "isFree": False,
    "price": 5, "isMediaReady": True, "mediaCount": 1, "media": [MEDIA], "previews": [], "isTip": False,
    "isReportedByMe": False, "isCouplePeopleMedia": False, "queueId": 9, "isMarkdownDisabled": False,
    "fromUser": {"id": CREATOR, "_view": "s"}, "isFromQueue": True, "canUnsendQueue": False,
    "unsendSecondsQueue": 0, "id": 2, "isOpened": True, "isNew": False,
    "createdAt": "2026-11-05T10:00:00+00:00", "changedAt": "2026-11-05T10:00:00+00:00",
    "cancelSeconds": 0, "isLiked": False, "canPurchase": False, "canPurchaseReason": "opened",
    "canReport": True, "canBePinned": True, "isPinned": False, "isAddedToBookmarks": False,
    "chatUserId": CREATOR,
}
MODEL = {
    "id": CREATOR, "username": "a_creator", "name": "Creator",
    "avatar": "https://cdn.example.invalid/avatar.jpg",
    "header": "https://cdn.example.invalid/header.jpg",
    "currentSubscribePrice": 5.0, "subscribePrice": 10.0,
    "subscribedBy": True, "subscribedByAutoprolong": False,
    "subscribedByExpire": True, "subscribedByExpireDate": "2026-12-31T10:00:00+00:00",
    "subscribedByData": {
        "status": "Active", "regularPrice": 10.0, "subscribeAt": "2026-11-01T10:00:00+00:00",
        "expiredAt": "2026-12-31T10:00:00+00:00", "renewedAt": "2026-12-01T10:00:00+00:00",
        "subscribes": [{"startDate": "2026-11-01T10:00:00+00:00"}],
    },
    "promotions": [{"canClaim": True, "price": 3.0}, {"canClaim": False, "price": 2.0}],
    "lastSeen": "2026-12-20T10:00:00+00:00", "lastPostDate": "2026-12-19T10:00:00+00:00",
    "isRealPerformer": True, "isRestricted": False,
}


@pytest.fixture(autouse=True)
def nothing_said_yet(monkeypatch):
    monkeypatch.setattr(api, "_warned", set())


def test_a_post():
    post = Post(POST, CREATOR, "creator")
    assert (post.id, post.responsetype, post.date) == (1, "Timeline", POST["postedAt"])
    assert (post.opened, post.paid, post.price, post.text) == (1, True, 0, None)
    assert (post.archived, post.pinned, post.stream, post.favorited) == (0, 0, 0, False)
    assert [ele.id for ele in post.media] == [11]


def test_a_posts_optional_fields():
    post = Post({
        **POST, "text": "hi", "title": "t", "price": "4.5", "isPinned": True, "isFavorite": True,
        "streamId": 7, "expiredAt": "2026-12-05T10:00:00+00:00", "isArchived": True, "preview": [11],
    }, CREATOR, "creator")
    assert (post.text, post.title, post.price, post.preview) == ("hi", "t", 4.5, [11])
    assert (post.archived, post.pinned, post.stream, post.favorited, post.expires) == (1, 1, 1, True, True)
    assert post.responsetype == "Archived"


def test_a_message():
    post = Post(MESSAGE, CREATOR, "creator")
    assert (post.id, post.responsetype, post.date) == (2, "Messages", MESSAGE["createdAt"])
    assert (post.text, post.price, post.opened, post.mass, post.fromuser) == ("hello", 5, 1, True, CREATOR)
    assert [ele.id for ele in post.media] == [11]


def test_a_like_is_kept_in_the_response_too():
    post = Post(dict(POST), CREATOR, "creator")
    post.mark_post_liked()
    assert post.favorited and post.post["isFavorite"] is True
    post.mark_post_unliked()
    assert not post.favorited and post.post["isFavorite"] is False


def test_a_media_item_and_drm_fields():
    post = Post(POST, CREATOR, "creator")
    photo = Media(dict(MEDIA), 0, post)
    assert (photo.id, photo.mediatype, photo.canview, photo.final_duration) == (11, "Images", True, 0)
    assert photo.url == "https://cdn.example.invalid/11.jpg"
    assert photo.date == POST["postedAt"]

    drm_raw = {
        **MEDIA,
        "id": 12,
        "type": "video",
        "duration": 42,
        "createdAt": "2026-11-06T10:00:00+00:00",
        "files": {
            "drm": {
                "manifest": {
                    "dash": "https://cdn.example.invalid/12.mpd",
                    "hls": "https://cdn.example.invalid/12.m3u8",
                },
                "signature": {
                    "dash": {"CloudFront-Policy": "pol", "CloudFront-Key-Pair-Id": "kp", "CloudFront-Signature": "sig"},
                },
            }
        },
    }
    video = Media(drm_raw, 1, post)
    assert (video.id, video.mediatype, video.duration, video.downloadtype) == (12, "Videos", 42, "Protected")
    assert (video.mpd, video.hls, video.policy) == (
        "https://cdn.example.invalid/12.mpd",
        "https://cdn.example.invalid/12.m3u8",
        "pol",
    )
    assert video.date == "2026-11-06T10:00:00+00:00"

    video.mediatype = "Forced_skipped"
    assert video.mediatype == "Forced_skipped" and video.media["type"] == "Forced_skipped"
    video.mark_download_skipped()
    assert video.mediatype == "Videos" and video.media["type"] == "video"


def test_a_creator_model():
    creator = Model(dict(MODEL))
    assert (creator.id, creator.name) == (CREATOR, "a_creator")
    assert (creator.avatar, creator.header) == (MODEL["avatar"], MODEL["header"])
    assert (creator.sub_price, creator.regular_price) == (5.0, 10.0)
    assert (creator.lowest_promo_claim, creator.lowest_promo_all) == (3.0, 2.0)
    assert (creator.isRealPerformer, creator.isRestricted) == (True, False)
    assert (creator.last_seen, creator.last_post_date) == (MODEL["lastSeen"], MODEL["lastPostDate"])
    assert creator.subscribed == "2026-11-01T10:00:00+00:00"


@pytest.mark.parametrize(
    "kind, sample, field_name",
    [
        (api.POST, POST, "isOpened"),
        (api.MESSAGE, MESSAGE, "isOpened"),
        (api.MEDIA, MEDIA, "canView"),
        (api.MODEL, MODEL, "isRestricted"),
    ],
)
def test_a_field_that_goes_missing_is_named_once(caplog, kind, sample, field_name):
    page = [sample] * api.ENOUGH_ITEMS
    with caplog.at_level(logging.WARNING, logger="shared"):
        api.warn_missing(page, kind)
        assert caplog.text == ""
        renamed = [{("renamed_field" if k == field_name else k): v for k, v in x.items()} for x in page]
        api.warn_missing(renamed, kind)
        api.warn_missing(renamed, kind)
    assert [record.getMessage() for record in caplog.records] == [
        f'OnlyFans sent 5 {kind}s without "{field_name}", which every {kind} had before.'
        " Its API may have changed, and some content may be missed or misnamed until"
        " OF-Scraper is updated. Please report this message"]


@pytest.mark.parametrize(
    "kind, sample, data_cls",
    [
        (api.POST, POST, api.PostData),
        (api.MESSAGE, MESSAGE, api.PostData),
        (api.MEDIA, MEDIA, api.MediaData),
        (api.MODEL, MODEL, api.ModelData),
    ],
)
def test_every_field_a_kind_always_has_is_checked(kind, sample, data_cls):
    for item in fields(data_cls):
        if kind in item.metadata["always"]:
            names = item.metadata["names"]
            without = {k: v for k, v in sample.items() if k not in names}
            assert api.missing([without] * api.ENOUGH_ITEMS, kind) == [" or ".join(names)]


def test_post_page_also_checks_nested_media_fields(caplog):
    renamed_media = {k: v for k, v in MEDIA.items() if k != "files"}
    page = [{**POST, "id": n, "media": [renamed_media]} for n in range(1, api.ENOUGH_ITEMS + 1)]
    with caplog.at_level(logging.WARNING, logger="shared"):
        api.warn_missing(page, api.POST)
    assert [record.getMessage() for record in caplog.records] == [
        'OnlyFans sent 5 media items without "files", which every media item had before.'
        " Its API may have changed, and some content may be missed or misnamed until"
        " OF-Scraper is updated. Please report this message"
    ]


def test_one_item_with_the_field_or_a_short_page_is_no_change():
    without = {k: v for k, v in POST.items() if k != "media"}
    assert api.missing([without] * 9 + [POST], api.POST) == []
    assert api.missing([without] * (api.ENOUGH_ITEMS - 1), api.POST) == []


@pytest.mark.parametrize("area", ["timeline", "archive", "streams", "messages"])
def test_the_scans_check_each_page(area, monkeypatch):
    """The scan calls the check on the page as it came in"""
    import asyncio
    import importlib
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    module = importlib.import_module(f"ofscraper.data.api.{area}")
    sample, kind = (MESSAGE, api.MESSAGE) if area == "messages" else (POST, api.POST)
    page = [{**sample, "id": number} for number in range(1, 7)]
    seen = []
    monkeypatch.setattr(api, "warn_missing", lambda items, kind: seen.append((len(items), kind)))

    @asynccontextmanager
    async def respond(**kwargs):
        async def body():
            return {"list": page, "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    scrape = {
        "timeline": "scrape_timeline_posts", "archive": "scrape_archived_posts",
        "streams": "scrape_stream_posts", "messages": "scrape_messages",
    }[area]

    async def go():
        async for _ in getattr(module, scrape)(SimpleNamespace(requests_async=respond), CREATOR, "creator"):
            pass

    asyncio.run(go())
    assert seen == [(6, kind)]


def test_subscription_scan_checks_each_page(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import ofscraper.data.api.subscriptions.subscriptions as subs

    page = [{**MODEL, "id": number, "username": f"creator_{number}"} for number in range(1, 7)]
    seen = []
    monkeypatch.setattr(api, "warn_missing", lambda items, kind: seen.append((len(items), kind)))

    calls = 0

    @asynccontextmanager
    async def respond(**kwargs):
        nonlocal calls
        calls += 1
        payload = {"list": page, "hasMore": False} if calls == 1 else {"list": [], "hasMore": False}

        async def body():
            return payload

        yield SimpleNamespace(status=200, json_=body)

    async def go():
        async for _ in subs._scrape_subscriptions(
            SimpleNamespace(requests_async=respond), "subscriptionsActiveEP", "active"
        ):
            pass

    asyncio.run(go())
    assert seen == [(6, api.MODEL)]


def test_secondary_endpoints_check_each_page(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import ofscraper.data.api.highlights as highlights
    import ofscraper.data.api.paid as paid
    import ofscraper.data.api.pinned as pinned

    seen = []
    monkeypatch.setattr(api, "warn_missing", lambda items, kind: seen.append(("single", len(items), kind)))
    monkeypatch.setattr(api, "warn_missing_mixed", lambda items: seen.append(("mixed", len(items))))
    monkeypatch.setattr(api, "warn_missing_media", lambda items: seen.append(("media", len(items))))

    @asynccontextmanager
    async def respond_pinned(**kwargs):
        async def body():
            return {"list": [{**POST, "id": n} for n in range(1, 7)], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    @asynccontextmanager
    async def respond_paid(**kwargs):
        async def body():
            return {"list": [{**POST, "id": 1}, {**MESSAGE, "id": 2}], "hasMore": False}

        yield SimpleNamespace(status=200, json_=body)

    @asynccontextmanager
    async def respond_stories(**kwargs):
        async def body():
            return [{"id": 1, "media": [MEDIA]}]

        yield SimpleNamespace(status=200, json_=body)

    @asynccontextmanager
    async def respond_highlights(**kwargs):
        async def body():
            return {"stories": [{"id": 2, "media": [MEDIA]}]}

        yield SimpleNamespace(status=200, json_=body)

    async def go():
        async for _ in pinned.scrape_pinned_posts(SimpleNamespace(requests_async=respond_pinned), CREATOR):
            pass
        async for _ in paid.scrape_paid(SimpleNamespace(requests_async=respond_paid), "a_creator"):
            pass
        async for _ in highlights.scrape_stories(SimpleNamespace(requests_async=respond_stories), CREATOR):
            pass
        async for _ in highlights.scrape_highlights_from_list(
            SimpleNamespace(requests_async=respond_highlights), 55
        ):
            pass

    asyncio.run(go())
    assert seen == [
        ("single", 6, api.POST),
        ("mixed", 2),
        ("media", 1),
        ("media", 1),
    ]


def test_stories_and_highlights_without_video_sources_or_duration_do_not_warn(caplog):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import ofscraper.data.api.highlights as highlights

    story_page = [
        {"id": n, "media": [{**STORY_MEDIA, "id": 100 + n}]}
        for n in range(1, api.ENOUGH_ITEMS + 1)
    ]

    @asynccontextmanager
    async def respond_stories(**kwargs):
        async def body():
            return story_page

        yield SimpleNamespace(status=200, json_=body)

    @asynccontextmanager
    async def respond_highlights(**kwargs):
        async def body():
            return {"stories": story_page}

        yield SimpleNamespace(status=200, json_=body)

    broken_story_page = [
        {"id": n, "media": [{k: v for k, v in STORY_MEDIA.items() if k != "files"}]}
        for n in range(1, api.ENOUGH_ITEMS + 1)
    ]

    @asynccontextmanager
    async def respond_broken_stories(**kwargs):
        async def body():
            return broken_story_page

        yield SimpleNamespace(status=200, json_=body)

    async def go():
        async for _ in highlights.scrape_stories(SimpleNamespace(requests_async=respond_stories), CREATOR):
            pass
        async for _ in highlights.scrape_highlights_from_list(
            SimpleNamespace(requests_async=respond_highlights), 55
        ):
            pass

    async def go_broken():
        async for _ in highlights.scrape_stories(SimpleNamespace(requests_async=respond_broken_stories), CREATOR):
            pass

    with caplog.at_level(logging.WARNING, logger="shared"):
        asyncio.run(go())
        assert caplog.records == []
        asyncio.run(go_broken())

    assert [record.getMessage() for record in caplog.records] == [
        'OnlyFans sent 5 media items without "files", which every media item had before.'
        " Its API may have changed, and some content may be missed or misnamed until"
        " OF-Scraper is updated. Please report this message"
    ]


def test_messy_post_payload_with_null_author_media_and_price(caplog):
    raw = {
        **POST,
        "author": None,
        "media": None,
        "price": None,
    }
    post = Post(raw, CREATOR, "a_creator")
    assert post.id == 1
    assert post.responsetype == "Timeline"
    assert post.fromuser == CREATOR
    assert post.price == 0.0
    assert post.value == "free"
    assert post.free is True
    assert post.post_media == []
    assert post.all_media == []
    assert post.media == []

    with caplog.at_level(logging.WARNING, logger="shared"):
        api.warn_missing([raw] * api.ENOUGH_ITEMS, api.POST)
    assert caplog.records == []


def test_messy_message_payload_with_null_from_user_media_and_price(caplog):
    raw = {
        **MESSAGE,
        "fromUser": None,
        "media": None,
        "price": None,
    }
    post = Post(raw, CREATOR, "a_creator")
    assert post.id == 2
    assert post.responsetype == "Messages"
    assert post.fromuser == CREATOR
    assert post.price == 0.0
    assert post.value == "free"
    assert post.free is True
    assert post.post_media == []
    assert post.all_media == []
    assert post.media == []

    with caplog.at_level(logging.WARNING, logger="shared"):
        api.warn_missing([raw] * api.ENOUGH_ITEMS, api.MESSAGE)
    assert caplog.records == []


@pytest.mark.parametrize("media_type", ["photo", "video"])
@pytest.mark.parametrize(
    "files_val",
    [None, {"full": None}],
    ids=["files_none", "files_full_none"],
)
def test_messy_media_payload_with_null_files_and_empty_list_video_sources(
    caplog, media_type, files_val
):
    raw_media = {
        **MEDIA,
        "type": media_type,
        "files": files_val,
        "videoSources": [],
    }
    raw_post = {**POST, "media": [raw_media]}
    post = Post(raw_post, CREATOR, "a_creator")
    (item,) = post.all_media

    assert item.id == 11
    assert item.quality == {}
    assert item.normal_quality_helper() == "source"
    assert item.url is None
    assert item.mpd is None
    assert item.hls is None
    assert item.policy is None
    assert item.canview is False
    assert item.linked is False
    assert item.downloadtype == "Normal"
    assert post.media == []

    with caplog.at_level(logging.WARNING, logger="shared"):
        api.warn_missing([raw_post] * api.ENOUGH_ITEMS, api.POST)
    assert caplog.records == []


def test_video_with_empty_list_video_sources_falls_back_to_full_file_url():
    raw_media = {
        **MEDIA,
        "type": "video",
        "files": {"full": {"url": "https://cdn.example.invalid/11.mp4"}},
        "videoSources": [],
    }
    post = Post({**POST, "media": [raw_media]}, CREATOR, "a_creator")
    (item,) = post.media

    assert item.mediatype == "Videos"
    assert item.quality == {}
    assert item.normal_quality_helper() == "source"
    assert item.url == "https://cdn.example.invalid/11.mp4"
    assert item.canview is True
    assert item.protected is False
