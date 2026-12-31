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
import traceback

import arrow

import ofscraper.classes.of.fields as fields
import ofscraper.data.api.common.incomplete as incomplete
import ofscraper.data.api.common.logs.strings as common_logs
import ofscraper.data.api.common.media_only as media_only_scan
import ofscraper.data.api.common.pending as pending
import ofscraper.data.api.common.scan_range as scan_range

# module attribute that callers and tests patch the progress screen through
import ofscraper.utils.live.updater as progress_utils  # noqa: F401
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.commands.scraper.actions.download import stop
from ofscraper.data.api.common.after import get_after_pre_checks
from ofscraper.data.api.common.check import update_check
from ofscraper.data.api.common.logs.logs import trace_log_raw, trace_progress_log
from ofscraper.data.api.common.page import get_min_posts_batch
from ofscraper.data.api.tasks import collect_pages
from ofscraper.db.operations_.media import (
    get_media_ids_downloaded_model,
    get_messages_media,
)
from ofscraper.db.operations_.messages import (
    get_deleted_messages_ids,
    get_messages_post_info,
    get_newest_message_date,
    mark_message_as_deleted,
)
from ofscraper.utils.context.run_async import run

API = "Messages"
log = logging.getLogger("shared")


@run
@stop.fetching
async def get_messages(model_id, username, c=None, post_id=None):
    media_only = media_only_scan.enabled()
    after = incomplete.start_scan(model_id, API, await get_after(model_id, username))

    time_log(username, after)
    post_id = post_id or []

    if len(post_id) == 0 or len(post_id) > of_env.getattr(
        "MAX_MESSAGES_INDIVIDUAL_SEARCH"
    ):
        if media_only:
            # /chats/{id}/media/ pages by an opaque nextLastId cursor rather
            # than message IDs, so scan sequentially from newest down to after.
            generators = [
                scrape_messages(
                    c,
                    model_id,
                    username,
                    is_last_chunk=True,
                    after=after,
                    media_only=True,
                )
            ]
        else:
            splitArrays, anchor_id = await get_split_array(model_id, username, after)
            generators = get_tasks(splitArrays, anchor_id, c, model_id, username, after)
        data = await process_tasks(generators)
        stopped = incomplete.save_scan(model_id, API, after, username)
        if media_only:
            media_only_scan.record_scan(model_id, API, after)
        elif not stopped:
            media_only_scan.finish_full_scan(model_id, API, after)
    else:
        data = await process_messages_as_individual(model_id, c)

    if not media_only:
        update_check(data, model_id, after, API)
    return data


async def get_old_messages(model_id, username):
    if not settings.get_settings().api_cached_disabled:
        oldmessages = await get_messages_post_info(model_id=model_id, username=username)
    else:
        oldmessages = []

    oldmessages = list(filter(lambda x: x is not None, oldmessages))
    seen = set()
    oldmessages = [
        post
        for post in oldmessages
        if post["post_id"] not in seen and not seen.add(post["post_id"])
    ]
    log.debug(f"[bold]Messages Cache[/bold] {len(oldmessages)} found")
    trace_log_raw("oldmessages", oldmessages)
    return oldmessages


async def process_messages_as_individual(model_id, c):
    data = []
    if not c:
        return data
    for ele in settings.get_settings().post_id or []:
        try:
            post = await get_individual_messages_post(model_id, ele, c)
            if post and not post.get("error"):
                data.append(post)
        except Exception:
            log.traceback_(traceback.format_exc())
    return data


async def process_tasks(generators):
    responseArray = await collect_pages(
        generators,
        "Message Content Pages Progress",
        lambda new_posts: trace_progress_log(f"{API} task", new_posts),
    )
    log.debug(
        f"{common_logs.FINAL_IDS.format('Messages')} {list(map(lambda x: x.get('id'), responseArray))}"
    )
    trace_log_raw(f"{API} final", responseArray, final_count=True)
    log.debug(common_logs.FINAL_COUNT_POST.format("Messages", len(responseArray)))
    return responseArray


