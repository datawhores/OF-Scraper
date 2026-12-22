"""The fields read from posts and messages.

POST and MESSAGE have the names and value types of real OnlyFans responses
(captured in November and December 2026); every value is made up. When the
API changes, put the new response here: the test that fails names the field.
"""

import logging
from dataclasses import fields

import pytest

import ofscraper.classes.of.fields as api
from ofscraper.classes.of.posts import Post

CREATOR = 123
MEDIA = {
    "id": 11, "type": "photo", "convertedToVideo": False, "canView": True, "hasError": False,
    "createdAt": None, "isReady": True, "duration": 0, "hasCustomPreview": False,
    "files": {"full": {"url": "https://cdn.example.invalid/11.jpg"}},
    "videoSources": {"720": None, "240": None},
}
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


@pytest.mark.parametrize("kind, sample", [(api.POST, POST), (api.MESSAGE, MESSAGE)])
def test_a_field_that_goes_missing_is_named_once(caplog, kind, sample):
    page = [sample] * api.ENOUGH_ITEMS
    with caplog.at_level(logging.WARNING, logger="shared"):
        api.warn_missing(page, kind)
        assert caplog.text == ""
        renamed = [{("opened" if k == "isOpened" else k): v for k, v in x.items()} for x in page]
        api.warn_missing(renamed, kind)
        api.warn_missing(renamed, kind)
    assert [record.getMessage() for record in caplog.records] == [
        f'OnlyFans sent 5 {kind}s without "isOpened", which every {kind} had before.'
        " Its API may have changed, and some content may be missed or misnamed until"
        " OF-Scraper is updated. Please report this message"]


@pytest.mark.parametrize("kind, sample", [(api.POST, POST), (api.MESSAGE, MESSAGE)])
def test_every_field_a_kind_always_has_is_checked(kind, sample):
    for item in fields(api.PostData):
        if kind in item.metadata["always"]:
            names = item.metadata["names"]
            without = {k: v for k, v in sample.items() if k not in names}
            assert api.missing([without] * api.ENOUGH_ITEMS, kind) == [" or ".join(names)]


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
