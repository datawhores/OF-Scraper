import logging
import random
import re
from collections import defaultdict

import arrow

import ofscraper.db.operations_.wrapper as db_wrapper
import ofscraper.utils.ads as ads
import ofscraper.utils.const as const
import ofscraper.utils.me as me_util
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.separate as separate
import ofscraper.utils.settings as settings
from ofscraper.db.operations_.media import (
    get_media_ids_downloaded,
    get_media_ids_downloaded_model_sync,
    get_media_post_ids_downloaded,
)
from ofscraper.scripts.skip_download_script import retry_permanent_skips
from ofscraper.utils.args.accessors.areas import get_download_area

log = logging.getLogger("shared")


def undated_first(date):
    # a sort key that puts undated items first, as the oldest, without
    # comparing None to a date
    return (date is not None, date or "")


def sort_by_date(media):
    return sorted(media, key=lambda x: undated_first(x.date))


def is_purchased_copy(item):
    """A purchase counts as a separate copy only if no other area listed that post."""
    return str(item.responsetype).lower() == "paid" and not getattr(
        item.post, "found_outside_purchased", False
    )


def download_key(media_id, post_id, *, per_post):
    """The identity repeat scans and the download queue share for one media."""
    return (media_id, post_id) if per_post else media_id


def media_key(item):
    """What makes a media one download and one database row: its id, or with
    allow-dupes its id and post, so each post gets its own copy (Purchased
    copies too; --skip-purchased-dupes is applied by
    ``skip_purchased_copies`` when picking downloads, not here)."""
    return download_key(item.id, getattr(item, "post_id", None), per_post=settings.allow_dupes())


# dupe filters that prioritize viewable
def dupefiltermedia(media):
    output = defaultdict(lambda: None)
    media = sorted(
        media, key=lambda item: (undated_first(item.post.date), item.id, item.count)
    )
    for item in media:
        key = media_key(item)
        if not output[key]:
            output[key] = item
        elif item.canview and not output[key].canview:
            output[key] = item
    log.debug(
        f"Number of media after removing duplicated media_ids {len(output.values())}"
    )
    return list(output.values())


def skip_purchased_copies(media, username=None, model_id=None):
    """--skip-purchased-dupes, when picking what to download.

    A Purchased copy and the media's first other copy (the oldest post) are
    one download, whichever was found or saved first:
    - a Purchased copy is left out when another post in the list has the
      media, or a copy of it was downloaded before;
    - media only in Purchased keeps one Purchased copy (a viewable one);
    - the first other copy is left out when a Purchased copy of the media was
      downloaded before. Later copies (reposts) still get their own.
    Whether a copy is a Purchased one goes by its area, and for saved copies
    by the area recorded in its row, not by the order areas were scanned.
    Rows are still saved for every copy (``dupefiltermedia``)."""
    if not settings.skip_purchased_dupes():
        return media
    media = sorted(
        media, key=lambda item: (undated_first(item.post.date), item.id, item.count)
    )
    others = {(item.id, item.post_id) for item in media if not is_purchased_copy(item)}
    elsewhere = {media_id for media_id, _ in others}
    downloaded = downloaded_media_ids(username=username, model_id=model_id)
    if downloaded is None:  # --force-all
        saved, purchase_saved = set(), set()
    else:
        saved = {media_id for media_id, _ in downloaded}
        # a row saved from Purchased whose post is in another area this run
        # is that post, not a Purchased copy
        purchase_saved = {
            media_id
            for media_id, post_id in downloaded_purchased_pairs(
                username=username, model_id=model_id
            )
            if (media_id, post_id) not in others
        }
    kept = {}
    for item in media:
        if not is_purchased_copy(item) or item.id in elsewhere or item.id in saved:
            continue
        current = kept.get(item.id)
        if current is None or (item.canview and not current.canview):
            kept[item.id] = item
    out, first_seen, held = [], set(), 0
    for item in media:
        if is_purchased_copy(item):
            if kept.get(item.id) is item:
                out.append(item)
            continue
        if item.id not in first_seen:
            first_seen.add(item.id)
            if item.id in purchase_saved:
                held += (item.id, item.post_id) not in downloaded
                continue
        out.append(item)
    log_held_back(username, held, get_download_area())
    return out


