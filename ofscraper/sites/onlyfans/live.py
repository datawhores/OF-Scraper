"""Record OnlyFans livestreams (``--live`` / ``--live-watch``).

Based on the Live Stream Monitor plugin by cjb900 (cjb900/OF-Scraper-GUI).

OnlyFans livestreams are WebRTC (Agora), not an HLS playlist ffmpeg could
read. A recording joins the stream's Agora channel directly and saves the
broadcaster's video and sound as they arrive (see ``live_agora``), and ffmpeg
turns the finished recording into an MP4.

cjb900's plugin is where OnlyFans recording here started: who is live and the
still-live check come from it, and its recorder, which captured the stream page
in a browser, was the one used until ``live_agora`` replaced it.

- **Who is live:** an active subscription with ``hasStream`` set, from the
  same subscriptions list the scraper reads. Creators chosen with ``-u`` and
  the individual search are asked one by one with the still-live check, up
  to ``LIVE_INDIVIDUAL_MAX`` of them, as are chosen creators who aren't
  active subscriptions.
- **Still live:** ``users/{username}/streams/active``.
- **Sooner:** with ``--live-watch``, OnlyFans' own socket says when a stream
  starts, and that creator is checked straight away (see ``live_start``). Its
  push notification makes the watcher check too (see ``live_push``).

Recordings go to
``{save_location}/OnlyFans/{username}/Livestreams/{username}_{YYYYMMDD_HHMMSS}_live.mp4``.
The watcher, the Ctrl+C handling and the options are shared with Fansly
(``ofscraper.utils.live.runtime``).
"""

import asyncio
import contextvars
import datetime
import logging
import pathlib
from urllib.parse import quote

import ofscraper.managers.manager as manager
import ofscraper.utils.config.data as config_data
import ofscraper.utils.events as events
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths
import ofscraper.utils.system.ffmpeg as ffmpeg_finder
from ofscraper.sites.onlyfans import (
    download_new,
    live_agora,
    live_chat,
    live_push,
    live_start,
    mark_read,
    site_socket,
)
from ofscraper.sites.onlyfans.watch_list import WatchList
from ofscraper.utils import username_match
from ofscraper.utils.live import runtime as shared

log = logging.getLogger("shared")

PUSH_FILE = "live_push.json"  # in the profile folder

_TARGET_CACHE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "_onlyfans_live_target_cache", default=None
)
_WATCHER: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "_onlyfans_live_watcher", default=None
)


def _check_concurrency() -> int:
    return max(1, int(of_env.getattr("LIVE_CHECK_CONCURRENCY")))


def _stream_active_url(username: str) -> str:
    return of_env.getattr("STREAM_ACTIVE_URL").format(quote(username, safe=""))


def live_subscriptions(pages: list) -> list:
    """Subscriptions currently streaming from scraped active-subscription pages."""
    out = []
    seen = set()
    for page in pages or ():
        for user in page or ():
            if not isinstance(user, dict) or not user.get("hasStream"):
                continue
            username = user.get("username")
            uid = user.get("id")
            if uid is None and username:
                # the same key all_subscriptions and merge_targets give it
                uid = username.lower()
            if uid is None or not username or uid in seen:
                continue
            seen.add(uid)
            out.append({"accountId": uid, "username": username})
    return out


def all_subscriptions(pages: list) -> list:
    """All subscriptions from scraped active-subscription pages."""
    out = []
    seen = set()
    for page in pages or ():
        for user in page or ():
            if not isinstance(user, dict):
                continue
            username = user.get("username")
            uid = user.get("id")
            if not username:
                continue
            seen_key = uid if uid is not None else username.lower()
            if seen_key in seen:
                continue
            seen.add(seen_key)
            out.append({"accountId": uid, "username": username})
    return out


def stream_is_active(payload):
    """True / False if OnlyFans' streams/active response says live/ended; None if invalid."""
    if not isinstance(payload, dict):
        return None
    if payload.get("isFinished"):
        return False
    return bool(payload.get("isActive"))


async def still_live(c, username):
    """True / False from OnlyFans; None when the check fails."""
    try:
        async with c.requests_async(url=_stream_active_url(username), is_answer=live_agora.is_over) as r:
            if r.status in (403, 404):
                return False
            if not (200 <= r.status < 300):
                return None
            return stream_is_active(await r.json_())
    except Exception as e:
        log.debug(f"{username}: live check failed: {e}")
        return None


async def active_stream(c, username) -> dict:
    """The creator's current stream as OnlyFans describes it; empty when it doesn't."""
    try:
        async with c.requests_async(url=_stream_active_url(username), is_answer=live_agora.is_over) as r:
            data = await r.json_() if 200 <= r.status < 300 else None
            return data if isinstance(data, dict) else {}
    except Exception as e:
        log.debug(f"{username}: couldn't read the stream's details: {e}")
        return {}