async def get_split_array(model_id, username, after):
    oldmessages = await get_old_messages(model_id, username)
    if len(oldmessages) == 0:
        return [], None

    before = arrow.get(settings.get_settings().before or arrow.now()).float_timestamp

    # Sort descending (Newest first)
    postsDataArray = sorted(
        oldmessages,
        key=lambda x: arrow.get(x.get("created_at") or 0).float_timestamp,
        reverse=True,
    )

    # Read the cache from Oldest to Newest. Find the first message that is NEWER than our 'before' limit.
    # This guarantees the API sweeps perfectly over the 'before' boundary without missing a gap.
    anchor_id = next(
        (
            m.get("post_id")
            for m in reversed(postsDataArray)
            if float(m.get("created_at") or 0) >= before
        ),
        None,
    )

    # Filter out anything older than 'after' OR newer than 'before'
    filteredArray = [
        x for x in postsDataArray if after <= float(x.get("created_at") or 0) <= before
    ]

    min_posts = get_min_posts_batch(len(filteredArray), API)

    splitArrays = [
        filteredArray[i : i + min_posts]
        for i in range(0, len(filteredArray), min_posts)
    ]

    return splitArrays, anchor_id


def get_tasks(splitArrays, anchor_id, c, model_id, username, after):
    tasks = []

    # Scenario 1: Empty DB, or just hunting for brand new messages
    if not splitArrays:
        tasks.append(
            scrape_messages(
                c,
                model_id,
                username,
                message_id=anchor_id,
                is_last_chunk=True,
                after=after,
            )
        )
        return tasks

    # Scenarios 2 & 3: Dynamic Chunking
    for i, chunk in enumerate(splitArrays):

        # --- 1. Define the Start ID ---
        if i == 0:
            # Chunk 0: start at the 'before' anchor if set, otherwise the newest message
            start_id = anchor_id if settings.get_settings().before else None
        else:
            # Chunk 1+: Pick up at the tail of the previous chunk
            start_id = splitArrays[i - 1][-1].get("post_id")

        # --- 2. Define the Start Timestamp ---
        start_timestamp = (
            arrow.now().float_timestamp
            if i == 0
            else float(splitArrays[i - 1][-1].get("created_at"))
        )

        # --- 3. Build the Task ---
        tasks.append(
            scrape_messages(
                c,
                model_id,
                username,
                message_id=start_id,
                start_timestamp=start_timestamp,
                required_posts=[
                    {"post_id": ele.get("post_id"), "timestamp": ele.get("created_at")}
                    for ele in chunk
                ],
                is_last_chunk=(i == len(splitArrays) - 1),
                after=after,
            )
        )

    return tasks