def log_held_back(username, held, scanned):
    """--skip-purchased-dupes: a downloaded Purchased copy counts for the
    first other copy a run finds. When a run didn't scan Messages, that copy
    may be a repost of a bought message; say so, as it downloads only once a
    run includes Messages."""
    if not held or "Messages" in scanned:
        return
    copies = "1 copy" if held == 1 else f"{held} copies"
    they = "it downloads" if held == 1 else "they download"
    log.info(
        f"[{username}] --skip-purchased-dupes held back {copies} of media bought "
        "earlier: the downloaded Purchased file counts for the first copy this "
        "run found. Messages wasn't scanned; if the bought message is there, "
        f"{they} once a run includes Messages"
    )


def post_key(post):
    """An ID identifies a post only within its kind, regardless of scan area.

    The ID is text, so one given as a number elsewhere is the same post."""
    area = post.responsetype
    post_id = str(post.id)
    if area == "Messages" or post.purchase_type == "message":
        return "message", post_id
    if area in {"Stories", "Highlights"}:
        return "story", post_id
    if area == "Profile":
        return "profile", post_id
    if is_untyped_purchase(post):
        # Fansly purchases are media orders with their own IDs.
        return "purchase", post_id
    return "post", post_id


def is_untyped_purchase(post):
    """A purchase whose kind (post or message) isn't known."""
    area = post.responsetype
    return area == "Purchased" or (area == "Paid" and not post.purchase_type)


def _post_rank(post):
    # Keep the most viewable media, then prefer the post's own area and label.
    # Ties between areas must not depend on which request finished first.
    visible = tuple(str(m.id) for m in post.all_media if m.canview)
    return (
        len(visible), post.opened, post.responsetype != "Paid",
        post.label or "", post.responsetype, visible,
    )


def preferred_post(current, incoming):
    if current is None or current is incoming:
        return incoming
    return max(current, incoming, key=_post_rank)


def dupefilterPost(posts):
    output = {}
    for item in posts:
        key = post_key(item)
        output[key] = preferred_post(output.get(key), item)
    return list(output.values())


# media filters
def ele_count_filter(media, username=None):
    """The download cap (max_post_count): keep the newest media. The order
    of what's kept is left to final_media_sort (--media-sort, --media-desc).
    0 or a negative cap means no cap."""
    count = settings.get_settings().max_post_count or 0
    if count <= 0 or len(media) <= count:
        return media
    media = sorted(
        media, key=lambda item: (undated_first(item.post.date), item.id, item.count)
    )
    name = f"[{username}] " if username else ""
    log.info(
        f"{name}{len(media) - count} media left out by max_post_count "
        f"({count}): only the newest {count} are kept"
    )
    return media[-count:]


def _media_types():
    types = settings.get_settings().mediatypes
    if isinstance(types, str):
        types = types.split(",")
    if isinstance(types, (list, tuple)):
        return {item.lower().replace(" ", "") for item in types if item.strip()}
    return set()


def captions_by_media_type(posts):
    types = _media_types()
    if not types or {"images", "audios", "videos"}.issubset(types):
        return posts
    return [post for post in posts if mediatype_type_filter(post.media, types)]


def mediatype_type_filter(media, types=None):
    if types is None:
        types = _media_types()
    if not types:
        return media
    return [item for item in media if item.mediatype.lower() in types]


def _date_filter(items, attr):
    """Apply --before and --after to ``items`` by their ``attr`` date.

    Undated items always pass."""
    before = settings.get_settings().before
    after = settings.get_settings().after
    if before:
        items = [
            x
            for x in items
            if getattr(x, attr) is None or arrow.get(getattr(x, attr)) <= before
        ]
    if after:
        items = [
            x
            for x in items
            if getattr(x, attr) is None or arrow.get(getattr(x, attr)) >= after
        ]
    return items


def posts_date_filter_media(media):
    return _date_filter(media, "postdate")


def download_type_filter(media):
    if settings.get_settings().download_type == "protected":
        return list(filter(lambda x: x.protected, media))
    elif settings.get_settings().download_type == "normal":
        return list(filter(lambda x: not x.protected, media))
    else:
        return media


def media_length_filter(media, options=None):
    """``options`` holds ``length_min`` and ``length_max``: the settings, unless others are given."""
    filteredMedia = media
    options = options or settings.get_settings()
    max_length = options.length_max
    min_length = options.length_min
    if max_length:
        filteredMedia = list(
            filter(
                lambda x: x.mediatype.capitalize() != "Videos"
                or x.duration is None
                or x.duration <= max_length,
                filteredMedia,
            )
        )
    if min_length:
        filteredMedia = list(
            filter(
                lambda x: x.mediatype.capitalize() != "Videos"
                or x.duration is None
                or x.duration >= min_length,
                filteredMedia,
            )
        )
    return filteredMedia