async def _price_to_join(c, username) -> str | None:
    """What a stream that isn't paid for costs, from the site; None when that
    isn't why it can't be joined, or the site doesn't say."""
    data = await active_stream(c, username)
    # not canJoin: that one is about streaming together with the creator
    if data.get("isOpened") is not False or not float(data.get("price") or 0) > 0:
        return None
    return f"{float(data['price']):.2f}".removesuffix(".00")


# how often the view count is read while a stream is recorded: OnlyFans gives none once it's over
_LOOK_EVERY = 300


class _Recorded:
    """The stream being recorded, told from one the creator starts after it."""

    def __init__(self, c, username, chat=None):
        self._session, self._username, self._chat = c, username, chat
        self.next_started = False
        self._ended = None
        # alongside joining, which it mustn't hold up
        self._asked = asyncio.ensure_future(self._ask())
        self._latest = {}
        self._looking = asyncio.ensure_future(self._keep_looking())

    async def details(self) -> dict:
        return await self._asked

    async def _ask(self) -> dict:
        """The stream that's on when recording begins."""
        stream = await active_stream(self._session, self._username)
        if self._chat:
            self._chat.details(stream)
        return stream

    async def _look(self) -> dict:
        """The stream that's on now; kept when it's still the recorded one."""
        now = await active_stream(self._session, self._username)
        if now.get("id") is not None and now["id"] == (await self.details()).get("id"):
            self._latest = now
            if self._chat:
                self._chat.details(now)
        return now

    async def _keep_looking(self):
        following = None
        try:
            stream_id = (await self.details()).get("id")
            if self._chat and stream_id:
                following = asyncio.create_task(self._chat.follow(self._session, stream_id))
            while True:
                await asyncio.sleep(live_chat.LOOK_EVERY if self._chat else _LOOK_EVERY)
                await self._look()
        finally:
            if following:
                following.cancel()

    def ended(self, when: float):
        """The last picture or sound came then; the recorder waited for more after it."""
        self._ended = datetime.datetime.fromtimestamp(when, datetime.timezone.utc).isoformat()
        if self._chat:
            self._chat.ended = when

    def over(self):
        """Nothing is recorded any more."""
        self._looking.cancel()

    async def same(self) -> bool:
        """False once another stream is on. Without an answer it's taken for the same."""
        before = (await self.details()).get("id")
        now = (await self._look()).get("id")
        self.next_started = None not in (before, now) and before != now
        return not self.next_started

    async def save(self, account_id, files: list, stopped: bool, chat=None):
        """Save the stream's details in the creator's database, as a post's are. Never
        raises: the recording is what matters.

        Read while it's on, and once more now: OnlyFans has nothing more to say about a
        stream that's over (streams/{id} answers 404). Its length is the recording's."""
        ended = self._ended or datetime.datetime.now(datetime.timezone.utc).isoformat()
        try:
            details = await self.details()
            if not details.get("id"):
                log.debug(f"{self._username}: no stream details to save")
                return
            now = {} if self.next_started else await self._look()
            now = now if now.get("id") == details["id"] else {}
            details = {**details, **self._latest}
            # recording can stop before the stream does: then when it ends isn't known
            still_on = (stopped and not self.next_started) or stream_is_active(now)
            finished = details.get("finishedAt") or (None if still_on else ended)
            # a thread: the backup of an existing database is a plain file copy
            await asyncio.to_thread(
                lambda: asyncio.run(
                    _save_details(details, finished, _length(files), int(account_id), self._username, chat)
                )
            )
        except Exception as e:
            log.warning(f"{self._username}: couldn't save the livestream's details in the database: {e}")
            log.debug(f"{self._username}: saving the livestream's details failed:", exc_info=True)


def _length(files) -> int | None:
    """How long the recording is, in seconds; None when its files don't say."""
    import av

    total = 0
    for path in files:
        try:
            with av.open(str(path)) as video:
                total += (video.duration or 0) / av.time_base
        except (OSError, av.FFmpegError) as e:
            log.debug(f"couldn't read the length of {path.name}: {e}")
    return round(total) or None


async def _save_details(details: dict, finished, duration, model_id: int, username: str, chat=None):
    import ofscraper.classes.of.posts as posts_
    import ofscraper.db.operations as operations
    import ofscraper.db.operations_.livestream_chat as livestream_chat
    import ofscraper.db.operations_.livestreams as livestreams

    # the text is cleaned as a post's is; rawDescription is the one without HTML
    text = details.get("rawDescription") or details.get("description") or ""
    post = posts_.Post({"id": details["id"], "rawText": text, "text": text}, model_id, username, "streams")
    await operations.table_init_create(model_id=model_id, username=username)
    price = details.get("price") or 0
    await livestreams.save_livestream(
        details["id"], post.db_text, price, not price or details.get("isOpened") is not False,
        details.get("startedAt"), finished, duration=duration, views_count=details.get("viewsCount"),
        model_id=model_id, username=username,
    )
    if chat:
        await livestream_chat.save_livestream_chat(
            details["id"], *chat.records(), model_id=model_id, username=username)


