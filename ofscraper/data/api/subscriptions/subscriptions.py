r"""
 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/
"""

import asyncio
import logging
import threading
import traceback
from urllib.parse import parse_qs, urlsplit

import ofscraper.classes.of.fields as fields
import ofscraper.data.api.subscriptions.common as common
import ofscraper.managers.manager as manager
import ofscraper.utils.events as events
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.utils.context.run_async import run
from ofscraper.utils.live.updater import userlist

log = logging.getLogger("shared")
MAX_EMPTY_PAGES = 5
_PARALLEL_WINDOW = 8

_progress_lock = threading.Lock()
_progress_loaded = 0
_progress_total = 0
_progress_active = False


def begin_progress(total: int) -> None:
    """Start tracking live creator-fetch progress for subscribers (e.g. TUI)."""
    global _progress_loaded, _progress_total, _progress_active
    with _progress_lock:
        _progress_loaded = 0
        _progress_total = max(0, int(total or 0))
        _progress_active = True
        total_now = _progress_total
    events.emit_sync("creators_progress", loaded=0, total=total_now)


def report_progress(delta: int) -> None:
    """Increment the loaded creator count and emit a ``creators_progress`` event."""
    global _progress_loaded
    if delta <= 0:
        return
    with _progress_lock:
        if not _progress_active:
            return
        _progress_loaded += delta
        loaded = min(_progress_loaded, _progress_total) if _progress_total else _progress_loaded
        total = _progress_total
    events.emit_sync("creators_progress", loaded=loaded, total=total)


def end_progress() -> None:
    """Stop tracking creator-fetch progress."""
    global _progress_active
    with _progress_lock:
        _progress_active = False


@run
async def get_subscriptions(subscribe_count, account="active"):
    task1 = userlist.add_overall_task(
        f"Getting your {account} subscriptions (this may take awhile)..."
    )
    async with manager.Manager.session.aget_subscription_session(
        sem_count=of_env.getattr("SUBSCRIPTION_SEMS"),
    ) as c:
        if account == "active":
            out = await activeHelper(subscribe_count, c)
        else:
            out = await expiredHelper(subscribe_count, c)
    userlist.remove_overall_task(task1)
    log.debug(f"Total {account} subscriptions found {len(out)}")
    return out


@run
async def get_all_subscriptions(subscribe_count, account="active"):
    if account == "active":
        return await get_all_activive_subscriptions(subscribe_count)
    else:
        return await get_all_expired_subscriptions(subscribe_count)


async def get_all_activive_subscriptions(subscribe_count):
    async with manager.Manager.session.aget_subscription_session(
        sem_count=of_env.getattr("SUBSCRIPTION_SEMS"),
    ) as c:
        # Pass the generator function as a list to the orchestrator
        return await process_task([scrape_subscriptions_active(c, strict=True)], "active")


async def get_all_expired_subscriptions(subscribe_count):
    async with manager.Manager.session.aget_subscription_session(
        sem_count=of_env.getattr("SUBSCRIPTION_SEMS"),
    ) as c:
        return await process_task([scrape_subscriptions_disabled(c, strict=True)], "expired")


def _list_keys_for_account(account: str) -> tuple[str, ...]:
    if account == "expired":
        return ("OFSCRAPER_EXPIRED_LIST", "OFSCRAPER_EXPIRED_LIST_ALT")
    return ("OFSCRAPER_ACTIVE_LIST", "OFSCRAPER_ACTIVE_LIST_ALT")


def is_subscription_list_enabled(account: str = "active") -> bool:
    reserved = [
        of_env.getattr("OFSCRAPER_RESERVED_LIST"),
        of_env.getattr("OFSCRAPER_RESERVED_LIST_ALT"),
    ]
    scoped = [of_env.getattr(key) for key in _list_keys_for_account(account)]
    try:
        black_list = common.get_black_list_helper() or ()
        user_list = common.get_user_list_helper() or ()
    except AttributeError:
        return False
    if any(x in black_list for x in reserved) or any(x in black_list for x in scoped):
        return False
    return any(x in user_list for x in reserved) or any(x in user_list for x in scoped)


