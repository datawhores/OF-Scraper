"""Posts that still have media to download, for scans that stop early.

A repeat scan may stop paging once a page holds nothing new, but only if no
post with media left to download is further down. Label scans and the Fansly
timeline and message scans read the same set from here.
"""

import arrow

import ofscraper.utils.const as const
import ofscraper.utils.settings as settings
from ofscraper.db.operations_.media import (
    get_media_ids_downloaded_model,
    get_model_media_status,
)
from ofscraper.db.operations_.posts import get_deleted_post_ids
from ofscraper.filters.media.filters import download_key


def _media_type(value):
    name = str(value or "").lower()
    return const.MEDIA_ALIASES.get(name, name)


async def missing_rows(rows, deleted, get_downloaded, model_id, username):
    """Return the outstanding rows for this creator and the selected media types."""
    # The row already identifies one post's copy. In per-post mode its own
    # flag is sufficient, even if another post has a saved copy.
    downloaded = set()
    if not settings.allow_dupes():
        downloaded = await get_downloaded(model_id=model_id, username=username)
    types = settings.get_settings().mediatypes or ["Videos", "Audios", "Images"]
    if isinstance(types, str):
        # as a config file or the environment may give them
        types = types.split(",")
    active = {_media_type(str(t).strip()) for t in types}
    return [
        row for row in rows
        if row.get("downloaded") != 1
        and row.get("media_id") not in downloaded
        and row.get("post_id") not in deleted
        and row.get("unlocked") != 0
        and _media_type(row.get("media_type")) in active
    ]


def earliest_missing(rows):
    """Start at the oldest outstanding download, keeping the newest occurrence of each."""
    per_post = settings.allow_dupes()
    newest = {}
    for row in rows:
        key = download_key(row.get("media_id"), row.get("post_id"), per_post=per_post)
        date = arrow.get(row.get("posted_at") or 0).float_timestamp
        if key not in newest or date > newest[key]:
            newest[key] = date
    return min(newest.values())


async def get_posts_missing_media(model_id, username):
    """Return IDs of posts whose media still needs downloading."""
    rows = await get_model_media_status(model_id=model_id, username=username)
    if not rows:
        return set()
    deleted = await get_deleted_post_ids(model_id=model_id, username=username)
    missing = await missing_rows(
        rows, deleted, get_media_ids_downloaded_model, model_id, username
    )
    return {str(row.get("post_id")) for row in missing}
