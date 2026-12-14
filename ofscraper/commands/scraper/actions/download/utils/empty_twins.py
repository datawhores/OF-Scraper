"""Empty copies of a photo that OnlyFans lists twice in one post.

Some old OnlyFans posts (2017-2018) list a photo twice: two media ids with
the same uploaded file name, one pointing at the photo and one at an empty
file (its storage key is often d41d8cd98f00b204e9800998ecf8427e, the MD5 of
nothing). The site shows the empty copy as "The image could not be loaded",
and the CDN answers it with 200 and no body, so its download fails with "the
server sent an empty reply". The photo itself downloads through its twin.

After a creator's downloads, such a failure whose twin in the same post is
downloaded (in this run or an earlier one) counts as skipped, not failed,
and is saved as a permanent skip, so later runs leave it out
(--retry-permanent-skips tries it again). Without a downloaded twin, the
photo's full-size file is gone: OnlyFans' smaller preview of it is saved
instead, named as the full-size file plus "_preview", and the log says so
(download_options.photo_preview_fallback, on by default; with it off, or
with no preview, the photo stays failed).

Found and first fixed by cjb900 in the GUI patch (v540 and v541).
"""

import asyncio
import logging
import posixpath
import re
from urllib.parse import urlsplit

import ofscraper.commands.scraper.actions.utils.globals as common_globals
import ofscraper.utils.events as events
import ofscraper.utils.settings as settings
from ofscraper.commands.scraper.actions.download import stop
from ofscraper.db.operations_.media import (
    get_media_ids_downloaded_model_sync,
    mark_media_as_downloaded,
)

log = logging.getLogger("shared")


def upload_name(ele):
    """The uploaded file's name from the media's full-size link, without the
    number OnlyFans puts in front of it: "22222222-IMG-0002.jpg" gives
    "IMG-0002.jpg". None without a link."""
    url = ele.files_source.get("full")
    if not url:
        return None
    try:
        name = posixpath.basename(urlsplit(str(url)).path)
    except ValueError:
        return None
    if not name:
        return None
    # only a leading number: "front-photo.jpg" and "back-photo.jpg" differ
    return re.sub(r"^\d+-", "", name)


def is_empty_failure(ele):
    """A photo whose download failed because the server sent an empty file."""
    return (
        ele.download_succeeded is False
        and getattr(ele, "empty_reply", False)
        and ele.mediatype == "Images"
    )


def find_twin(ele, run_by_post, downloaded_ids):
    """The media id of a downloaded copy of ``ele`` in the same post, or None.

    ``run_by_post`` are this run's media by post id (see by_post);
    ``downloaded_ids`` the creator's
    media ids the database has as downloaded, for a twin an earlier run
    downloaded (as strings, permanent skips left out: a skipped empty copy
    isn't a download)."""
    name = upload_name(ele)
    if not name:
        return None
    this_run = {str(m.id): m for m in run_by_post.get(ele.post_id, ())}
    candidates = dict(this_run)
    for m in ele.post.all_media:
        candidates.setdefault(str(m.id), m)
    for media_id, m in candidates.items():
        if media_id == str(ele.id) or upload_name(m) != name:
            continue
        if media_id in this_run and this_run[media_id].download_succeeded is True:
            return media_id
        if media_id in downloaded_ids:
            return media_id
    return None


def by_post(medialist):
    """The run's media by post id: each empty copy looks up its own post's
    instead of going through the whole run."""
    found = {}
    for m in medialist:
        found.setdefault(m.post_id, []).append(m)
    return found


def _downloaded_ids(model_id, username):
    try:
        found = get_media_ids_downloaded_model_sync(
            model_id=model_id, username=username, without_permanent_skips=True
        )
    except Exception as E:
        log.debug(f"empty copies: couldn't read the downloaded media: {E}")
        return set()
    return {str(i) for i in found or ()}


async def _finished(ele, username, result, reason, on_result):
    """Report the item's new result, as the download loop reports one."""
    if on_result is not None:
        on_result(ele, result)
    await events.emit(
        "item_finished", ele=ele, username=username, result=result, reason=reason
    )


