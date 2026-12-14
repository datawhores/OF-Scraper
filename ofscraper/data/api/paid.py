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

import logging

import ofscraper.data.api.common.logs.strings as common_logs
import ofscraper.main.close.exit_status as exit_status
import ofscraper.managers.manager as manager
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.commands.scraper.actions.download import stop
from ofscraper.data.api.common.check import update_check
from ofscraper.data.api.common.logs.logs import trace_log_raw, trace_progress_log
from ofscraper.data.api.common.offset_pages import PageEnd, offset_paginate
from ofscraper.data.api.tasks import collect_pages
from ofscraper.utils.context.run_async import run

log = logging.getLogger("shared")
API = "Purchased"


@run
@stop.fetching
async def get_paid_posts(username, model_id, c=None):
    tasks = []
    # Create the coroutine; it will return an AsyncGenerator when awaited
    tasks.append(scrape_paid(c, username))
    data = await process_tasks(tasks)
    update_check(data, model_id, None, API)
    return data


async def process_tasks(generators):
    def on_new(new_posts):
        log.debug(
            f"{common_logs.PROGRESS_IDS.format('Paid')} {list(map(lambda x:x['id'],new_posts))}"
        )
        trace_progress_log(f"{API} tasks", new_posts)

    responseArray = await collect_pages(
        generators, "Paid Content Pages Progress", on_new
    )
    trace_log_raw(f"{API} final", responseArray, final_count=True)
    log.debug(common_logs.FINAL_COUNT_POST.format("Paid", len(responseArray)))
    return responseArray


def scrape_paid(c, username, offset=0):
    """A model's purchases, page by page."""
    return offset_paginate(
        c,
        PageEnd(),
        lambda offset: of_env.getattr("purchased_contentEP").format(offset, username),
        lambda offset: f"scrape paid offset -> {offset} username -> {username}",
        offset,
        on_page=lambda data, batch: trace_progress_log(
            f"{API} individual requests", data
        ),
        on_end=lambda end: warn_if_stopped(end, f"Purchased scan for {username}"),
    )


def warn_if_stopped(end, scan):
    # stopping early can leave a model's purchases empty or incomplete, so
    # say so outside debug logs (#34)
    if end.finished:
        return
    verb = "failed" if end.error is not None else "stopped"
    log.warning(
        f"{scan} {verb} at offset {end.offset}: {end.reason}. "
        "Purchases may be incomplete."
    )
    exit_status.record(exit_status.PARTIAL)


def paid_usernames():
    """The --username names --scrape-paid reads purchases for, or None when
    it reads every creator's (no --username, or ALL)."""
    raw = getattr(settings.get_settings(), "usernames", None)
    if isinstance(raw, str):
        raw = [raw]
    names = list(dict.fromkeys(str(u).strip() for u in (raw or []) if str(u).strip()))
    if not names or any(name.upper() == "ALL" for name in names):
        return None
    return names


@run
@stop.fetching
async def get_all_paid_posts():
    async with manager.Manager.session.aget_ofsession(
        sem_count=of_env.getattr("SCRAPE_PAID_SEMS"),
    ) as c:
        names = paid_usernames()
        if names:
            # OnlyFans filters purchases by creator, so only these are read
            # instead of every purchase on the account (#941)
            log.info(f"Scraping purchases from {len(names)} creator(s) given with --username")
            data = await process_tasks_by_username(c, names)
        else:
            tasks = await create_tasks_scrape_paid(c)
            data = await process_tasks_all_paid(tasks)
        return create_all_paid_dict(data)


async def process_tasks_by_username(c, names):
    """Each named creator's purchases, read side by side; a name with none
    is reported, since it is most often a typo or a creator bought nothing
    from."""

    async def counted(name):
        count = 0
        async for page in scrape_paid(c, name):
            count += len(page)
            yield page
        if not count:
            log.warning(f"No purchases found from {name}")

    output = await collect_pages(
        [counted(name) for name in names],
        "[Scrape Paid] Pages Progress",
        lambda batch: trace_progress_log(f"{API} by username tasks", batch),
        key=None,
    )
    trace_log_raw(f"{API} by username final", output, final_count=True)
    stop.check()
    return output


async def create_tasks_scrape_paid(c):
    """
    Creates parallel workers for scraping all paid content.
    Returns a list of coroutines (not tasks yet) to be scheduled.
    """
    min_posts = 80
    tasks = []
    allpaid = cache.get("purchased_all", default=[])

    if len(allpaid) > min_posts:
        splitArrays = [i for i in range(0, len(allpaid), min_posts)]
        for i in range(0, len(splitArrays) - 1):
            tasks.append(scrape_all_paid(c, required=min_posts, offset=splitArrays[i]))
        tasks.append(scrape_all_paid(c, offset=splitArrays[-1], required=None))
    else:
        tasks.append(scrape_all_paid(c))
    return tasks


async def process_tasks_all_paid(generators):
    # every purchase is kept, repeats included
    output = await collect_pages(
        generators,
        "[Scrape Paid] Pages Progress",
        lambda batch: trace_progress_log(f"{API} all users tasks", batch),
        key=None,
    )
    trace_log_raw(f"{API} all users final", output, final_count=True)
    stop.check()
    cache.set(
        "purchased_all",
        list(map(lambda x: x.get("id"), output)),
        expire=of_env.getattr("RESPONSE_EXPIRY"),
    )
    return output


def scrape_all_paid(c, offset=0, required=None):
    """Every model's purchases, page by page, from ``offset``; with
    ``required``, stop once that many have been read."""
    retrieved = 0

    def enough(batch):
        nonlocal retrieved
        retrieved += len(batch)
        return required is not None and retrieved >= required

    return offset_paginate(
        c,
        PageEnd(),
        lambda offset: of_env.getattr("purchased_contentALL").format(offset),
        lambda offset: f"scrape entire paid page offset={offset}",
        offset,
        on_page=lambda data, batch: trace_progress_log(
            f"{API} all users requests", data
        ),
        should_stop=enough,
        on_end=lambda end: warn_if_stopped(end, "Purchased scan (all models)"),
    )


def create_all_paid_dict(paid_content):
    user_dict = {}
    for ele in paid_content:
        user_id = ele.get("fromUser", {}).get("id") or ele.get("author", {}).get("id")
        user_dict.setdefault(str(user_id), []).append(ele)
    [update_check(val, key, None, API) for key, val in user_dict.items()]
    return user_dict
