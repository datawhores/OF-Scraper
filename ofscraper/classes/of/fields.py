"""The fields of an API response, read in one place.

Each API name a post, message, media item, or creator is read by is written
once, here, so a name OnlyFans changes is changed in one line. warn_missing
names a field that a page of responses no longer has, where the page comes in,
instead of the scraper using None for it later.
"""

import logging
from dataclasses import dataclass, field, fields
from typing import Any

log = logging.getLogger("shared")

POST, MESSAGE, MEDIA, MODEL = "post", "message", "media item", "creator"
# fewer items than this can all be unusual: a post with no media has no "media"
ENOUGH_ITEMS = 5
_warned = set()


def _api(*names, always=()):
    """A field read from the first of these names that holds something.
    always: the kinds of item OnlyFans sends it with even when it's empty or
    false; it leaves most others out then, so those can't be told from ones
    that are gone."""
    return field(default=None, metadata={"names": names, "always": always})


def _from_api(cls, raw):
    values = {}
    for item in fields(cls):
        for name in item.metadata["names"]:
            values[item.name] = raw.get(name)
            if values[item.name]:
                break
    return cls(**values)


@dataclass(frozen=True)
class PostData:
    """A post or message as the API sent it. Values aren't converted. A field
    that wasn't sent is None."""

    id: Any = _api("id", always=(POST, MESSAGE))
    response_type: Any = _api("responseType", always=(POST, MESSAGE))
    # a post has postedAt, a message createdAt
    date: Any = _api("postedAt", "createdAt", always=(POST, MESSAGE))
    text: Any = _api("text", always=(MESSAGE,))
    title: Any = _api("title")
    media: Any = _api("media", always=(POST, MESSAGE))
    preview: Any = _api("preview")
    price: Any = _api("price", always=(MESSAGE,))
    is_open: Any = _api("isOpen")
    is_opened: Any = _api("isOpened", always=(POST, MESSAGE))
    is_archived: Any = _api("isArchived")
    is_pinned: Any = _api("isPinned")
    is_favorite: Any = _api("isFavorite")
    is_from_queue: Any = _api("isFromQueue", always=(MESSAGE,))
    stream_id: Any = _api("streamId")
    expires: Any = _api("expiredAt", "expiresAt")
    from_user: Any = _api("fromUser", always=(MESSAGE,))
    # added by the highlights scrape, and Fansly's own
    highlight_id: Any = _api("highlightId")
    group_id: Any = _api("groupId")
    mentions: Any = _api("accountMentions")

    @classmethod
    def from_api(cls, raw):
        return _from_api(cls, raw)


@dataclass(frozen=True)
class MediaData:
    """A media item as the API sent it. Values aren't converted. A field that
    wasn't sent is None."""

    id: Any = _api("id", always=(MEDIA,))
    type: Any = _api("type", always=(MEDIA,))
    files: Any = _api("files", always=(MEDIA,))
    source: Any = _api("source")
    # omitted on Stories/Highlights media payloads
    video_sources: Any = _api("videoSources")
    duration: Any = _api("duration")
    can_view: Any = _api("canView", always=(MEDIA,))
    date: Any = _api("createdAt", "postedAt", always=(MEDIA,))
    # Fansly's own metadata attached by the Fansly adapter
    fansly: Any = _api("fansly")

    @classmethod
    def from_api(cls, raw):
        return _from_api(cls, raw)


@dataclass(frozen=True)
class ModelData:
    """A creator/subscription record as the API sent it. Values aren't
    converted. A field that wasn't sent is None."""

    id: Any = _api("id", always=(MODEL,))
    username: Any = _api("username", always=(MODEL,))
    avatar: Any = _api("avatar", always=(MODEL,))
    header: Any = _api("header", always=(MODEL,))
    current_subscribe_price: Any = _api("currentSubscribePrice", always=(MODEL,))
    subscribe_price: Any = _api("subscribePrice", always=(MODEL,))
    subscribed_by_data: Any = _api("subscribedByData")
    subscribed_by_expire_date: Any = _api("subscribedByExpireDate", always=(MODEL,))
    promotions: Any = _api("promotions")
    last_seen: Any = _api("lastSeen")
    last_post_date: Any = _api("lastPostDate")
    is_real_performer: Any = _api("isRealPerformer")
    is_restricted: Any = _api("isRestricted", always=(MODEL,))
    # Fansly's own metadata attached by the Fansly adapter
    fansly: Any = _api("fansly")

    @classmethod
    def from_api(cls, raw):
        return _from_api(cls, raw)


_DATA_BY_KIND = {
    POST: PostData,
    MESSAGE: PostData,
    MEDIA: MediaData,
    MODEL: ModelData,
}


def missing(items, kind):
    """The API names that every item of this kind has, and none of these do."""
    if len(items) < ENOUGH_ITEMS:
        return []
    return [
        " or ".join(item.metadata["names"])
        for item in fields(_DATA_BY_KIND[kind])
        if kind in item.metadata["always"]
        and not any(name in raw for raw in items for name in item.metadata["names"])
    ]


def _warn_for_kind(items, kind):
    for name in missing(items, kind):
        if (kind, name) not in _warned:
            _warned.add((kind, name))
            log.warning(
                f'OnlyFans sent {len(items)} {kind}s without "{name}", which every {kind} had before.'
                " Its API may have changed, and some content may be missed or misnamed until"
                " OF-Scraper is updated. Please report this message"
            )


def warn_missing_media(items):
    """Check nested ``media`` lists inside posts, messages, stories, or highlights."""
    media_items = [
        media
        for raw in items
        if isinstance(raw, dict)
        for media in (raw.get("media") or ())
        if isinstance(media, dict)
    ]
    if media_items:
        _warn_for_kind(media_items, MEDIA)


def warn_missing(items, kind):
    """Say once a run for each field that a page of OnlyFans' posts, messages,
    media items, or creators has gone without."""
    _warn_for_kind(items, kind)
    if kind in (POST, MESSAGE):
        warn_missing_media(items)


def warn_missing_mixed(items):
    """Check a page that mixes posts and messages (such as purchased content)."""
    posts = [x for x in items if isinstance(x, dict) and x.get("responseType") == "post"]
    messages = [x for x in items if isinstance(x, dict) and x.get("responseType") == "message"]
    if posts:
        _warn_for_kind(posts, POST)
    if messages:
        _warn_for_kind(messages, MESSAGE)
    warn_missing_media(items)
