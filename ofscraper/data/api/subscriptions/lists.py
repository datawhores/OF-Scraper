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
import contextvars
import logging
import traceback

import ofscraper.managers.manager as manager
import ofscraper.utils.live.screens as progress_utils
import ofscraper.utils.live.updater as progress_updater
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.data.api.common.logs.logs import trace_log_raw, trace_progress_log
from ofscraper.data.api.tasks import collect_pages
from ofscraper.utils.context.run_async import run

log = logging.getLogger("shared")
attempt = contextvars.ContextVar("attempt")
API = "USER_LIST"


@run
async def get_otherlist():
    out = []
    if not any(
        [
            ele
            not in [
                of_env.getattr("OFSCRAPER_RESERVED_LIST"),
                of_env.getattr("OFSCRAPER_RESERVED_LIST_ALT"),
            ]
            for ele in settings.get_settings().userlist or []
        ]
    ):
        return []
    with progress_utils.setup_live("user_list"):
        out.extend(await get_lists())
        out = list(
            filter(
                lambda x: _list_name(x) in (settings.get_settings().userlist or []),
                out,
            )
        )
        log.debug(
            f"User lists found on profile {[_list_name(x) for x in out]}"
        )
    return await get_list_users(out)


def _list_name(row):
    return str(row.get("name") or "").strip().lower()


async def members_for_names(names, *, require_all=False) -> list:
    """Members of custom lists or built-in subscription lists, read strictly."""
    import ofscraper.data.api.subscriptions.subscriptions as subscriptions
    from ofscraper.managers.model import ModelManager

    names = {str(n).strip().lower() for n in names or () if str(n).strip()}
    if not names:
        return []
    reserved = ModelManager.built_in_lists("RESERVED")
    active = bool(names & (reserved | ModelManager.built_in_lists("ACTIVE")))
    expired = bool(names & (reserved | ModelManager.built_in_lists("EXPIRED")))
    custom = names - ModelManager.built_in_lists("RESERVED", "ACTIVE", "EXPIRED")
    chosen = []
    if custom:
        chosen = [row for row in await get_lists(strict=True) if _list_name(row) in custom]
        missing = custom - {_list_name(row) for row in chosen}
        if require_all and missing:
            raise RuntimeError(f"Could not find these lists: {', '.join(sorted(missing))}")
    members = await get_list_users(chosen, strict=True) if chosen else []
    if active or expired:
        async with manager.Manager.session.aget_subscription_session(
            sem_count=of_env.getattr("SUBSCRIPTION_SEMS"),
        ) as c:
            if active:
                async for page in subscriptions.scrape_subscriptions_active(c, strict=True):
                    members.extend(page)
            if expired:
                async for page in subscriptions.scrape_subscriptions_disabled(c, strict=True):
                    members.extend(page)
    return members


@run
async def get_blacklist():
    names = settings.get_settings().blacklist
    if not names:
        return set()
    with progress_utils.setup_live("user_list"):
        members = await members_for_names(names, require_all=True)
    return {member["id"] for member in members}


async def get_lists(*, strict=False):
    output = []
    page_count = 0
    async with manager.Manager.session.aget_subscription_session(
        sem_count=of_env.getattr("SUBSCRIPTION_SEMS"),
    ) as c:
        page_task = progress_updater.userlist.add_overall_task(
            f"UserList Pages Progress: {page_count}", visible=True
        )

        try:
            generator = scrape_for_list(c, strict=strict)
            async for batch in generator:
                page_count += 1
                progress_updater.userlist.update_overall_task(
                    page_task,
                    description=f"UserList Pages Progress: {page_count}",
                )
                output.extend(batch)
        except Exception:
            if strict:
                raise
            log.traceback_(traceback.format_exc())
        finally:
            progress_updater.userlist.remove_overall_task(page_task)

    trace_log_raw("list raw unduped", output)
    log.debug(f"[bold]list name count without dupes[/bold] {len(output)} found")
    return output


def _objects(rows, what, url, *, strict):
    """The rows that are objects. Another kind is left out, or raised when strict."""
    kept = [row for row in rows if isinstance(row, dict)]
    if len(kept) < len(rows):
        log.debug(f"{what}: {len(rows) - len(kept)} rows aren't objects in {url}")
        if strict:
            raise RuntimeError(f"{what}: unexpected response format")
    return kept


def _next_offset(page, current, count, *, strict):
    """Only a final page or a larger offset can finish a request normally."""
    if not page.get("hasMore"):
        return None
    following = page.get("nextOffset")
    # absent or null: the next page starts after this one
    if following is None:
        following = current + count
    if isinstance(following, str) and following.isdecimal():
        following = int(following)
    if type(following) is int and following > current:
        return following
    message = f"Incomplete user list. Paging stopped at offset {current}."
    if strict:
        raise RuntimeError(message)
    log.warning(message)
    return None


