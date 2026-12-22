"""The fields of an API response, read in one place.

Each API name a post or message is read by is written once, here, so a name
OnlyFans changes is changed in one line. warn_missing names a field that a
page of responses no longer has, where the page comes in, instead of the
scraper using None for it later.
"""

import logging
from dataclasses import dataclass, field, fields
from typing import Any

log = logging.getLogger("shared")

POST, MESSAGE = "post", "message"
# fewer items than this can all be unusual: a post with no media has no "media"
ENOUGH_ITEMS = 5
_warned = set()


def _api(*names, always=()):
    """A field read from the first of these names that holds something.
    always: the kinds of item OnlyFans sends it with even when it's empty or
    false; it leaves most others out then, so those can't be told from ones
    that are gone."""
    return field(default=None, metadata={"names": names, "always": always})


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
        values = {}
        for item in fields(cls):
            for name in item.metadata["names"]:
                values[item.name] = raw.get(name)
                if values[item.name]:
                    break
        return cls(**values)


def missing(items, kind):
    """The API names that every item of this kind has, and none of these do."""
    if len(items) < ENOUGH_ITEMS:
        return []
    return [
        " or ".join(item.metadata["names"])
        for item in fields(PostData)
        if kind in item.metadata["always"]
        and not any(name in raw for raw in items for name in item.metadata["names"])
    ]


def warn_missing(items, kind):
    """Say once a run for each field that a page of OnlyFans' posts or
    messages has gone without it."""
    for name in missing(items, kind):
        if (kind, name) not in _warned:
            _warned.add((kind, name))
            log.warning(
                f'OnlyFans sent {len(items)} {kind}s without "{name}", which every {kind} had before.'
                " Its API may have changed, and some content may be missed or misnamed until"
                " OF-Scraper is updated. Please report this message"
            )
