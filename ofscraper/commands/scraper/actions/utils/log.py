import os
import re

from humanfriendly import format_size

import ofscraper.commands.scraper.actions.utils.globals as common_globals
import ofscraper.utils.of_env.of_env as of_env


def get_medialog(ele):
    if not ele:
        return ""
    return f"PID: {os.getpid()} Media:{ele.id} Post:{ele.post_id}"


def path_to_file_logger(placeholderObj, ele, innerlog=None, attempt=None):
    """innerlog and attempt (the attempt contextvar) default to the current
    DownloadContext's."""
    innerlog = innerlog or common_globals.log
    attempt = attempt or common_globals.attempt
    safe_filename = str(placeholderObj.filename)
    safe_filepath = str(placeholderObj.filepath)
    safe_trunicated_filepath = str(placeholderObj.trunicated_filepath)
    innerlog.debug(
        rf"{get_medialog(ele)} \[attempt {attempt.get()}/{of_env.getattr('API_NUM_TRIES')}] filename from config {safe_filename}"
    )
    innerlog.debug(
        f"{get_medialog(ele)} \\[attempt {attempt.get()}/{of_env.getattr('API_NUM_TRIES')}] full path from config {safe_filepath}"
    )
    innerlog.debug(
        f"{get_medialog(ele)} \\[attempt {attempt.get()}/{of_env.getattr('API_NUM_TRIES')}] full path truncated from config {safe_trunicated_filepath}"
    )


def temp_file_logger(placeholderObj, ele, innerlog=None, attempt=None):
    innerlog = innerlog or common_globals.log
    attempt = attempt or common_globals.attempt

    safe_tempfilepath = str(placeholderObj.tempfilepath)
    innerlog.debug(
        f"{get_medialog(ele)} \\[attempt {attempt.get()}/{of_env.getattr('API_NUM_TRIES')}] temp file path {safe_tempfilepath}"
    )


def get_url_log(ele):
    url = ele.url or ele.mpd
    # the query holds the link's signature and the account's user id (u=)
    url, query, _ = url.partition("?")
    url = re.sub(r"/\w{5}\w+", "/{hidden}", url)
    if ele.url:
        # plain replace: a filename such as "design (7)" isn't a valid pattern
        url = url.replace(ele.filename, "{hidden}")
    return f"{url}?{{hidden}}" if query else url


def log_download_progress(media_type):
    if media_type is None:
        return
    if (
        common_globals.photo_count
        + common_globals.audio_count
        + common_globals.video_count
        + common_globals.forced_skipped
        + common_globals.skipped
        + common_globals.stopped
    ) % 20 == 0:
        common_globals.log.debug(
            f"In progress -> {format_size(common_globals.total_bytes)} "
            f"({common_globals.photo_count + common_globals.audio_count + common_globals.video_count} downloads total "
            f"\\[{common_globals.video_count} videos, {common_globals.audio_count} audios, {common_globals.photo_count} photos], "
            f"{common_globals.forced_skipped} skipped, {common_globals.skipped} failed, {common_globals.stopped} stopped)"
        )
