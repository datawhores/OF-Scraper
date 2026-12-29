"""Opt-in media-only list scans for OnlyFans timeline and chat messages (#1254).

When enabled, OnlyFans' media-only endpoints (``/users/{id}/posts/medias`` and
``/chats/{id}/media/``) skip text-only posts and messages. Disabled automatically
when text saving (``--text`` or ``--text-only``) or a check command is active,
and callers must skip deleted-post/message detection so previously saved
text-only rows are never flagged as deleted.

Because media-only scans advance the database's newest-post timestamp without
fetching text-only items, each media-only scan records its starting ``after``
in the profile cache. A later ``--text`` or ``--text-only`` run pulls ``after``
back to that recorded start point until a complete full scan covers it.
"""

import logging

import arrow

import ofscraper.utils.cache.cache as cache
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings

log = logging.getLogger("shared")

_CHECK_COMMANDS = frozenset({"post_check", "msg_check", "paid_check", "story_check"})

# (model_id, api.lower()) -> starting `after` of a complete full scan in this process
_full_scans = {}


def _state_key(model_id, api):
    return (model_id, api.lower())


def _cache_key(model_id, api):
    return f"{model_id}_media_only_{api.lower()}_v1_since"


def _text_requested() -> bool:
    current = settings.get_settings()
    return bool(getattr(current, "text", False) or getattr(current, "text_only", False))


def enabled() -> bool:
    """True when the user opted into media-only scans and no text/check mode is active."""
    if not of_env.getattr("MEDIA_ONLY_SCAN"):
        return False
    current = settings.get_settings()
    if getattr(current, "text", False) or getattr(current, "text_only", False):
        return False
    if getattr(current, "command", None) in _CHECK_COMMANDS:
        return False
    return True


def record_scan(model_id, api, after):
    """Record that a media-only scan ran from ``after``, skipping text-only items."""
    _full_scans.pop(_state_key(model_id, api), None)
    key = _cache_key(model_id, api)
    previous = cache.get(key)
    earliest = after if previous is None else min(previous, after)
    cache.set(key, earliest)


def finish_full_scan(model_id, api, after):
    """Note that a complete non-media-only scan finished starting from ``after``."""
    _full_scans[_state_key(model_id, api)] = after


def commit_scan(model_id, api):
    """Clear the media-only rescan marker once a full scan covering it is saved."""
    scan_after = _full_scans.pop(_state_key(model_id, api), None)
    if scan_after is None:
        return
    key = _cache_key(model_id, api)
    recorded = cache.get(key)
    if recorded is not None and scan_after <= recorded:
        cache.set(key, None)


def adjust_after(model_id, api, after):
    """Pull ``after`` back to any earlier media-only scan start when saving text."""
    if not _text_requested():
        return after
    if getattr(settings.get_settings(), "after", None) is not None:
        return after
    rescan = cache.get(_cache_key(model_id, api))
    if rescan is None or rescan >= after:
        return after
    log.info(
        f"{api}: an earlier media-only scan skipped text-only items, rescanning from "
        f"{arrow.get(rescan).format(of_env.getattr('API_DATE_FORMAT'))}"
    )
    return rescan
