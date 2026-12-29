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
import pathlib
import traceback
from functools import partial

import ofscraper.classes.placeholder as placeholder
import ofscraper.commands.scraper.actions.utils.globals as common_globals
import ofscraper.db.operations_.wrapper as db_wrapper
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.hash as hash
import ofscraper.utils.host_allowlist as host_allowlist
import ofscraper.utils.settings as settings
from ofscraper.commands.scraper.actions.download.managers.main_download import (
    MainDownloadManager,
)
from ofscraper.commands.scraper.actions.utils.general import extension_for
from ofscraper.commands.scraper.actions.utils.log import get_medialog
from ofscraper.commands.scraper.actions.utils.retries import get_download_retries
from ofscraper.db.operations_.media import (
    get_media_post_files_downloaded,
    mark_media_as_downloaded,
    prev_download_media_data,
    update_media_table_via_api_batch,
)
from ofscraper.sites.fansly import video as fansly_video
from ofscraper.utils.logs.once import log_once


class MetaDataManager:

    async def metadata(self, c, ele, model_id, username):
        try:
            return await self._change_metadata(c, ele, username, model_id)
        except Exception as E:
            common_globals.log.debug(f"{get_medialog(ele)} exception {E}")
            common_globals.log.debug(
                f"{get_medialog(ele)} exception {traceback.format_exc()}"
            )
            common_globals.log.traceback_(f"{get_medialog(ele)} Metadata Failed\n")
            return "skipped"

    async def _change_metadata(self, c, ele, username, model_id, placeholderObj=None):
        # true of every media item in the run: say it once
        log_once(
            common_globals.log,
            logging.INFO,
            "Metadata mode is on: media files aren't downloaded, only their records are updated",
        )
        placeholderObj = placeholderObj or await self._placeholderObjHelper(c, ele)
        await placeholderObj.init(create=False)
        ele.add_filepath(placeholderObj.trunicated_filepath)
        effected = None
        if ele.id:
            prevData = (
                await prev_download_media_data(
                    ele, model_id=model_id, username=username
                )
                or {}
            )
            if settings.get_settings().metadata == "check" and any(
                value is not None for value in prevData.values()
            ):
                # Refresh API fields without rewriting a saved file or script skip.
                # On the database pool, so the event loop isn't blocked
                await asyncio.get_event_loop().run_in_executor(
                    db_wrapper._DB_POOL,
                    partial(
                        update_media_table_via_api_batch,
                        [ele],
                        model_id=model_id,
                        username=username,
                    ),
                )
                return "Forced_skipped"
            recorded = self._metadata_recorded_file(prevData)
            if settings.get_settings().metadata == "update":
                planned = pathlib.Path(placeholderObj.trunicated_filepath)

                async def claimed(path):
                    return await self._claimed_by_another_post(
                        path, ele, model_id, username
                    )

                # A file this row recorded as downloaded is its own. Any other
                # file can belong to another post: then this post's own copy
                # may be at the planned path.
                if recorded is not None and (
                    bool(prevData.get("downloaded")) or not await claimed(recorded)
                ):
                    candidate, present = recorded, True
                elif planned.is_file() and not await claimed(planned):
                    candidate, present = planned, True
                else:
                    present = False
                    # record no other post's file as this one's
                    candidate = None if planned.is_file() else planned
                await mark_media_as_downloaded(
                    ele,
                    filepath=candidate,
                    model_id=model_id,
                    username=username,
                    downloaded=int(present),
                    hashdata=(
                        hash.get_hash(candidate)
                        if present and settings.get_settings().hash
                        else prevData.get("hash") if present and candidate == recorded else None
                    ),
                    size=candidate.stat().st_size if present else None,
                )
                current = await prev_download_media_data(
                    ele, model_id=model_id, username=username
                )
                return ele.mediatype if current != prevData else "Forced_skipped"
            downloaded = self._metadata_downloaded_helper(placeholderObj, prevData)
            await mark_media_as_downloaded(
                ele,
                filename=str(placeholderObj.trunicated_filename),
                directory=str(placeholderObj.trunicated_filedir),
                model_id=model_id,
                username=username,
                downloaded=downloaded,
                hashdata=self._metadata_hash_helper(placeholderObj, prevData, ele),
                size=self._metadata_size_helper(placeholderObj, prevData),
                # a permanent script skip stays marked while it's still
                # downloaded with no file on disk
                skip_permanent=(
                    prevData.get("skip_permanent")
                    if downloaded
                    and not pathlib.Path(placeholderObj.trunicated_filepath).exists()
                    else None
                ),
            )
            effected = prevData != await prev_download_media_data(
                ele, model_id=model_id, username=username
            )
        return ele.mediatype if effected else "Forced_skipped"

    def _metadata_recorded_file(self, prevData):
        """In update mode, this media's previously recorded file, if it's still there."""
        if settings.get_settings().metadata != "update" or not prevData.get("filename"):
            return None
        return self._previous_file(prevData)

    @staticmethod
    def _previous_file(prevData):
        """The file the database recorded for this media, if it's still there."""
        path = pathlib.Path(prevData.get("directory") or "", prevData.get("filename") or "")
        return path if path.is_file() else None

    @staticmethod
    async def _claimed_by_another_post(path, ele, model_id, username):
        if not settings.allow_dupes():
            return False
        files = await asyncio.to_thread(
            get_media_post_files_downloaded,
            model_id=model_id,
            username=username,
            media_id=ele.id,
            read_only=True,
        )
        for (_, post_id), (directory, filename) in (files or {}).items():
            # PostgreSQL returns post_id as text
            if str(post_id) == str(ele.post_id) or not filename:
                continue
            other = pathlib.Path(directory or "", filename)
            try:
                if other.is_file() and path.samefile(other):
                    return True
            except OSError:
                continue
        return False

    def _metadata_downloaded_helper(self, placeholderObj, prevData):
        if settings.get_settings().metadata == "check":
            return prevData.get("downloaded")
        return 1

    def _metadata_hash_helper(self, placeholderObj, prevData, ele):
        if not settings.get_settings().hash:
            return prevData.get("hash")
        elif pathlib.Path(placeholderObj.trunicated_filepath).is_file():
            return hash.get_hash(pathlib.Path(placeholderObj.trunicated_filepath))
        elif previous := self._previous_file(prevData):
            return hash.get_hash(previous)

    def _metadata_size_helper(self, placeholderObj, prevData):
        if placeholderObj.size:
            return placeholderObj.size
        elif previous := self._previous_file(prevData):
            return previous.stat().st_size
        return prevData.get("size")

    async def _metadata_helper(self, c, ele):
        placeholderObj = None
        if fansly_video.uses_stream(ele):
            # ele.url may be the playlist itself, which needs the CloudFront
            # cookies; the stream downloader always saves an MP4
            return placeholder.Placeholders(ele, ext="mp4")
        if not ele.url:
            # DRM media are always saved as MP4 (see alt_download), so the
            # manifest isn't requested
            ext = "mp4" if ele.mpd else ele.content_type
            placeholderObj = placeholder.Placeholders(ele, ext=ext)
            return placeholderObj
        else:
            url = ele.url
            actions = []
            # the OnlyFans login only for an allowed host; this request only
            # reads the reply's headers, so another host gets it without
            no_login = host_allowlist.download_actions(url)
            if no_login is not None:
                actions = no_login
            common_globals.attempt.set(common_globals.attempt.get() + 1)
            common_globals.log.debug(
                f"{get_medialog(ele)} [attempt {common_globals.attempt.get()}/{get_download_retries()}] Getting data for metadata insert"
            )
            # only the headers are needed: the session releases the reply on
            # exit, and aiohttp closes a connection whose body wasn't read
            # instead of handing it to the next request
            async with c.requests_async(
                url=url, headers=None, actions=actions
            ) as r:
                content_type = extension_for(
                    r.headers.get("content-type"), ele.content_type
                )
            return placeholder.Placeholders(ele, ext=content_type)

    async def _placeholderObjHelper(self, c, ele):
        download_data = await asyncio.get_event_loop().run_in_executor(
            common_globals.thread,
            partial(cache.get, MainDownloadManager._cache_key(ele)),
        )
        if download_data:
            content_type = extension_for(
                download_data.get("content-type"), ele.content_type
            )
            return placeholder.Placeholders(ele, content_type)
        # final fallback
        return await self._metadata_helper(c, ele)