async def _list_members(names, *, require_all=False) -> list:
    from ofscraper.data.api.subscriptions.lists import members_for_names

    return await members_for_names(names, require_all=require_all)


async def _fetch_models(c, cache: dict, names=None) -> list:
    """The creators to choose targets from: ``names`` looked up one by one, or
    else the active and expired subscriptions and the members of the lists
    chosen with --user-list. Read like the scraper's retriever does, but
    without its screen updates or its subscriber count request, which would
    hold up this loop. The creators a list names are kept for _direct_targets."""
    import ofscraper.data.api.subscriptions.individual as individual
    import ofscraper.data.api.subscriptions.subscriptions as subscriptions
    from ofscraper.classes.of.models import Model
    from ofscraper.managers.model import ModelManager

    if names is not None:
        return [Model(x) for x in await individual.get_subscription(list(names))]
    chosen = ModelManager.user_lists()
    members = await _list_members(chosen - ModelManager.built_in_lists("RESERVED", "ACTIVE", "EXPIRED"))
    expired = await subscriptions.expiredHelper(None, c, strict=True)
    named = members + (expired if chosen & ModelManager.built_in_lists("EXPIRED") else [])
    cache["named_ids"] = {u.get("id") for u in named}
    found = await subscriptions.activeHelper(None, c, strict=True) + expired
    return [Model(x) for x in found + members]


async def _resolve_target_creators(usernames, excluded, all_users: bool, has_filters: bool, models, cache: dict):
    """Choose the target creators from ``models``, returning (targets,
    initially_live_ids, unresolved). ``unresolved`` lists the -u names no
    creator came back for, or is None when no creator came back at all. A
    creator on a ``--black-list`` list counts as found and left out."""
    import ofscraper.utils.settings as settings

    if all_users:
        unresolved = None if not models else []
    else:
        names = [usernames] if isinstance(usernames, str) else list(usernames or [])
        _, unresolved = username_match.select_models(models or [], names)
    if "blacklist_ids" not in cache:
        black = getattr(settings.get_settings(), "blacklist", None)
        # as the scraper does: a missing exclusion list is an error, and IDs
        # compare as text
        cache["blacklist_ids"] = {
            str(u.get("id")) for u in await _list_members(black, require_all=True)
        }
    models = [m for m in models or () if str(m.id) not in cache["blacklist_ids"]]
    if has_filters and models:
        mm = getattr(manager.Manager, "model_manager", None)
        if mm is None:
            from ofscraper.managers.model import ModelManager

            mm = ModelManager()
        models = mm.filter_models(models)

    # the scraper's matcher: a renamed creator also matches the name it was looked up as (#662)
    wanted = username_match.username_keys(None if all_users else usernames)
    skip = username_match.username_keys(excluded)
    targets, initially_live = [], set()
    for m in models or ():
        if username_match.model_matches(m, skip):
            continue
        if wanted and "all" not in wanted and not username_match.model_matches(m, wanted):
            continue
        target = {"accountId": m.id, "username": m.name}
        looked_up_as = m.model.get("looked_up_as")
        if looked_up_as:
            target["looked_up_as"] = list(looked_up_as)
        targets.append(target)
        if m.model.get("hasStream"):
            initially_live.add(m.id)
    return targets, initially_live, unresolved


async def _look_up_names(c, names, excluded, has_filters: bool, cache: dict):
    """Look up -u names one by one: (targets, initially_live_ids, unresolved)."""
    models = await _fetch_models(c, cache, names)
    return await _resolve_target_creators(names, excluded, False, has_filters, models, cache)


async def _lookup_due_names(c, names, excluded, has_filters: bool, cache: dict, misses: dict, poll: int):
    """Look up only the names due on ``poll`` and update ``misses``.

    Returns ``(due, targets, initial_live, unresolved)``.
    """
    due = [n for n in names if shared.lookup_due(misses, n, poll)]
    skipped = [n for n in names if n not in due]
    if not due:
        return [], [], set(), skipped
    targets, initial_live, missing = await _look_up_names(c, due, excluded, has_filters, cache)
    shared.count_misses(misses, due, missing)
    return due, targets, initial_live, skipped + missing


# the name the lookups of all subscriptions are counted under for the backoff
_ALL = "the creator list"


def _emit_backoffs(cache: dict, *more_caches) -> None:
    """Show the -u names OnlyFans' lookups miss in the TUI's All filter."""
    sources = [
        (c.get("misses") or {}, c.get("poll", 0)) for c in (cache, *more_caches) if c
    ]
    shared.emit_lookup_backoffs(
        "onlyfans", sources, cache.setdefault("_backoff_shown", set()), skip=(_ALL,)
    )


def _clear_backoffs(cache: dict) -> None:
    """Clear the missing and backed-off rows shown before: no name is
    looked up on this poll."""
    shared.emit_lookup_backoffs("onlyfans", [], cache.setdefault("_backoff_shown", set()))


