"""Scans that stopped early must not be recorded as complete.

Timeline, archived, streams and messages scans start from a point worked out
from the database (the newest saved post, or the oldest one still to
download). The posts a scan did fetch are saved, so after a failed page that
point moves past posts that were never fetched, and later runs skip them.

A scan that loses a page says so with ``mark_incomplete``. ``save_scan``
then records where the scan started, and the next run of that area starts
there instead (``start_scan``). The record is cleared by ``commit_scan`` once
a later scan of the area finished and its posts were saved.
"""

import logging

import arrow

import ofscraper.main.close.exit_status as exit_status
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings

log = logging.getLogger("shared")

INCOMPLETE = "incomplete"
COMPLETE = "complete"

# (model_id, area) -> INCOMPLETE or COMPLETE for scans in this process
_scans = {}
# (model_id, area) for scans that stopped early in this process. Unlike
# _scans, saving the posts doesn't clear it; the next scan of the area does.
_stopped_early = set()


def _state_key(model_id, api):
    return (model_id, api.lower())


def _cache_key(model_id, api):
    return f"{model_id}_incomplete_{api.lower()}_v2_scrape"


def _date(after):
    return arrow.get(after).format(of_env.getattr("API_DATE_FORMAT"))


def start_scan(model_id, api, after):
    """Begin a scan from ``after``, and return where to start instead.

    When an earlier scan of this area stopped early, start no later than
    where that one started. An explicit --after is kept as given.
    """
    _scans.pop(_state_key(model_id, api), None)
    _stopped_early.discard(_state_key(model_id, api))
    if getattr(settings.get_settings(), "after", None) is not None:
        return after
    rescan = cache.get(_cache_key(model_id, api))
    if rescan is None or rescan >= after:
        return after
    log.info(f"{api}: the last scan stopped early, rescanning from {_date(rescan)}")
    return rescan


def mark_stopped(model_id, api):
    """This scan lost a page: ``unchanged`` must not leave the area out next time."""
    _stopped_early.add(_state_key(model_id, api))


def mark_incomplete(model_id, api, reason):
    """A page of this scan wasn't fetched."""
    _scans[_state_key(model_id, api)] = INCOMPLETE
    mark_stopped(model_id, api)
    log.warning(f"{api}: scan stopped early: {reason}")
    exit_status.record(exit_status.PARTIAL)


def stopped_early(model_id, api):
    """Whether this creator's latest scan of the area lost a page."""
    return _state_key(model_id, api) in _stopped_early


def forget_stopped(model_id, areas):
    """A new scan of these areas begins."""
    for area in areas:
        _stopped_early.discard(_state_key(model_id, area))


def save_scan(model_id, api, after, username=None):
    """Finish a scan that started at ``after``. Returns True if it stopped early.

    An incomplete scan is recorded now, before its posts are saved, so the
    next run starts from ``after`` again.
    """
    key = _state_key(model_id, api)
    if _scans.get(key) != INCOMPLETE:
        _scans[key] = COMPLETE
        return False
    previous = cache.get(_cache_key(model_id, api))
    rescan = after if previous is None else min(previous, after)
    cache.set(_cache_key(model_id, api), rescan)
    log.warning(
        f"[{username}] {api} scan is incomplete: some pages weren't fetched. "
        f"The next run rescans from {_date(rescan)}"
    )
    return True


def commit_scan(model_id, api):
    """The area's posts are saved: a complete scan clears the rescan record."""
    if _scans.pop(_state_key(model_id, api), None) != COMPLETE:
        return
    if cache.get(_cache_key(model_id, api)) is not None:
        cache.set(_cache_key(model_id, api), None)