async def _fetch_subscription_page(c, endpoint_key, label, offset, *, strict=False):
    url = of_env.getattr(endpoint_key).format(offset)
    try:
        log.debug(f"usernames {label} offset {offset}")
        async with c.requests_async(url=url) as r:
            if not (200 <= r.status < 300):
                log.debug(f"Subscription API Error: {r.status}")
                if strict:
                    raise RuntimeError(f"{label} subscriptions: HTTP {r.status}")
                return [], False, 0

            response = await r.json_()
            if not isinstance(response, dict):
                log.debug(
                    f"Subscription API returned unexpected format (not a dict) for {url}"
                )
                if strict:
                    raise RuntimeError(
                        f"{label} subscriptions: unexpected response format"
                    )
                return [], False, 0

            subs = response.get("list")
            if subs is None:
                subs = []
            elif not isinstance(subs, list):
                log.debug(
                    f"Subscription API returned unexpected list format for {url}"
                )
                if strict:
                    raise RuntimeError(
                        f"{label} subscriptions: unexpected response format"
                    )
                return [], False, 0
            if subs:
                fields.warn_missing(subs, fields.MODEL)
                log.debug(
                    f"{label} subscriptions offset {offset}: usernames found -> {list(map(lambda x: x.get('username'), subs))}"
                )
            has_more = response.get("hasMore") is True
            step = _subscription_page_step(url, len(subs))
            return subs, has_more, step
    except asyncio.TimeoutError:
        log.debug(f"Task timed out {url}")
        if strict:
            raise
        return [], False, 0
    except Exception:
        if strict:
            raise
        log.traceback_(traceback.format_exc())
        return [], False, 0