async def _update_targets(
    c,
    cache: dict,
    usernames,
    excluded,
    all_users: bool,
    has_filters: bool,
    by_name: bool,
    refresh: bool = False,
) -> set:
    """Look up the target creators into ``cache["targets"]``: all of them on the
    first poll (the -u names one by one with ``by_name``, else from the
    subscription lists), then on later polls the ones a failed lookup left
    out, so one failure doesn't leave a creator unwatched all session.
    With ``refresh`` (--refresh-users, when ``shared.refresh_due`` says so) the
    targets are looked up again and replace the ones held, while names that
    missed 3+ times still back off to every 10th poll.
    Returns the ids the lookup saw live."""
    # the cache is filled only after a lookup succeeds: one that raised leaves
    # it as it was, so the next poll looks up everything again
    cache["poll"] = poll = cache.get("poll", 0) + 1
    misses = cache.setdefault("misses", {})
    if "targets" not in cache or cache.get("unresolved") is None or refresh:
        # a lookup that keeps finding no creators at all is made less often too
        if (
            "targets" in cache
            and cache.get("unresolved") is None
            and not shared.lookup_due(misses, _ALL, poll)
        ):
            return set()
        if refresh:
            cache.pop("blacklist_ids", None)
            cache.pop("named_ids", None)
        names = None if all_users else ([usernames] if isinstance(usernames, str) else list(usernames))
        if by_name:
            _, targets, initial_live, unresolved = await _lookup_due_names(
                c, names, excluded, has_filters, cache, misses, poll
            )
        else:
            models = await _fetch_models(c, cache, None)
            targets, initial_live, unresolved = await _resolve_target_creators(
                usernames, excluded, all_users, has_filters, models, cache
            )
            # -u names the lists don't have, such as a creator's old name, are
            # looked up one by one, as the scraper does (#662)
            if unresolved:
                _, more, more_live, unresolved = await _lookup_due_names(
                    c, unresolved, excluded, has_filters, cache, misses, poll
                )
                targets, initial_live = targets + more, initial_live | more_live
            if names:
                for n in names:
                    if n not in (unresolved or ()):
                        misses.pop(n, None)
            shared.count_misses(misses, [_ALL], [_ALL] if unresolved is None else [])
    elif cache["unresolved"]:
        # a name that keeps missing (a typo, a deleted account) is asked less often
        due, targets, initial_live, unresolved = await _lookup_due_names(
            c, cache["unresolved"], excluded, has_filters, cache, misses, poll
        )
        if not due:
            return set()
    else:
        return set()

    if refresh:
        cache["targets"] = {t["accountId"]: t for t in targets}
    else:
        cache.setdefault("targets", {}).update({t["accountId"]: t for t in targets})
    cache["unresolved"] = unresolved
    if unresolved is None or unresolved:
        missing = "the creator list" if unresolved is None else ", ".join(map(str, unresolved))
        import ofscraper.utils.settings as settings

        again = "; trying again on the next check" if getattr(settings.get_settings(), "live_watch", False) else ""
        (log.debug if cache.get("warned") else log.warning)(
            f"Could not look up {missing} to check for livestreams{again}"
        )
        cache["warned"] = True
    elif not cache["targets"]:
        log.warning("No matching creators found to check for livestreams.")
    return initial_live


select_streams = shared.select_streams


async def _check_targets_concurrently(check_session, targets, initial_live: set, cache=None) -> list:
    """Check cached targets concurrently on the single-attempt session.

    A check that fails counts as offline; that is warned about once until
    the checks work again (``cache`` keeps the streak across polls)."""
    sem = asyncio.Semaphore(_check_concurrency())
    failed = []

    async def check_one(target):
        if target["accountId"] in initial_live:
            return target
        async with sem:
            answer = await still_live(check_session, target["username"])
        if answer is None:
            failed.append(target["username"])
        return target if answer else None

    results = await asyncio.gather(
        *(check_one(t) for t in targets),
        return_exceptions=True,
    )
    shared.warn_streak(cache if cache is not None else {}, "checks", failed and (
        f"OnlyFans live check failed for {len(failed)} creator(s); "
        "they count as offline until a check works"
    ))
    return [r for r in results if isinstance(r, dict)]


def _individual_max() -> int:
    return max(0, int(of_env.getattr("LIVE_INDIVIDUAL_MAX")))


def _direct_targets(cache: dict, all_users: bool, targets: dict, pages: list, live_ids: set) -> list:
    """The targets to ask one by one this poll: those missing from the active
    list (expired, or only on a user list) that were chosen by name, at most
    LIVE_INDIVIDUAL_MAX of them, taking turns across polls.

    Chosen by name: every target with -u; without it, the members of the
    user's own lists chosen with --user-list, and the expired subscriptions
    with --user-list expired. Other filters choose from the subscriptions, so
    only active subscriptions are watched then. Empty ``pages`` is an account
    with no active subscriptions: a failed read raises before this."""
    named = cache.get("named_ids", set()) if all_users else set(targets)
    if all_users and not named and not cache.get("told"):
        cache["told"] = True
        log.info("Without -u or a user list, only active subscriptions are checked for livestreams")
    listed = {u.get("id") for page in pages for u in page or () if isinstance(u, dict)}
    missing = [
        t for t in targets.values()
        if t["accountId"] in named and t["accountId"] not in listed | live_ids
    ]
    most = _individual_max()
    if len(missing) <= most:
        return missing
    start = cache.get("turn", 0) % len(missing)
    cache["turn"] = start + most
    return (missing + missing)[start:start + most]