async def scrape_messages(
    c,
    model_id,
    username,
    message_id=None,
    start_timestamp=None,
    required_posts=None,
    is_last_chunk=False,
    after=0,
    media_only=False,
):
    required_posts = required_posts or []
    expected_missing = [p for p in required_posts]
    required_ids = {p["post_id"] for p in required_posts}

    before = (
        arrow.get(settings.get_settings().before).float_timestamp
        if media_only and settings.get_settings().before
        else None
    )
    start_anchor = start_timestamp if start_timestamp else arrow.now().float_timestamp
    all_ghosts_found = []

    current_message_id = message_id
    seen_cursors = {str(message_id)}
    has_more = True
    aborted = False
    completed = False

    try:
        while has_more:
            if media_only:
                url = (
                    of_env.getattr("messagesMediaNextEP").format(
                        model_id, current_message_id
                    )
                    if current_message_id
                    else of_env.getattr("messagesMediaEP").format(model_id)
                )
            else:
                ep = (
                    of_env.getattr("messagesNextEP")
                    if current_message_id
                    else of_env.getattr("messagesEP")
                )
                url = ep.format(model_id, current_message_id)
            log.debug(f"Fetching Messages API: {url}")

            async with c.requests_async(url=url) as r:
                if not (200 <= r.status < 300):
                    log.debug(f"Messages API Error: {r.status} for {url}")
                    aborted = True
                    incomplete.mark_incomplete(model_id, API, f"HTTP {r.status}")
                    break

                data = await r.json_()
                if not isinstance(data, dict):
                    log.debug(f"API returned unexpected format (not a dict) for {url}")
                    aborted = True
                    incomplete.mark_incomplete(
                        model_id, API, "unexpected response format"
                    )
                    break

                batch = data.get("list")
                if batch is None:
                    batch = []
                if not isinstance(batch, list):
                    log.debug(f"API returned unexpected list format for {url}")
                    aborted = True
                    incomplete.mark_incomplete(
                        model_id, API, "unexpected response format"
                    )
                    break

                has_more = data.get("hasMore", False)
                if not batch:
                    if has_more:
                        aborted = True
                        incomplete.mark_incomplete(model_id, API, "empty page with more messages")
                    break
                fields.warn_missing(batch, fields.MESSAGE)

                # Extract timestamps and IDs
                # an undated message is kept; it doesn't count as the oldest
                batch_timestamps = []
                for x in batch:
                    date = x.get("createdAt") or x.get("postedAt")
                    if not date:
                        log.warning(f"{API}: message {x.get('id')} has no date")
                        batch_timestamps.append(None)
                    else:
                        batch_timestamps.append(
                            float(arrow.get(date).float_timestamp)
                        )
                dated = [ts for ts in batch_timestamps if ts is not None]
                # The oldest message in this batch; None when none is dated
                min_ts = min(dated) if dated else None
                batch_ids = {x["id"] for x in batch}

                # Clear found IDs
                expected_missing = [
                    p for p in expected_missing if p["post_id"] not in batch_ids
                ]
                for ele in batch:
                    required_ids.discard(ele["id"])

                # Messages arrive newest first. Check for saved messages
                # missing from the time range covered so far (skipped in
                # media-only mode so saved text-only messages stay intact).
                if not media_only:
                    ghosts_in_batch = []
                    for expected in expected_missing:
                        if min_ts is not None and (
                            min_ts <= expected["timestamp"] <= start_anchor
                        ):
                            ghosts_in_batch.append(expected["post_id"])

                    if ghosts_in_batch:
                        all_ghosts_found.extend(ghosts_in_batch)
                        expected_missing = [
                            p
                            for p in expected_missing
                            if p["post_id"] not in ghosts_in_batch
                        ]
                        for g_id in ghosts_in_batch:
                            required_ids.discard(g_id)

                def _in_before(ts):
                    return before is None or ts is None or ts <= before

                # Boundary condition: this page reaches past the "after" date limit.
                # Keep its in-range messages before stopping.
                if min_ts is not None and min_ts < after:
                    yield [
                        x
                        for x, ts in zip(batch, batch_timestamps)
                        if (ts is None or ts >= after) and _in_before(ts)
                    ]
                    break

                out_batch = (
                    [
                        x
                        for x, ts in zip(batch, batch_timestamps)
                        if _in_before(ts)
                    ]
                    if before is not None
                    else batch
                )

                # This chunk has found all of its cached messages. Keep the page
                # that contained them; the next chunk only starts below its tail.
                if not is_last_chunk and len(required_ids) == 0:
                    yield out_batch
                    break

                current_message_id = (
                    data.get("nextLastId") if media_only else batch[-1].get("id")
                )
                # no ID would restart from the newest messages
                if has_more and (
                    not current_message_id or str(current_message_id) in seen_cursors
                ):
                    aborted = True
                    incomplete.mark_incomplete(model_id, API, "page cursor did not advance")
                    # The page collector keeps only new IDs.
                    yield out_batch
                    break
                seen_cursors.add(str(current_message_id))
                yield out_batch
        completed = not aborted

    except Exception as E:
        incomplete.mark_incomplete(model_id, API, f"{type(E).__name__}: {E}")
        log.traceback_(traceback.format_exc())
    finally:
        if completed and all_ghosts_found:
            log.info(
                f"Worker finished. Flagging {len(all_ghosts_found)} ghost messages in database."
            )
            await mark_message_as_deleted(
                post_ids=all_ghosts_found, model_id=model_id, username=username
            )


async def get_individual_messages_post(model_id, postid, c):
    url = of_env.getattr("messageSPECIFIC").format(model_id, postid)
    async with c.requests_async(url=url) as r:
        if not (200 <= r.status < 300):
            log.debug(f"Individual Messages API Error: {r.status} for {url}")
            return {"error": True}
        data = await r.json_()
        posts = data.get("list", [])
        return posts[0] if (posts and isinstance(posts, list)) else {"error": True}


async def get_after(model_id, username):

    prechecks = get_after_pre_checks(model_id, API)
    if prechecks is not None:
        return max(float(prechecks), arrow.get("2000").float_timestamp)

    curr = await get_messages_media(model_id=model_id, username=username)
    if len(curr) == 0:
        return arrow.get("2000").float_timestamp

    deleted = await get_deleted_messages_ids(model_id=model_id, username=username)
    missing = await pending.missing_rows(
        curr, deleted, get_media_ids_downloaded_model, model_id, username
    )
    if not missing:
        newest = await get_newest_message_date(model_id=model_id, username=username)
        after = max(float(newest or 0), arrow.get("2000").float_timestamp)
    else:
        after = max(pending.earliest_missing(missing), arrow.get("2000").float_timestamp)
    return media_only_scan.adjust_after(model_id, API, after)


def time_log(username, after):
    scan_range.log_scan_range(log, username, "Message", after)
