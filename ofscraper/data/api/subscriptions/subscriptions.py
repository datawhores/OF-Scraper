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
import traceback
from urllib.parse import parse_qs, urlsplit

import ofscraper.classes.of.fields as fields
import ofscraper.data.api.subscriptions.common as common
import ofscraper.managers.manager as manager
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.utils.context.run_async import run
from ofscraper.utils.live.updater import userlist

log = logging.getLogger("shared")
MAX_EMPTY_PAGES = 5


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


async def _subscription_helper(c, list_keys, scrape_fn, account, *, strict=False):
    if not is_subscription_list_enabled(account):
        return []
    return await process_task([scrape_fn(c, strict=True)], account, strict=strict)


async def activeHelper(subscribe_count, c, *, strict=False):
    return await _subscription_helper(
        c,
        ("OFSCRAPER_ACTIVE_LIST", "OFSCRAPER_ACTIVE_LIST_ALT"),
        scrape_subscriptions_active,
        "active",
        strict=strict,
    )


async def expiredHelper(subscribe_count, c, *, strict=False):
    return await _subscription_helper(
        c,
        ("OFSCRAPER_EXPIRED_LIST", "OFSCRAPER_EXPIRED_LIST_ALT"),
        scrape_subscriptions_disabled,
        "expired",
        strict=strict,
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
        url = of_env.getattr(endpoint_key).format(current_offset)
        try:
            log.debug(f"usernames {label} offset {current_offset}")
            async with c.requests_async(url=url) as r:
                if not (200 <= r.status < 300):
                    log.debug(f"Subscription API Error: {r.status}")
                    if strict:
                        raise RuntimeError(f"{label} subscriptions: HTTP {r.status}")
                    break

                response = await r.json_()
                subscriptions = response.get("list", [])

                if subscriptions:
                    empty_pages = 0
                    fields.warn_missing(subscriptions, fields.MODEL)
                    log.debug(
                        f"{label} subscriptions offset {current_offset}: usernames found -> {list(map(lambda x: x.get('username'), subscriptions))}"
                    )
                    yield subscriptions
                else:
                    empty_pages += 1
                    if empty_pages >= MAX_EMPTY_PAGES:
                        log.debug(
                            f"{label} subscriptions offset {current_offset}: paging stopped after {empty_pages} consecutive empty pages"
                        )
                        break

                if response.get("hasMore") is not True:
                    break

                step = _subscription_page_step(url, len(subscriptions))
                if step <= 0:
                    break
                current_offset += step

        except asyncio.TimeoutError:
            log.debug(f"Task timed out {url}")
            if strict:
                raise
            break
        except Exception:
            if strict:
                raise
            log.traceback_(traceback.format_exc())
            break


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