def _get_extra_cache(cache: dict, extra, excluded) -> dict:
    extra_cache = cache.setdefault("_extra", {})
    extra_sig = (
        tuple(sorted(username_match.username_keys(extra))),
        tuple(sorted(username_match.username_keys(excluded))),
    )
    if extra_cache.get("_sig") != extra_sig:
        extra_cache.clear()
        extra_cache["_sig"] = extra_sig
    return extra_cache


async def get_online_streams(c, checks=None) -> list:
    import ofscraper.utils.settings as settings
    from ofscraper.data.api.subscriptions.subscriptions import (
        scrape_subscriptions_active,
    )

    s = settings.get_settings()
    opts = shared.options()
    watcher = _WATCHER.get()
    cache = _TARGET_CACHE.get()
    if cache is None:
        cache = {}
    # a name added again with + Add User is looked up on this poll, as on
    # Fansly, instead of waiting out its backoff
    take_readded = getattr(watcher, "take_readded", None)
    for name in take_readded() if take_readded else ():
        for misses in (cache.get("misses"), cache.get("_extra", {}).get("misses")):
            if misses is not None:
                misses.pop(name, None)
    raw_u = opts.get("usernames") if opts.get("usernames") is not None else getattr(s, "usernames", None)
    raw_ex = opts.get("excluded") if opts.get("excluded") is not None else getattr(s, "excluded_username", None)
    if watcher is not None and getattr(watcher, "include_following", None) is not None:
        all_users, extra, usernames, excluded = shared.LiveWatcher.effective_scope(
            watcher, {"usernames": raw_u, "excluded": raw_ex}
        )
        if not all_users and not extra:
            shared.emit_targets("onlyfans")
            _clear_backoffs(cache)
            return []
    else:
        extra = []
        usernames = raw_u
        excluded = raw_ex
        all_users = shared.wants_all_usernames(usernames)
    search_mode = (
        opts.get("username_search")
        if opts.get("username_search") is not None
        else getattr(s, "username_search", None)
    )
    has_filters = shared.has_custom_user_filters(s)
    check_session = checks or c

    # Default when --username is omitted (or ALL) and no custom filters are active:
    # grab every live creator from active subscriptions in batch pages.
    if all_users and not has_filters and not extra:
        pages = [page async for page in scrape_subscriptions_active(c)]
        live = live_subscriptions(pages)
        shared.emit_targets("onlyfans", all_subscriptions(pages), excluded=excluded)
        # no -u names are looked up here, so none is missing
        _clear_backoffs(cache)
        return live

    # --refresh-users: the targets are looked up again now and then, not on
    # every check, which would scan every subscription once a minute
    refresh_users = bool(getattr(s, "refresh_users", False)) and shared.refresh_due(cache)

    if all_users and not has_filters and extra:
        pages = [page async for page in scrape_subscriptions_active(c)]
        live = live_subscriptions(pages)
        extra_cache = _get_extra_cache(cache, extra, excluded)
        extra_live_ids = await _update_targets(
            c, extra_cache, extra, excluded, False, False, True
        )
        extra_targets = extra_cache.get("targets") or {}
        _emit_backoffs(cache, extra_cache)
        seen_ids = {str(x["accountId"]) for x in live}
        to_check = [t for t in extra_targets.values() if str(t["accountId"]) not in seen_ids]
        if to_check:
            extra_online = await _check_targets_concurrently(
                check_session, to_check, extra_live_ids, extra_cache
            )
            for item in extra_online:
                if str(item["accountId"]) not in seen_ids:
                    seen_ids.add(str(item["accountId"]))
                    live.append(item)
        shared.emit_targets(
            "onlyfans",
            all_subscriptions(pages),
            live,
            extra_targets.values(),
            excluded=excluded,
        )
        return live

    sig = (all_users, tuple(sorted(username_match.username_keys(usernames))), tuple(sorted(username_match.username_keys(excluded))))
    # a cache with no signature yet holds nothing from another choice of
    # creators, so only a changed signature empties it
    if cache.get("_sig", sig) != sig:
        # the names shown as missing stay known, so their rows are cleared
        shown = cache.get("_backoff_shown")
        cache.clear()
        if shown is not None:
            cache["_backoff_shown"] = shown
    cache["_sig"] = sig

    # Batch subscription path:
    # - ALL with custom filters (--user-list, price/date filters, etc.)
    # - Explicit --username with -fl (--username-list-search)
    list_mode = all_users or search_mode == "list"
    by_name = not list_mode and (
        search_mode == "individual" or len(username_match.username_keys(usernames)) <= _individual_max()
    )
    initial_live = await _update_targets(
        c, cache, usernames, excluded, all_users, has_filters, by_name, refresh=refresh_users
    )
    targets = cache["targets"]
    extra_cache = None
    extra_initial_live = set()
    extra_targets = {}
    if all_users and has_filters and extra:
        extra_cache = _get_extra_cache(cache, extra, excluded)
        extra_initial_live = await _update_targets(
            c, extra_cache, extra, excluded, False, False, True
        )
        extra_targets = extra_cache.get("targets") or {}

    merged_targets = shared.emit_targets(
        "onlyfans", targets.values(), extra_targets.values(), excluded=excluded
    )
    _emit_backoffs(cache, extra_cache)
    combined_targets = {
        t["accountId"]: t for t in merged_targets if t.get("accountId") is not None
    }
    if not combined_targets:
        return []

    # more creators than LIVE_INDIVIDUAL_MAX: one list scan, not a request per creator
    if list_mode or len(targets) > _individual_max():
        # a failed read fails the poll: it would look like nobody is subscribed
        pages = [page async for page in scrape_subscriptions_active(c, strict=True)]
        live_ids = {s["accountId"] for s in live_subscriptions(pages)} | initial_live | extra_initial_live
        direct = _direct_targets(cache, all_users, targets, pages, live_ids)
        live_ids |= {
            t["accountId"] for t in await _check_targets_concurrently(check_session, direct, set(), cache)
        }
        if extra_targets:
            checked_ids = live_ids | {t["accountId"] for t in direct}
            extra_to_check = [t for t in extra_targets.values() if t["accountId"] not in checked_ids]
            if extra_to_check:
                live_ids |= {
                    t["accountId"]
                    for t in await _check_targets_concurrently(check_session, extra_to_check, set(), extra_cache)
                }
        # the cached target, which keeps the name a renamed creator was looked up as
        return [t for t in combined_targets.values() if t["accountId"] in live_ids]

    # Individual target path (-fi or auto-selected individual search):
    # resolve target accounts once, then poll streams/active concurrently on `checks` (retries=1).
    return await _check_targets_concurrently(check_session, list(combined_targets.values()), initial_live | extra_initial_live, cache)


