"""Repeat OnlyFans download runs: leave out the areas that haven't changed.

Archived posts, streams, pinned posts, stories, labels and highlights are
mostly the same on every run, yet each took at least one request per creator,
and highlights and labels one more for each. One request for the creator's
profile gives the counts of archived posts and streams, and whether there are
pinned posts, stories or labels. The lists of labels and highlights give the
number of posts or stories in each. What a finished scan saw is kept in the
profile cache, and an area, label or highlight is left out while it's the same.

Everything is scanned as before when any of these is true:

- the run isn't a plain download run, or an option asks for more than what is
  new (``_plain_run``, and ``get_after_pre_checks`` as for the timeline);
- the creator has media left to download, so that it's offered again;
- the database holds fewer media rows than after the last scan: it was reset
  or restored, while the profile cache wasn't;
- the subscription ended or was renewed, or another account is signed in;
- the last full scan is more than ``FULL_SCAN_DAYS`` old. Counts miss some
  changes, such as one post swapped for another;
- the profile can't be read. An area that stopped early, or that the profile
  says nothing about, is scanned as well.
"""

import logging
import time

import aiohttp
import arrow
import httpx
from xxhash import xxh128

import ofscraper.data.api.common.incomplete as incomplete
import ofscraper.sites as sites
import ofscraper.utils.auth.request as auth_requests
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.data.api.common.after import get_after_pre_checks
from ofscraper.data.api.common.pending import get_posts_missing_media
from ofscraper.db.operations_.media import get_model_media_status
from ofscraper.db.operations_.posts import get_youngest_streams_date

log = logging.getLogger("shared")

AREAS = ("Archived", "Streams", "Pinned", "Stories", "Labels", "Highlights")
DAY = 24 * 3600
NONE = "none"

# model_id -> the _Check of the scan going on
_checks = {}


def _key(model_id):
    return f"unchanged_v1_{model_id}"


class _Check:
    def __init__(self, access, now, said, old):
        self.access = access
        self.now = now
        self.said = said
        self.full_at = old.get("full_at", now)
        self.old = old.get("areas", {})
        self.done = set()
        self.skipped = {
            area for area, value in said.items() if value is not None and self.old.get(area) == value
        }
        # Labels and Highlights: {id: how many it holds}
        self.counts = {}


def _plain_run():
    s = settings.get_settings()
    return (
        not sites.is_fansly()
        and getattr(s, "command", None) != "metadata"
        and list(getattr(s, "actions", None) or []) == ["download"]
        and not any(
            getattr(s, name, None)
            for name in ("force_all", "post_id", "label", "text", "text_only", "dry_run", "before_original")
        )
    )


def _access(profile):
    """What decides which posts can be seen, besides the creator."""
    account = str(auth_requests.auth_file.read_auth().get("auth_id") or "")
    return [profile.get("subscribedBy") is True, xxh128(account.encode()).hexdigest()]


def _said(profile, newest_stream, now):
    """What the profile says of each area; None when that's unknown."""

    def count(key):
        value = profile.get(key)
        return value if type(value) is int else None

    def absent(key):
        return NONE if profile.get(key) is False else None

    return {
        "Archived": count("archivedPostsCount"),
        # a stream can be listed before its video is ready
        "Streams": None if now - newest_stream < DAY else count("finishedStreamsCount"),
        "Pinned": absent("hasPinnedPosts"),
        "Stories": absent("hasStories"),
        "Labels": absent("hasLabels"),
    }


async def _profile(c, model_id):
    """The creator's profile as OnlyFans gives it now, or None."""
    try:
        async with c.requests_async(of_env.getattr("profileEP").format(model_id)) as r:
            data = await r.json_() if 200 <= r.status < 300 else None
    except (aiohttp.ClientError, httpx.HTTPError, OSError, ValueError) as E:
        log.debug(f"couldn't read the profile: {type(E).__name__}")
        return None
    return data if isinstance(data, dict) and str(data.get("id")) == str(model_id) else None


async def _media_rows(model_id, username):
    return len(await get_model_media_status(model_id=model_id, username=username) or [])


async def _full_scan_reason(old, access, now, rows, model_id, username):
    days = of_env.getattr("FULL_SCAN_DAYS")
    if not old:
        return "no finished scan on record"
    if old.get("access") != access:
        return "the subscription or the account changed"
    if not 0 <= now - old.get("full_at", 0) <= days * DAY:
        return f"the last full scan is more than {days} days old"
    if rows < old.get("rows", 0):
        return "the database holds less than after the last scan"
    if await get_posts_missing_media(model_id, username):
        return "there's media left to download"
    return None


async def begin(model_id, username, c, areas):
    """The areas to leave out of this scan."""
    _checks.pop(model_id, None)
    areas = [area for area in areas if area in AREAS]
    if c is None or not areas or not _plain_run():
        return set()
    if of_env.getattr("FULL_SCAN_DAYS") <= 0:
        return set()
    if any(get_after_pre_checks(model_id, area) is not None for area in areas):
        return set()
    profile = await _profile(c, model_id)
    if profile is None:
        return set()
    now = time.time()
    access = _access(profile)
    rows = await _media_rows(model_id, username)
    old = cache.get(_key(model_id))
    old = old if isinstance(old, dict) else {}
    reason = await _full_scan_reason(old, access, now, rows, model_id, username)
    newest = await get_youngest_streams_date(model_id=model_id, username=username)
    newest_stream = arrow.get(newest or 0).float_timestamp
    if reason:
        log.debug(f"[{username}] scanning every area: {reason}")
        old = {}
    check = _checks[model_id] = _Check(access, now, _said(profile, newest_stream, now), old)
    for ident in (model_id, None):
        incomplete.forget_stopped(ident, areas)
    skipped = check.skipped & set(areas)
    if skipped:
        log.info(f"[{username}] Nothing new since the last run in: {', '.join(sorted(skipped))}")
    return skipped


def note(model_id, area, rows, key):
    """Take in a list of labels or highlights; ``key`` names the count in each."""
    check = _checks.get(model_id)
    if check is not None:
        counts = check.counts.setdefault(area, {})
        counts.update({str(x["id"]): x[key] for x in rows if type(x.get(key)) is int})


def wanted(model_id, area, ident):
    """Whether this label or highlight must be read: it changed, or that's unknown."""
    check = _checks.get(model_id)
    if check is None:
        return True
    old = check.old.get(area)
    count = check.counts.get(area, {}).get(str(ident))
    return count is None or not isinstance(old, dict) or old.get(str(ident)) != count


def area_done(model_id, area):
    """The area's scan ran and its posts are saved."""
    check = _checks.get(model_id)
    # a highlight that failed is recorded without its creator
    if check is not None and not any(incomplete.stopped_early(i, area) for i in (model_id, None)):
        check.done.add(area)


async def commit(model_id, username, areas):
    """The media rows are saved: keep what this scan saw for the next run."""
    check = _checks.pop(model_id, None)
    if check is None:
        return
    # an area not asked for in this run keeps what the last one saw
    kept = {area: value for area, value in check.old.items() if area not in areas or area in check.skipped}
    for area in check.done:
        value = check.said.get(area)
        kept[area] = check.counts.get(area) if value is None else value
    rows = await _media_rows(model_id, username)
    cache.set(
        _key(model_id),
        {
            "access": check.access,
            "full_at": check.full_at,
            "rows": rows,
            "areas": {area: value for area, value in kept.items() if value is not None},
        },
    )


def discard(model_id):
    _checks.pop(model_id, None)
