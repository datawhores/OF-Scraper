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

import difflib
import logging

import ofscraper.classes.of.fields as fields
import ofscraper.data.api.common.incomplete as incomplete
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
from ofscraper.utils.username_match import username_key

log = logging.getLogger("shared")
API = "Purchased"


@run
@stop.fetching
async def get_paid_posts(username, model_id, c=None):
    tasks = []
    # Create the coroutine; it will return an AsyncGenerator when awaited
    tasks.append(scrape_paid(c, username, model_id=model_id))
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


def scrape_paid(c, username, offset=0, model_id=None):
    """A model's purchases, page by page."""

    def on_end(end):
        warn_if_stopped(end, f"Purchased scan for {username}")
        if not end.finished and model_id is not None:
            incomplete.mark_stopped(model_id, API)

    def on_page(data, batch):
        if batch:
            fields.warn_missing_mixed(batch)
        trace_progress_log(f"{API} individual requests", data)

    return offset_paginate(
        c,
        PageEnd(),
        lambda offset: of_env.getattr("purchased_contentEP").format(offset, username),
        lambda offset: f"scrape paid offset -> {offset} username -> {username}",
        offset,
        on_page=on_page,
        on_end=on_end,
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
    # the option keeps ALL in capitals and lowercases every name, so "all"
    # is a creator's username, as everywhere else
    if not names or "ALL" in names:
        return None
    return names


@run
@stop.fetching
async def get_all_paid_posts():
    async with manager.Manager.session.aget_ofsession(
        sem_count=of_env.getattr("SCRAPE_PAID_SEMS"),
    ) as c:
        names = paid_usernames()
        queries, ids = await paid_queries(c, names) if names else (None, None)
        if queries:
            # OnlyFans filters purchases by creator, so only these are read
            # instead of every purchase on the account (#941)
            log.info(f"Scraping purchases from {len(queries)} creator(s) given with --username")
            data = await process_tasks_by_username(c, queries)
        elif queries == []:
            data = []
        else:
            tasks = await create_tasks_scrape_paid(c)
            data = await process_tasks_all_paid(tasks)
        by_creator = create_all_paid_dict(data)
        if ids is None:
            return by_creator
        # the creators the names matched in the list, by account id: a
        # profile lookup that fails later can't drop one of them
        for model_id in sorted(set(by_creator) - ids):
            log.info(f"Skipping account {model_id}: not one of the --username names")
        return PaidByCreator(
            {k: v for k, v in by_creator.items() if k in ids}, matched=True
        )


class PaidByCreator(dict):
    """Purchases by creator account id. ``matched``: it holds only the
    creators --username names, matched by account id against the creators
    bought from, so nothing has to be matched by name again."""

    def __init__(self, *args, matched=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.matched = matched


async def paid_queries(c, names):
    """What to read for the --username ``names``: the usernames to ask
    OnlyFans' creator filter for ([] for none, None to read every
    purchase), and the account ids of the creators they matched, or None
    when the list of creators bought from couldn't be read."""
    authors = await scrape_paid_authors(c)
    if authors is None:
        # without the list, ask for each name as given
        log.warning("Asking for each --username name as given instead")
        return names, None
    log.debug(
        f"Creators you bought from ({len(authors)}): "
        f"{', '.join(author_label(a) for a in authors)}"
    )
    matched, missing = match_paid_authors(names, authors)
    for name in missing:
        suggestions = close_paid_authors(name, authors)
        hint = f"; did you mean {', '.join(suggestions)}?" if suggestions else "."
        log.warning(
            f"{name} isn't a creator you bought anything from{hint} "
            "A deleted account can be given by its account id."
        )
    if not matched:
        log.warning("None of the --username names is a creator you bought anything from")
        return [], set()
    ids = {str(a["id"]) for a in matched}
    deleted = [a for a in matched if not a.get("username")]
    if deleted:
        # a deleted account has no username for the filter to take, so its
        # purchases are found in the full list
        log.info(
            f"{', '.join(author_label(a) for a in deleted)}: deleted account(s); "
            "reading every purchase to find theirs"
        )
        return None, ids
    return [a["username"] for a in matched], ids


async def scrape_paid_authors(c):
    """Every creator anything was bought from, as the Purchased page lists
    them, or None when the list couldn't be read."""
    end = PageEnd()
    authors = []
    async for page in offset_paginate(
        c,
        end,
        lambda offset: of_env.getattr("purchased_authorsEP").format(offset),
        lambda offset: f"creators bought from offset -> {offset}",
        items=_authors_page,
    ):
        authors.extend(a for a in page if isinstance(a, dict) and a.get("id") is not None)
    # once per account, in case pages overlap
    authors = list({str(a["id"]): a for a in authors}.values())
    if not end.finished:
        log.warning(f"Couldn't read the creators you bought from ({end.reason})")
        return None
    return authors


@run
async def get_paid_authors():
    """The creators anything was bought from, or None when the list
    couldn't be read."""
    async with manager.Manager.session.aget_ofsession(
        sem_count=of_env.getattr("SCRAPE_PAID_SEMS"),
    ) as c:
        return await scrape_paid_authors(c)


def paid_authors_table(authors):
    """``authors`` as a table: username, account id, display name and the
    posts and messages bought, deleted accounts marked."""
    from rich.table import Table
    from rich.text import Text

    table = Table(title=f"Creators you bought from ({len(authors)})")
    for column in ("Username", "Account id", "Name", "Posts", "Messages"):
        table.add_column(column, justify="right" if column in ("Posts", "Messages") else "left")
    for author in sorted(authors, key=lambda a: author_label(a).lower()):
        # plain Text: a name holding [brackets] isn't read as rich markup
        table.add_row(
            *(
                Text(value)
                for value in (
                    author.get("username") or "(deleted account)",
                    str(author.get("id")),
                    str(author.get("name") or ""),
                    str(author.get("postPurchasesCount") or 0),
                    str(author.get("messagePurchasesCount") or 0),
                )
            )
        )
    return table


def _authors_page(data):
    """A creator list page's creators. A response without its ``list``
    raises, so paging stops as a failed read rather than as the end."""
    page = data.get("list")
    if not isinstance(page, list):
        raise ValueError("creator list page without a list")
    return page


def author_label(author):
    handle = author.get("username") or f"account {author.get('id')}"
    name = str(author.get("name") or "").strip()
    if name and name.lower() != handle.lower():
        return f"{name} ({handle})"
    return handle


def match_paid_authors(names, authors):
    """The creators the --username ``names`` name, by username in any case
    or by account id, and the names that match none. A name of digits is
    an account id first, as profile lookups take it, then a username."""
    by_id, by_username = {}, {}
    for author in authors:
        by_id.setdefault(str(author["id"]), author)
        if author.get("username"):
            by_username.setdefault(username_key(author["username"]), author)
    matched, missing = {}, []
    for name in names:
        name = str(name).strip()
        by_name = by_username.get(username_key(name))
        author = (by_id.get(name) or by_name) if name.isdigit() else by_name
        if author is None:
            missing.append(name)
        else:
            matched.setdefault(str(author["id"]), author)
    return list(matched.values()), missing


def close_paid_authors(name, authors, limit=3):
    """Creators whose username or display name holds ``name`` or is close
    to it, as suggestions; none is picked for the user."""
    key = username_key(name)
    labels = {}
    for author in authors:
        for field in ("username", "name"):
            value = str(author.get(field) or "").strip().lower()
            if value:
                labels.setdefault(value, author_label(author))
    found = [label for value, label in labels.items() if key in value]
    found += [labels[v] for v in difflib.get_close_matches(key, list(labels), n=limit, cutoff=0.6)]
    return list(dict.fromkeys(found))[:limit]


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

    def on_page(data, batch):
        if batch:
            fields.warn_missing_mixed(batch)
        trace_progress_log(f"{API} all users requests", data)

    return offset_paginate(
        c,
        PageEnd(),
        lambda offset: of_env.getattr("purchased_contentALL").format(offset),
        lambda offset: f"scrape entire paid page offset={offset}",
        offset,
        on_page=on_page,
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