def recording_path(
    save_location, username: str, when: datetime.datetime | None = None, *, model_id=None, ext="mkv"
) -> pathlib.Path:
    """``{save_location}/OnlyFans/{username}/Livestreams/{username}_{YYYYMMDD_HHMMSS}_live.{ext}``"""
    import ofscraper.classes.placeholder as placeholder

    when = when or datetime.datetime.now(datetime.timezone.utc)
    return placeholder.live_recording_path(
        save_location, shared.folder_name(username), when,
        site_name="OnlyFans", ext=ext, model_id=model_id,
    )


def pushed(watcher):
    """What a push does: the watcher checks who is live now."""

    def check(said: dict):
        # the names of what it holds, not what it says: that names a creator
        log.debug(f"OnlyFans sent a push notification ({', '.join(sorted(map(str, said))) or 'unreadable'}); checking who is live")
        watcher.request_poll()

    return check


def _session_proxy(c) -> str | None:
    return getattr(c, "proxy", None)


async def run(watch: bool, stop: asyncio.Event | None = None):
    """Check once (--live) or watch (--live-watch) and record OnlyFans streams."""
    opts = shared.options()
    save_location = common_paths.get_save_location()
    ffmpeg = ffmpeg_finder.get_ffmpeg() or None
    cache_token = _TARGET_CACHE.set({})
    watcher_token = None

    try:
        # Separate sessions: `c` retries batch list calls; `checks` gets one attempt
        # per live status check so a transient failure doesn't stall polling.
        async with manager.Manager.session.aget_ofsession() as c, \
                manager.Manager.session.aget_ofsession(retries=1) as checks:
            log_poll_state = shared.PollStateLogger("OnlyFans", watch)
            streaks = {}
            handlers = {}  # for each of OnlyFans' own events, what to call

            async def fetch_online():
                live_chat.delete_old()
                try:
                    online = await get_online_streams(c, checks=checks)
                except Exception as e:
                    shared.warn_streak(streaks, "poll", f"OnlyFans livestream check failed: {e}")
                    log.debug("The failed livestream check:", exc_info=True)
                    raise

                shared.warn_streak(streaks, "poll")
                _, _, active_u, active_ex = shared.LiveWatcher.effective_scope(watcher, opts)
                selected = select_streams(online, active_u, active_ex)
                log_poll_state(selected)
                return selected

            def emit(stream, status, **kwargs):
                events.emit_sync(
                    "live_stream",
                    site="onlyfans",
                    account_id=str(stream["accountId"]),
                    username=stream["username"],
                    status=status,
                    **kwargs,
                )

            async def record_streams(stream: dict, stop_event: asyncio.Event, auth: dict, saving: list) -> list:
                """Record what's on, and the streams the creator starts right after it, each in its own file."""
                saved = []
                while True:
                    chat = None
                    # the live screen can turn it on and off
                    if getattr(watcher, "chat_enabled", opts["chat"]):
                        chat = live_chat.StreamChat(stream["accountId"], stream["username"], auth.get("auth_id"),
                                                   shown=bool(opts.get("view") or opts.get("tui")))
                    recorded = _Recorded(checks, stream["username"], chat)
                    try:
                        with site_socket.also(handlers, chat.handlers() if chat else {}):
                            files = await record_stream(stream, stop_event, auth, recorded, chat)
                        if files:
                            saved += files
                            # alongside: the next stream may be on already
                            saving.append(asyncio.ensure_future(
                                recorded.save(stream["accountId"], files, stop_event.is_set(), chat)))
                    except Exception as e:
                        if not saved:
                            raise
                        # the next check tries again, and says why when it still can't
                        log.debug(f"{stream['username']}: couldn't record the next livestream: {e}")
                        return saved
                    finally:
                        recorded.over()
                        await recorded.details()
                    if not recorded.next_started or stop_event.is_set():
                        return saved
                    log.info(f"{stream['username']}: a new livestream started, recording it to its own file")

            async def record_stream(stream: dict, stop_event: asyncio.Event, auth: dict, recorded, chat):
                username = stream["username"]
                out = recording_path(save_location, username, model_id=stream["accountId"])
                emit(stream, "joining", part_path=out, part_num=1, reason="Joining the stream...")
                log.debug(f"Recording OnlyFans livestream for {username} -> {out}")
                return await live_agora.capture(
                    c,
                    username=username,
                    user_id=stream["accountId"],
                    out=out,
                    stop=stop_event,
                    user_agent=auth.get("user_agent"),
                    proxy=_session_proxy(c),
                    account_id=str(stream["accountId"]),
                    same_stream=recorded.same,
                    chat=chat,
                    ended=recorded.ended,
                )

            async def to_mp4(stream: dict, saved: list) -> list:
                if not ffmpeg:
                    log.warning(f"{stream['username']}: ffmpeg wasn't found, so the livestream is kept as {saved[0].suffix}")
                    return saved
                out = []
                for path in saved:
                    emit(stream, "remuxing", part_path=path, part_num=len(out) + 1, reason="Converting to MP4 with ffmpeg...")
                    out.append(await asyncio.to_thread(live_agora.to_mp4, ffmpeg, path) or path)
                return out

            async def record(stream: dict, stop_event: asyncio.Event):
                import ofscraper.utils.auth.file as auth_file

                username = stream["username"]
                auth = auth_file.read_auth()
                saving = []
                try:
                    try:
                        saved = await record_streams(stream, stop_event, auth, saving)
                    finally:
                        await asyncio.gather(*saving)
                    shared.warn_streak(streaks, f"join {stream['accountId']}")
                    if saved:
                        saved = await to_mp4(stream, saved)
                    empty = f"empty {stream['accountId']}"
                    if saved:
                        log.info(f"Finished OnlyFans livestream recording for {username}")
                        streaks[empty] = False
                    elif not stop_event.is_set():
                        # once per creator: the list can go on showing a stream that's over
                        (log.debug if streaks.get(empty) else log.info)(
                            f"{username}: nothing was recorded. OnlyFans lists a livestream but sent no video, "
                            "so it's probably over already or hasn't started yet"
                        )
                        streaks[empty] = True
                    emit(
                        stream,
                        "stopped" if stop_event.is_set() else "ended",
                        part_path=saved[-1] if saved else None,
                        part_num=len(saved) if saved else 1,
                        reason=(
                            "Saved (stopped by user)"
                            if (saved and stop_event.is_set())
                            else (", ".join(p.name for p in saved) if saved else "Ended with no recorded data")
                        ),
                    )
                except live_agora.NotJoined as e:
                    price = await _price_to_join(checks, username)
                    why = f"this stream costs ${price} to join" if price else str(e)
                    # once per creator: --live-watch tries again at every check
                    shared.warn_streak(streaks, f"join {stream['accountId']}",
                                       f"{username}: couldn't join the livestream: {why}")
                    emit(stream, "failed", reason=f"Couldn't join: {why}")
                except Exception as e:
                    log.warning(f"{username}: livestream recording failed: {e}")
                    log.debug(f"{username}: the failed livestream recording:", exc_info=True)
                    emit(stream, "failed", reason=str(e))

            watch_areas = shared.resolve_watch_areas(opts)
            watch_live = (not watch) or ("live" in watch_areas)
            dl_areas = tuple(a for a in ("posts", "messages") if a in watch_areas)

            if watch:
                if watch_live:
                    slots = "1 slot" if opts["max_concurrent"] == 1 else f"{opts['max_concurrent']} slots"
                    log.info(f"Watching OnlyFans livestreams ({opts['interval']}s, {slots})")
                else:
                    log.info(f"Watching OnlyFans for new {' and '.join(dl_areas) or 'content'}...")
            else:
                log.info("Checking for active OnlyFans livestreams...")

            raw_u = opts["usernames"]
            init_names = [raw_u] if isinstance(raw_u, str) else list(raw_u or [])
            watcher = shared.LiveWatcher(
                fetch_online,
                record,
                max_concurrent=opts["max_concurrent"],
                interval=opts["interval"],
                jitter=opts["jitter"],
                once=not watch,
                site="onlyfans",
                chat_enabled=opts["chat"],
                include_following=shared.wants_all_usernames(raw_u),
                extra_usernames=init_names,
                excluded_usernames=opts["excluded"],
            )
            watcher_token = _WATCHER.set(watcher)
            starts = live_start.StreamStarts(watcher, lambda uid: still_live(checks, uid))
            tasks = []
            watched = {}

            def noted(state=None, site=None, targets=None, **_):
                # the creators each check is about, for the muted-notifications note
                if state == "targets" and site == "onlyfans" and targets is not None:
                    watched.clear()
                    watched.update({t["accountId"]: t["username"] for t in targets if t.get("accountId") is not None})

            async def _all_active_creators(session):
                all_cache: dict = {}
                models = await _fetch_models(session, all_cache, None)
                targets, _, _ = await _resolve_target_creators(
                    None, opts["excluded"], True, opts["has_filters"], models, all_cache
                )
                return {
                    str(t["accountId"]): str(t["username"])
                    for t in (targets or ())
                    if t.get("accountId") is not None and t.get("username")
                }

            def _log_task_crash(label: str):
                def _done(task: asyncio.Task) -> None:
                    if task.cancelled():
                        return
                    exc = task.exception()
                    if exc is not None:
                        log.warning(f"OnlyFans {label} watcher stopped unexpectedly: {type(exc).__name__}: {exc}")
                return _done

            if watch:
                import ofscraper.utils.auth.file as auth_file

                if watch_live:
                    handlers[live_start.EVENT] = [starts.on_start]
                ignore_saved = bool(opts.get("watch_ignore_saved_list"))
                read_saved_mark = (lambda config=None: []) if ignore_saved else config_data.get_live_mark_read
                read_saved_dl = (lambda config=None: []) if opts["watch_only_named"] else config_data.get_live_download_new
                # also without any creators yet: the lists in config.json can get some later
                messages = asyncio.Queue()
                takers = handlers.setdefault(mark_read.EVENT, [])
                takers.append(messages.put_nowait)
                chats = WatchList(
                    opts["mark_read"],
                    read_saved_mark,
                    mark_read.NOT_FOUND,
                    all_creators=_all_active_creators,
                )
                marking = asyncio.create_task(mark_read.run(c, chats, messages))
                # should it end early, nothing takes its messages
                marking.add_done_callback(lambda _: takers.remove(messages.put_nowait))
                marking.add_done_callback(_log_task_crash("mark-read"))
                tasks.append(marking)
                if dl_areas:
                    dl_named = list(opts["download_new"])
                    if not dl_named and opts.get("watch_areas"):
                        if shared.wants_all_usernames(raw_u):
                            dl_named = ["all"]
                        elif init_names:
                            dl_named = list(init_names)
                    posters = WatchList(
                        dl_named,
                        read_saved_dl,
                        download_new.NOT_FOUND,
                        all_creators=_all_active_creators,
                    )
                    dl_task = asyncio.create_task(
                        download_new.run(
                            c,
                            posters,
                            handlers,
                            areas=dl_areas,
                            mediatypes=opts.get("mediatypes") or (),
                            since=(
                                download_new.start_time(download_new.START_CLOCK_SKEW)
                                if opts.get("watch_areas")
                                else None
                            ),
                        )
                    )
                    dl_task.add_done_callback(_log_task_crash("download-new"))
                    tasks.append(dl_task)
                sock_task = asyncio.create_task(
                    site_socket.listen(c, handlers, auth_file.read_auth().get("user_agent"), _session_proxy(c))
                )
                sock_task.add_done_callback(_log_task_crash("socket"))
                tasks.append(sock_task)
                if watch_live:
                    events.subscribe("live_poll", starts.on_poll)
                    events.subscribe("live_poll", noted)
                    tasks.append(asyncio.create_task(
                        live_push.listen(c, common_paths.get_profile_path() / PUSH_FILE, pushed(watcher))
                    ))
                    tasks.append(asyncio.create_task(
                        live_push.watch_muted(c, lambda: dict(watched), lambda: bool(watcher.include_following))
                    ))
            try:
                if watch_live:
                    await watcher.run(stop)
                else:
                    events.emit_sync("live_poll", site="onlyfans", state="idle", count=0)
                    stop_ev = stop or asyncio.Event()
                    await stop_ev.wait()
            finally:
                if watch_live:
                    events.unsubscribe("live_poll", starts.on_poll)
                    events.unsubscribe("live_poll", noted)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await starts.close()
    finally:
        if watcher_token is not None:
            _WATCHER.reset(watcher_token)
        _TARGET_CACHE.reset(cache_token)