def url_filter(media):
    return list((filter(lambda x: x.url or x.mpd, media)))


def unviewable_media_filter(media):
    return list(filter(lambda x: x.canview, media))


def final_media_sort(media):
    media_sort = settings.get_settings().mediasort
    is_reversed = settings.get_settings().media_desc
    log.debug(f"Using download sort {media_sort}")
    if media_sort == "random":
        random.shuffle(media)
    if media_sort == "date" and is_reversed:
        media = list(reversed(media))
    if media_sort == "text":
        media = sorted(media, key=lambda x: x.text or "", reverse=is_reversed)
    elif media_sort == "filename":
        media = sorted(media, key=lambda x: x.filename, reverse=is_reversed)
    return media


def previous_download_filter(medialist, username=None, model_id=None, left_out=None):
    """Leave out media the database marks as downloaded. ``left_out``, a
    dict, gets how many under "already downloaded"."""
    log.debug("Reading database to retrieve previous downloads")

    # sort to key order same
    medialist = sorted(
        medialist,
        key=lambda item: (undated_first(item.post.date), item.id, item.count),
    )

    media_ids = downloaded_media_ids(username=username, model_id=model_id)
    # Early Exit if forcing all
    if media_ids is None:
        return medialist

    # Apply the filters to whichever pool we selected above
    count = len(medialist)
    medialist = [m for m in medialist if media_key(m) not in media_ids]
    if left_out is not None:
        left_out["already downloaded"] = count - len(medialist)
    log.debug(
        f"Number of new media_ids after dupe/previously downloaded ids removed: {len(medialist)}"
    )

    medialist = separate.seperate_avatars(medialist)
    log.debug("Removed previously downloaded avatars/headers")

    log.debug(f"Final Number of media to download {len(medialist)}")
    return medialist


def per_creator():
    """Whether "already downloaded" goes by the creator's own media only.

    It does with force_model_unique. Without it, it goes by everything in
    the database, which for a SQLite file is its creator's media, so a run
    doesn't leave media out because another creator has it. A database that
    holds every creator (PostgreSQL) keeps to that: the creator's own."""
    return (
        bool(settings.get_settings().force_model_unique)
        or db_wrapper.backend_for({}).holds_every_creator
    )


def downloaded_media_ids(username=None, model_id=None):
    """The media a run leaves out as already downloaded, or None when
    --force-all downloads everything. Media ids, or with allow-dupes
    (media id, post id) pairs: compare them with ``media_key``."""
    if settings.get_settings().force_all:
        log.info("forcing all media to be downloaded")
        return None

    # Determine the pool of already downloaded media. With
    # --retry-permanent-skips, the script's permanent skips aren't in it, so
    # they're offered to the script again (#354)
    retry = retry_permanent_skips()
    if retry:
        log.info("offering permanently skipped media to the skip script again")
    if settings.allow_dupes():
        # a copy downloaded for one post doesn't count for the others
        media_ids = set(
            get_media_post_ids_downloaded(
                model_id=model_id,
                username=username,
                model_only=per_creator(),
                without_permanent_skips=retry,
            )
        )
        log.debug(
            f"Number of downloaded media and post pairs in database: {len(media_ids)}"
        )
    elif per_creator():
        log.info(f"Downloading unique media for model: {username}")
        media_ids = set(
            get_media_ids_downloaded_model_sync(
                model_id=model_id, username=username, without_permanent_skips=retry
            )
        )
        log.debug(
            f"Number of unique media ids in database for {username}: {len(media_ids)}"
        )
    else:
        log.debug("Downloading unique media across all models")
        media_ids = set(
            get_media_ids_downloaded(
                model_id=model_id, username=username, without_permanent_skips=retry
            )
        )
        log.debug(
            f"Number of unique media ids in database for all models: {len(media_ids)}"
        )
    return media_ids


def downloaded_purchased_pairs(username=None, model_id=None):
    """(media id, post id) of the downloaded copies saved from Purchased (the
    row's api_type), for --skip-purchased-dupes. The same pool of rows as
    ``downloaded_media_ids`` with allow-dupes."""
    return set(
        get_media_post_ids_downloaded(
            model_id=model_id,
            username=username,
            model_only=per_creator(),
            without_permanent_skips=retry_permanent_skips(),
            purchased_only=True,
        )
    )