async def settle(medialist, username, model_id, on_result=None):
    """Count this run's empty copies with a downloaded twin as skipped (see
    the module docstring). Returns the (media, twin id) pairs it changed."""
    empties = [e for e in medialist if is_empty_failure(e)]
    if not empties:
        return []
    downloaded = await asyncio.to_thread(_downloaded_ids, model_id, username)
    run_by_post = by_post(medialist)
    settled = []
    for ele in empties:
        twin = find_twin(ele, run_by_post, downloaded)
        if twin is None:
            continue
        try:
            await mark_media_as_downloaded(
                ele,
                model_id=model_id,
                username=username,
                downloaded=True,
                skip_permanent=True,
            )
        except Exception as E:
            log.debug(f"empty copies: couldn't save media {ele.id}: {E}")
            continue
        common_globals.skipped = max(0, common_globals.skipped - 1)
        common_globals.forced_skipped += 1
        ele.download_reason = (
            f"an empty copy of {upload_name(ele)}; media {twin} in the same post "
            "is downloaded"
        )
        ele.mark_download_skipped()
        log.info(
            f"Media {ele.id} in post {ele.post_id} ({upload_name(ele)}): OnlyFans "
            f"lists this photo twice and this copy is empty; media {twin} in the "
            "same post is downloaded, so it counts as skipped"
        )
        await _finished(ele, username, "skipped", ele.download_reason, on_result)
        settled.append((ele, twin))
    if settled:
        log.info(
            f"{len(settled)} empty "
            f"{'copy' if len(settled) == 1 else 'copies'} of downloaded photos "
            "counted as skipped, not failed"
        )
    return settled


async def save_previews(c, medialist, username, model_id, download, on_result=None):
    """With photo_preview_fallback on (the default), download OnlyFans'
    preview of each photo still failed with an empty reply (one without a
    downloaded twin). ``download`` is run.download. Returns the media saved
    this way."""
    if not getattr(settings.get_settings(), "photo_preview_fallback", True):
        return []
    saved = []
    for ele in [e for e in medialist if is_empty_failure(e)]:
        if stop.requested.is_set():
            break
        if not ele.use_preview():
            log.info(
                f"Media {ele.id} in post {ele.post_id}: OnlyFans has no full-size "
                "file and no preview for this photo; it stays failed"
            )
            continue
        try:
            # Ctrl+C cancels it like any other download
            with stop.transfer(ele):
                media_type, size = await download(c, ele, model_id, username)
        except asyncio.CancelledError:
            if not stop.requested.is_set():
                raise
            media_type, size = "stopped", 0
        finally:
            # a size limit swaps the item's type for the download, and no
            # download loop ends this one
            ele.update_download_status()
        media_type = str(media_type).lower()
        if media_type != "images":
            # a retry (the check table's) fetches the full-size file again
            ele.use_full_size()
        if media_type == "stopped":
            break
        if media_type == "forced_skipped":
            # a filter or skip_download_script skipped the preview: the
            # empty full-size file was counted as a failure
            common_globals.skipped = max(0, common_globals.skipped - 1)
            common_globals.forced_skipped += 1
            ele.mark_download_skipped()
            log.info(
                f"Media {ele.id} in post {ele.post_id}: its preview was skipped "
                f"({ele.download_reason or 'a filter'})"
            )
            await _finished(ele, username, "skipped", ele.download_reason, on_result)
            continue
        if media_type != "images":
            log.info(
                f"Media {ele.id} in post {ele.post_id}: its preview didn't "
                "download either; it stays failed"
            )
            continue
        # the empty full-size file was counted as a failure
        common_globals.skipped = max(0, common_globals.skipped - 1)
        common_globals.photo_count += 1
        common_globals.total_bytes_downloaded += size or 0
        ele.mark_download_succeeded()
        log.warning(
            f"Media {ele.id} in post {ele.post_id}: OnlyFans has no full-size file "
            f"for this photo; saved its smaller preview instead ({ele.filename})"
        )
        await _finished(ele, username, "downloaded", None, on_result)
        saved.append(ele)
    if saved:
        log.info(
            f"{len(saved)} {'photo' if len(saved) == 1 else 'photos'} saved from "
            f"{'its' if len(saved) == 1 else 'their'} preview; set "
            "download_options.photo_preview_fallback to false to leave such "
            "photos failed instead"
        )
    return saved