async def _scrape_subscriptions_parallel(c, endpoint_key, label, subscribe_count, *, strict=False):
    """Fetch known offset pages concurrently in bounded windows (throttled by
    the session semaphore), stopping as soon as ``hasMore`` is false and
    cancelling sibling tasks on error, then continue sequentially if the last
    window still reports ``hasMore``."""
    url0 = of_env.getattr(endpoint_key).format(0)
    step = _subscription_page_step(url0, 10)
    if step <= 0 or subscribe_count <= step:
        async for batch in _scrape_subscriptions(c, endpoint_key, label, offset=0, strict=strict):
            yield batch
        return

    offsets = list(range(0, subscribe_count, step))
    last_has_more = False
    for start in range(0, len(offsets), _PARALLEL_WINDOW):
        window = offsets[start : start + _PARALLEL_WINDOW]

        async def _fetch_indexed(idx: int, off: int):
            subs, has_more, page_step = await _fetch_subscription_page(
                c, endpoint_key, label, off, strict=strict
            )
            if subs:
                report_progress(len(subs))
            return idx, subs, has_more, page_step

        ordered: list[tuple[list, bool] | None] = [None] * len(window)
        tasks = [asyncio.create_task(_fetch_indexed(i, off)) for i, off in enumerate(window)]
        try:
            for fut in asyncio.as_completed(tasks):
                idx, subs, has_more, _ = await fut
                ordered[idx] = (subs, has_more)
        finally:
            pending = [t for t in tasks if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        window_ended = False
        for entry in ordered:
            if entry is None:
                continue
            subs, has_more = entry
            if subs:
                yield subs
            last_has_more = has_more
            if not has_more:
                window_ended = True
                break
        if window_ended:
            break

    if last_has_more:
        next_offset = offsets[-1] + step
        async for batch in _scrape_subscriptions(
            c, endpoint_key, label, offset=next_offset, strict=strict
        ):
            yield batch


async def _subscription_helper(
    c, list_keys, scrape_fn, account, *, strict=False, subscribe_count=0, endpoint_key=None
):
    if not is_subscription_list_enabled(account):
        return []
    if (
        endpoint_key
        and isinstance(subscribe_count, int)
        and subscribe_count > 0
        and scrape_fn in (scrape_subscriptions_active, scrape_subscriptions_disabled)
    ):
        gen = _scrape_subscriptions_parallel(
            c, endpoint_key, account, subscribe_count, strict=True
        )
    else:
        gen = scrape_fn(c, strict=True)
    return await process_task([gen], account, strict=strict)


async def activeHelper(subscribe_count, c, *, strict=False):
    return await _subscription_helper(
        c,
        ("OFSCRAPER_ACTIVE_LIST", "OFSCRAPER_ACTIVE_LIST_ALT"),
        scrape_subscriptions_active,
        "active",
        strict=strict,
        subscribe_count=subscribe_count,
        endpoint_key="subscriptionsActiveEP",
    )


async def expiredHelper(subscribe_count, c, *, strict=False):
    return await _subscription_helper(
        c,
        ("OFSCRAPER_EXPIRED_LIST", "OFSCRAPER_EXPIRED_LIST_ALT"),
        scrape_subscriptions_disabled,
        "expired",
        strict=strict,
        subscribe_count=subscribe_count,
        endpoint_key="subscriptionsExpiredEP",
    )


def _warn_not_loaded(account, found, error):
    what = (
        f"The list of {account} subscriptions is incomplete: loading stopped after {found} creators"
        if found
        else f"Your {account} subscriptions couldn't be loaded"
    )
    log.warning(f"{what}. {common.why_it_failed(error)}")


async def process_task(generators, account, *, strict=False):
    """Keep the first record for each creator.

    In strict mode, raise page errors. Otherwise keep the records already received
    and warn that the account's ("active" or "expired") list isn't complete.
    """
    output = []
    seen = set()
    for gen in generators:
        try:
            async for batch in gen:
                for user in batch or ():
                    if user["id"] not in seen:
                        seen.add(user["id"])
                        output.append(user)
        except Exception as E:
            if strict:
                raise
            _warn_not_loaded(account, len(output), E)
            log.traceback_(traceback.format_exc())
            continue
    return output


def _subscription_page_step(url, count):
    try:
        step = int(parse_qs(urlsplit(url).query).get("limit", [count])[0])
    except (TypeError, ValueError):
        return count
    return step if step > 0 else count


async def _scrape_subscriptions(c, endpoint_key, label, offset=0, *, strict=False):
    current_offset = offset
    empty_pages = 0
    while True:
        subs, has_more, step = await _fetch_subscription_page(
            c, endpoint_key, label, current_offset, strict=strict
        )
        if subs:
            empty_pages = 0
            report_progress(len(subs))
            yield subs
        else:
            empty_pages += 1
            if empty_pages >= MAX_EMPTY_PAGES:
                log.debug(
                    f"{label} subscriptions offset {current_offset}: paging stopped after {empty_pages} consecutive empty pages"
                )
                break

        if not has_more or step <= 0:
            break
        current_offset += step


async def scrape_subscriptions_active(c, offset=0, strict=False):
    """
    Async Generator Worker Loop for active subscriptions.
    Yields batches page-by-page. With ``strict``, a failed request raises
    instead of ending the list, so an empty list and a failed one differ.
    """
    gen = _scrape_subscriptions(
        c, "subscriptionsActiveEP", "active", offset=offset, strict=strict
    )
    try:
        async for batch in gen:
            yield batch
    finally:
        await gen.aclose()


async def scrape_subscriptions_disabled(c, offset=0, *, strict=False):
    """
    Async Generator Worker Loop for expired subscriptions.
    Yields batches page-by-page.
    """
    gen = _scrape_subscriptions(
        c, "subscriptionsExpiredEP", "expired", offset=offset, strict=strict
    )
    try:
        async for batch in gen:
            yield batch
    finally:
        await gen.aclose()