async def scrape_for_list(c, offset=0, *, strict=False):
    """
    Async Generator Worker for fetching user lists.
    """
    attempt.set(0)
    current_offset = offset

    while True:
        url = of_env.getattr("listEP").format(current_offset)
        task = None
        try:
            attempt.set(attempt.get(0) + 1)
            task = progress_updater.userlist.add_job_task(
                f" : getting lists offset -> {current_offset}",
                visible=True,
            )
            async with c.requests_async(url=url) as r:
                if strict and not 200 <= r.status < 300:
                    raise RuntimeError(f"user lists: HTTP {r.status}")
                data = await r.json_()
                if not isinstance(data, dict):
                    log.debug(f"User list API returned non-object response for {url}")
                    if strict:
                        raise RuntimeError("user lists: unexpected response format")
                    break
                out_list = data.get("list")
                if out_list is None:
                    out_list = []
                elif not isinstance(out_list, list):
                    log.debug(f"User list API returned unexpected list format for {url}")
                    if strict:
                        raise RuntimeError("user lists: unexpected response format")
                    break
                rows = _objects(out_list, "user lists", url, strict=strict)
                log.debug(
                    f"offset:{current_offset} -> lists names found {[x.get('name') for x in rows]}"
                )
                log.debug(
                    f"offset:{current_offset} -> number of lists found {len(rows)}"
                )
                log.debug(
                    f"offset:{current_offset} -> hasMore value in json {data.get('hasMore','undefined') }"
                )

                trace_log_raw("list names raw", data)

                # YIELD BATCH
                yield rows

                # the offset counts every row the site sent
                current_offset = _next_offset(data, current_offset, len(out_list), strict=strict)
                if current_offset is None:
                    break

        except asyncio.TimeoutError:
            if strict:
                raise
            log.debug(f"Task timed out {url}")
            break
        except Exception:
            if strict:
                raise
            log.traceback_(traceback.format_exc())
            break
        finally:
            # rich task ids start at 0
            if task is not None:
                progress_updater.userlist.remove_job_task(task)


async def get_list_users(lists, *, strict=False):
    async with manager.Manager.session.aget_subscription_session(
        sem_count=of_env.getattr("SUBSCRIPTION_SEMS"),
    ) as c:
        # deduplicated by id below; the workers aren't part of a stop-tracked fetch
        output = await collect_pages(
            [scrape_list_members(c, item, strict=strict) for item in lists],
            "UserList Users Pages Progress",
            key=None,
            progress=progress_updater.userlist,
            create_task=asyncio.create_task,
            strict=strict,
        )

    outdict = {}
    for ele in output:
        outdict[ele["id"]] = ele
    trace_log_raw("raw user data", outdict.values())
    log.debug(f"[bold]users count without dupes[/bold] {len(outdict.values())} found")
    return list(outdict.values())


async def scrape_list_members(c, item, offset=0, *, strict=False):
    """
    Async Generator Worker for fetching members of a specific list.
    """
    attempt.set(0)
    current_offset = offset

    while True:
        url = of_env.getattr("listusersEP").format(item.get("id"), current_offset)
        task = None
        try:
            attempt.set(attempt.get(0) + 1)
            task = progress_updater.userlist.add_job_task(
                f" : offset -> {current_offset} + list name -> {item.get('name')}",
                visible=True,
            )

            async with c.requests_async(url=url) as r:
                if strict and not 200 <= r.status < 300:
                    raise RuntimeError(f"user list members: HTTP {r.status}")
                log_id = f"offset:{current_offset} list:{item.get('name')} =>"
                data = await r.json_()
                if not isinstance(data, dict):
                    log.debug(f"{log_id} returned non-object response for {url}")
                    if strict:
                        raise RuntimeError("user list members: unexpected response format")
                    break
                users = data.get("list")
                if users is None:
                    users = []
                elif not isinstance(users, list):
                    log.debug(f"{log_id} returned unexpected list format for {url}")
                    if strict:
                        raise RuntimeError("user list members: unexpected response format")
                    break

                rows = _objects(users, "user list members", url, strict=strict)
                log.debug(f"{log_id} -> names found {len(rows)}")
                log.debug(
                    f"{log_id} -> hasMore value in json {data.get('hasMore','undefined') }"
                )
                log.debug(
                    f"{log_id} -> nextOffset value in json {data.get('nextOffset','undefined') }"
                )

                name = f"API {item.get('name')}"
                trace_progress_log(name, data, offset=current_offset)

                # YIELD BATCH
                if rows:
                    yield rows

                current_offset = _next_offset(data, current_offset, len(users), strict=strict)
                if current_offset is None:
                    break

        except asyncio.TimeoutError:
            if strict:
                raise
            log.debug(f"Task timed out {url}")
            break
        except Exception:
            if strict:
                raise
            log.traceback_(traceback.format_exc())
            break
        finally:
            # rich task ids start at 0
            if task is not None:
                progress_updater.userlist.remove_job_task(task)