def media_id_filter(media):
    if not bool(settings.get_settings().media_id):
        return media
    wanted = set([str(x) for x in settings.get_settings().media_id])
    return list(filter(lambda x: str(x.id) in wanted, media))


def post_id_filter(items, attr="post_id"):
    selected = getattr(settings.get_settings(), "post_id", None)
    if not selected:
        return items
    wanted = {str(post_id) for post_id in selected}
    return [item for item in items if str(getattr(item, attr)) in wanted]


def selected_posts(posts):
    """Apply post limits even when the area returned an unfiltered page."""
    return posts_date_filter(post_id_filter(posts, attr="id"))


def posts_date_filter(media):
    return _date_filter(media, "date")


def temp_post_filter(media):
    if settings.get_settings().timed_only is False:
        return list(filter(lambda x: not x.expires, media))
    elif settings.get_settings().timed_only is True:
        return list(filter(lambda x: x.expires, media))
    return media


def likable_post_filter(post):
    return list(
        filter(
            lambda x: (
                x.opened
                and x.responsetype.capitalize() in const.TIMELINE_POST_AREA_SET
            ),
            post,
        )
    )


def _text_filter(media, patterns, keep_matches):
    """Keep posts whose text matches every pattern (``keep_matches``) or
    none of them. An all lower-case pattern matches in any case.

    Patterns are not precompiled: ``re`` caches them, and an invalid
    pattern only raises once there is a post to match it against."""
    if not patterns:
        return media
    curr = media
    for ele in patterns:
        flags = re.IGNORECASE if ele.islower() else 0
        curr = [
            x
            for x in curr
            if (re.search(ele, str(x.text or ""), flags) is not None) == keep_matches
        ]
    return curr


def post_text_filter(media):
    return _text_filter(media, settings.get_settings().filter, keep_matches=True)


def post_neg_text_filter(media):
    return _text_filter(media, settings.get_settings().neg_filter, keep_matches=False)


def post_ads_filter(media):
    """With block_ads, leave out posts with an ad word, and messages and posts
    that only advertise (Post.is_ad)."""
    if not settings.get_settings().block_ads:
        return media
    media = _text_filter(media, [ads.get_ad_key_words()], keep_matches=False)
    return [x for x in media if not x.is_ad]


def mass_msg_filter(media):
    if settings.get_settings().mass_msg is None:
        return media
    elif settings.get_settings().mass_msg is True:
        return list((filter(lambda x: x.mass is True, media)))
    elif settings.get_settings().mass_msg is False:
        return list((filter(lambda x: x.mass is False, media)))


def final_post_sort(post):
    post_sort = settings.get_settings().post_sort
    is_reversed = settings.get_settings().post_desc
    log.debug(f"Using post sort {post_sort}")
    if post_sort == "date" and is_reversed:
        post = list(reversed(post))
    elif post_sort == "random":
        random.shuffle(post)
    return post


def own_posts(posts):
    """The posts and messages the account running the script sent."""
    my_id = str(me_util.get_id())  # text on Fansly
    return [post for post in posts if str(post.fromuser) == my_id]


def seperate_self(media):
    """
    Filters out media that was posted by the user running the script, or
    everything else with --self-media-only.
    """
    if settings.self_media_only():
        my_id = str(me_util.get_id())  # text on Fansly
        mine = [m for m in media if str(m.post.fromuser) == my_id]
        log.info(f"--self-media-only: {len(mine)} of {len(media)} media items are your own")
        return mine
    if not of_env.getattr("FILTER_SELF_MEDIA"):
        log.debug("FILTER_SELF_MEDIA is disabled. Skipping self-media filtering.")
        return media

    my_id = me_util.get_id()
    initial_length = len(media)

    log.debug("Filtering out media created by your own account...")

    # Keep only media where the poster's ID does not match your own ID
    filtered_data = list(filter(lambda x: x.post.fromuser != my_id, media))

    removed_count = initial_length - len(filtered_data)
    if removed_count > 0:
        log.debug(
            f"Removed {removed_count} media items belonging to your own account (ID: {my_id})."
        )

    log.debug(
        f"Number of media items remaining after self-filtering: {len(filtered_data)}"
    )

    return filtered_data
