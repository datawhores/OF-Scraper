import arrow

import ofscraper.data.api.common.incomplete as incomplete
import ofscraper.data.api.common.media_only as media_only_scan
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.commands.scraper.actions.download import stop


def set_after_checks(model_id, api):
    api = api.lower()
    set_full_after_scan_check(model_id, api)
    incomplete.commit_scan(model_id, api)
    media_only_scan.commit_scan(model_id, api)


def after_leaves_posts_out(s):
    """Whether this run's --after means older posts weren't scanned, so a later
    run has to go through them. An --after older than any post (--redownload,
    the Full Rescan box) leaves nothing out, unless --before or --post-id does."""
    after = getattr(s, "after", None)
    if after is None:
        return False
    if getattr(s, "before_original", None) or getattr(s, "post_id", None):
        return True
    # the year, as a date typed in the user's time zone can be hours past 2000 in UTC
    return after != 0 and after.year > 2000


def set_full_after_scan_check(model_id, api):
    stop.check()
    api = api.lower()
    cache.set(
        f"{model_id}_full_{api}_v2_scrape", after_leaves_posts_out(settings.get_settings())
    )


def set_check_mode_posts(model_id, api, all_posts, update=False):
    stop.check()
    api = api.lower()
    key = f"{api}_v2_check_{model_id}"
    expire_key = f"{key}_expire_time"

    now = arrow.now().float_timestamp
    expire_time = cache.get(expire_key)

    # If it's a fresh/forced fetch (!update), or we lost the expiration time, reset the 3-day clock
    if not update or not expire_time or now > expire_time:
        remaining = of_env.getattr("THREE_DAY_SECONDS")
        expire_time = now + remaining
        cache.set(expire_key, expire_time, expire=remaining)
    else:
        # We are just appending new items, preserve the original expiration clock
        remaining = max(1, expire_time - now)

    cache.set(
        key,
        list(all_posts),
        expire=remaining,
    )