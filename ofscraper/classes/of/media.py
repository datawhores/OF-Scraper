# ofscraper/classes/of/media.py

import asyncio
import logging
import re
import warnings
from pathlib import Path
from typing import Union

import arrow
from bs4 import MarkupResemblesLocatorWarning
from mpegdash.parser import MPEGDASHParser

import ofscraper.classes.of.base as base
import ofscraper.utils.args.accessors.quality as quality
import ofscraper.utils.config.data as data
import ofscraper.utils.dates as dates
import ofscraper.utils.host_allowlist as host_allowlist
import ofscraper.utils.logs.utils.sensitive as sensitive
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.utils.async_cached_property import async_cached_property

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)

log = logging.getLogger("shared")


class Media(base.base):
    def __init__(self, media, count, post):
        super().__init__()
        self._media = media
        self._count = count
        self._post = post
        self._final_url = None
        # use_preview: the full-size link the name comes from, and the
        # suffix that marks the file as the preview
        self._name_url = None
        self._name_suffix = ""
        self._mpd = None
        self._log = None
        self._hls = None
        self._lock = asyncio.Lock()
        self._cached_mpd = None
        # a size limit replaces the type with "Forced_skipped" for the download
        self._type = media.get("type")
        # skip_download_script's answers in the current download call, by
        # (track, size); run.download resets them
        self.skip_script_answers = {}

        self.download_attempted = False
        self.download_unstarted = False
        self.download_stopped = False
        self.download_started = False
        self.download_succeeded = (
            None  # Using tri-state: None (not attempted), True, False
        )
        self.metadata_attempted = False
        self.metadata_succeeded = None

    def __eq__(self, other):
        if not isinstance(other, Media):
            return NotImplemented
        return self.id == other.id

    def mark_download_succeeded(self):
        """Sets the flags to represent a successful download."""
        self.download_attempted = True
        self.download_succeeded = True
        self.update_download_status()

    def mark_download_failed(self):
        """Sets the flags to represent a failed download."""
        self.download_attempted = True
        self.download_succeeded = False
        self.update_download_status()

    def mark_download_skipped(self):
        """Sets the flags to represent a skipped download."""
        self.download_attempted = False
        self.download_succeeded = None
        self.update_download_status()

    def update_download_status(self):
        """
        Updates the download status string in the internal media dictionary
        based on the two download flags.
        """
        # the download is over: give the item its own type back (#332, #341)
        if str(self._media.get("type")).lower() == "forced_skipped":
            self._media["type"] = self._type
        if self.download_attempted and self.download_succeeded:
            self.media["download_status"] = "succeeded"
        elif self.download_attempted and not self.download_succeeded:
            self.media["download_status"] = "failed"
        else:  # Not attempted
            self.media["download_status"] = "skipped"

    def add_filepath(self, path: Union[str | Path]):
        path = str(path)
        self.media["filepath"] = path

    def add_size(self, size: Union[int | float]):
        self.media["size"] = float(size)

    def mark_metadata_changed(self):
        """Marks the metadata as successfully updated WITH changes."""
        self.metadata_attempted = True
        self.metadata_succeeded = True
        self.update_metadata_status()

    def mark_metadata_unchanged(self):
        """Marks the metadata as successfully checked with NO changes."""
        self.metadata_attempted = True
        self.metadata_succeeded = None  # Using None to signify "unchanged"
        self.update_metadata_status()

    def mark_metadata_failed(self):
        """Marks the metadata update as failed."""
        self.metadata_attempted = True
        self.metadata_succeeded = False
        self.update_metadata_status()

    def update_metadata_status(self):
        """
        Updates the metadata status string in the internal media dictionary
        based on the three metadata flags.
        """
        if not self.metadata_attempted:
            self.media["metadata_status"] = "skipped"
        elif self.metadata_succeeded is False:
            self.media["metadata_status"] = "failed"
        elif self.metadata_succeeded:
            self.media["metadata_status"] = "changed"
        else:  # Succeeded but not changed
            self.media["metadata_status"] = "unchanged"

    # only use if content type can't be found from request
    @property
    def content_type(self):
        if self.mediatype.lower() == "videos":
            return "mp4"
        elif self.mediatype.lower() == "images":
            return "jpg"
        elif self.mediatype.lower() == "audios":
            return "mp3"

    @property
    def expires(self):
        return self._post.expires

    @property
    def is_ad_message(self):
        return self._post.is_ad_message

    @property
    def media_source(self):
        return self._media.get("source", {})

    @property
    def files_source(self):
        return {
            key: (inner_dict or {}).get("url")
            for key, inner_dict in self._media.get("files", {}).items()
        }

    @property
    def quality(self):
        return self._media.get("videoSources", {})

    @property
    def mediatype(self):
        media_type = self._media["type"]
        if media_type == "photo":
            return "Images"
        elif media_type == "gif":
            return "Videos"
        elif media_type.lower() == "forced_skipped":
            # a size limit sets "Forced_skipped": read it back unchanged
            return "Forced_skipped"
        elif media_type in {"audio", "audios"}:
            return "Audios"
        else:
            if media_type.endswith("s"):
                return media_type.capitalize()
            return f"{media_type}s".capitalize()

    @property
    def duration(self):
        return self._media.get("duration") or self.media_source.get("duration")

    @property
    def final_duration(self):
        return self._media.get("duration") or self.media_source.get("duration") or 0

    @property
    def numeric_duration(self):
        if not self.duration:
            return "N/A"
        return str((arrow.get(self.duration) - arrow.get(0)))

    @property
    def url(self):
        if self.protected is True:
            return None
        elif self._final_url:
            return self._final_url
        elif self.responsetype in {"Stories", "Highlights"}:
            self._final_url = self.files_source.get("full")
        else:
            self._final_url = self._url_quality_picker()
        return self._final_url

    def _url_quality_picker(self):
        quality_val = self.normal_quality_helper()
        # Start with None. This will be our first value in the 'or' chain.
        out = None
        # 1. Try to get the specific quality (but only if it's not "source")
        if quality_val != "source":
            out = self._media.get("videoSources", {}).get(quality_val)

        # 2. If 'out' is still None, try the first fallback.
        # 3. If that is also None, try the second fallback.
        return out or self.files_source.get("full") or self.media_source.get("source")

    @property
    def post(self):
        return self._post

    @property
    def id(self):
        return self._media["id"]

    @property
    def file_postid(self):
        return self._post.id

    @property
    def canview(self):
        if self.responsetype == "Profile":
            return True
        return (
            self._media.get("canView", False)
            if (self.url or self.mpd) is not None
            else False
        )

    @property
    def label(self):
        return self._post.label

    @property
    def label_string(self):
        return self._post.label_string

    @property
    def downloadtype(self):
        return "Protected" if self.mpd else "Normal"

    @property
    def modified_responsetype(self):
        return self._post.modified_responsetype

    @property
    def responsetype(self):
        return self._post.responsetype

    @property
    def value(self):
        return self._post.value

    @property
    def postdate(self):
        return self._post.date

    @property
    def formatted_postdate(self):
        return self._post.formatted_date

    @property
    def date(self):
        return (
            self._media.get("createdAt") or self._media.get("postedAt") or self.postdate
        )

    @property
    def formatted_date(self):
        date_val = self._media.get("createdAt") or self._media.get("postedAt")
        if date_val:
            return arrow.get(date_val).format("YYYY-MM-DD HH:mm:ss")
        return None

    @property
    def post_id(self):
        return self._post.id

    @property
    def text(self):
        return self._post.text

    @property
    def mpd(self):
        if self._mpd:
            return self._mpd
        if self.protected is False:
            return None
        return (
            self._media.get("files", {}).get("drm", {}).get("manifest", {}).get("dash")
        )

    @property
    def hls(self):
        if self._hls:
            return self._hls
        if self.protected is False:
            return None
        return (
            self._media.get("files", {}).get("drm", {}).get("manifest", {}).get("hls")
        )

    def _drm_signature(self, kind, field):
        if self.url:
            return None
        return (
            self._media.get("files", {})
            .get("drm", {})
            .get("signature", {})
            .get(kind, {})
            .get(field)
        )

    @property
    def policy(self):
        return self._drm_signature("dash", "CloudFront-Policy")

    @property
    def hls_policy(self):
        return self._drm_signature("hls", "CloudFront-Policy")

    @property
    def keypair(self):
        return self._drm_signature("dash", "CloudFront-Key-Pair-Id")

    @property
    def hls_keypair(self):
        return self._drm_signature("hls", "CloudFront-Key-Pair-Id")

    @property
    def signature(self):
        return self._drm_signature("dash", "CloudFront-Signature")

    @property
    def hls_signature(self):
        return self._drm_signature("hls", "CloudFront-Signature")

    @property
    def hls_header(self):
        return f"CloudFront-Policy={self.hls_policy}; CloudFront-Signature={self.hls_signature}; CloudFront-Key-Pair-Id={self.hls_keypair}"

    @property
    def hls_base(self):
        if not self.hls:
            return None
        return re.sub(r"[a-z0-9]+.m3u8$", "", self.hls)

    @property
    def mpdout(self):
        if not self.mpd:
            return None

    @property
    def file_text(self):
        text = self.text_trunicate(self.get_text())
        if not text:
            return str(self.id)
        return text

    @property
    def count(self):
        return self._count + 1

    @property
    def filename(self):
        if not self.url and not self.mpd:
            return None

        base_url = self._name_url or self.url or self.mpd
        if not base_url:
            return None

        fansly = self._media.get("fansly")
        if fansly and fansly.get("mediaId"):
            # the URL may be a variant's or a stream's, named by the variant
            # id, and which one is chosen can change; the media id does not
            return str(fansly["mediaId"])

        filename_part = (
            base_url.split(".")[-2].split("/")[-1].strip("/,.;!_-@#$%^&*()+\\ ")
        )
        filename = re.sub(r"\.mpd$", "", filename_part)

        if self.responsetype == "Profile":
            date_str = arrow.get(self.date or 0).format("YYYY_MM_DD")
            return f"{filename}_{date_str}{self._name_suffix}"
        return filename + self._name_suffix

    @property
    def preview_url(self):
        """OnlyFans' smaller copy of a photo (files.preview), or None."""
        return self.files_source.get("preview")

    def use_preview(self):
        """Download the preview in place of the full-size file, named as the
        full-size file plus "_preview". False when there's no preview."""
        preview = self.preview_url
        if not preview or preview == self.url:
            return False
        self._name_url = self.url
        self._name_suffix = "_preview"
        self._final_url = preview
        # cached from the full-size name
        del self.final_filename
        return True

    def use_full_size(self):
        """Undo use_preview: the full-size link and name again, for a retry."""
        if self._name_url is None:
            return
        self._final_url = self._name_url
        self._name_url = None
        self._name_suffix = ""
        del self.final_filename

    @async_cached_property
    async def final_filename(self):
        return await self._get_final_filename_async()

    @property
    def no_quality_final_filename(self):
        filename = self.filename or str(self.id)
        if self.mediatype == "Videos":
            filename = re.sub("_[a-z0-9]+$", "", filename)

        try:
            # file_cleanup puts in space_replacer
            filename = self.file_cleanup(filename)
        except Exception as e:
            log.debug(f"Error cleaning filename: {e}")
        return filename

    @property
    def preview(self):
        # Fansly marks previews per item, not per post
        fansly = self._media.get("fansly")
        if fansly is not None:
            return 1 if fansly.get("isPreview") else 0
        return 1 if self.post.preview else 0

    @property
    def linked(self):
        return (self.url or self.mpd) is not None

    @property
    def link(self):
        return self.url or self.mpd

    @property
    def media(self):
        return self._media

    @async_cached_property
    async def parse_mpd(self):
        if not self.mpd:
            return
        if self._cached_mpd:
            return self._cached_mpd
        # the manifest request carries the OnlyFans login, and every command
        # that names a DRM file (download, metadata) reads it here first
        host_allowlist.ensure_allowed_download_url(self.mpd, "DRM manifest")
        params = {
            "Policy": self.policy,
            "Key-Pair-Id": self.keypair,
            "Signature": self.signature,
        }
        # imported here: manager imports the commands, which import Media
        import ofscraper.managers.manager as manager

        async with self._lock:
            if self._cached_mpd:  # double check lock
                return self._cached_mpd
            async with manager.Manager.session.aget_ofsession(
                retries=of_env.getattr("MPD_NUM_TRIES"),
                wait_min=of_env.getattr("OF_MIN_WAIT_API"),
                wait_max=of_env.getattr("OF_MAX_WAIT_API"),
                connect_timeout=of_env.getattr("MPD_CONNECT_TIMEOUT"),
                total_timeout=of_env.getattr("MPD_TOTAL_TIMEOUT"),
                read_timeout=of_env.getattr("MPD_READ_TIMEOUT"),
                pool_timeout=of_env.getattr("MPD_POOL_CONNECT_TIMEOUT"),
                sem=asyncio.BoundedSemaphore(of_env.getattr("MPD_MAX_SEMS")),
                log=self._log,
            ) as c:
                async with c.requests_async(url=self.mpd, params=params) as r:
                    self._cached_mpd = MPEGDASHParser.parse(await r.text_())
                    return self._cached_mpd

    @async_cached_property
    async def mpd_video(self):
        if not self.mpd:
            return
        return await self.mpd_video_helper()

    @async_cached_property
    async def mpd_audio(self):
        if not self.mpd:
            return
        return await self.mpd_audio_helper()

    @property
    def license(self):
        if not self.mpd:
            return None
        responsetype = self.post.responsetype.lower()
        if responsetype in ["timeline", "archived", "pinned", "posts", "streams"]:
            responsetype = "post"
        elif responsetype in ["messages", "message"]:
            responsetype = "message"
        else:
            # purchased items can be timeline posts or PPV messages; the raw
            # responseType says which DRM endpoint OnlyFans expects
            raw = str(self.post.post.get("responseType") or "").lower()
            responsetype = "post" if raw == "post" else "message"
        return of_env.getattr("LICENCE_URL").format(self.id, responsetype, self.post_id)

    @property
    def mass(self):
        return self._post.mass

    @mediatype.setter
    def mediatype(self, val):
        self._media["type"] = val

    @url.setter
    def url(self, val):
        self._final_url = val

    @mpd.setter
    def mpd(self, val):
        self._mpd = val

    @async_cached_property
    async def selected_quality(self):
        if self.protected is False:
            return self.normal_quality_helper()
        return await self.alt_quality_helper()

    @async_cached_property
    async def selected_quality_placeholder(self):
        return await self.selected_quality or of_env.getattr("QUALITY_UNKNOWN_DEFAULT")

    @property
    def protected(self):
        if self.mediatype not in {"Videos", "Texts", "Audios"}:
            return False
        if self.media_source.get("source"):
            return False
        if self.files_source.get("full"):
            return False
        return True

    @property
    def username(self):
        return self._post.username.lower()

    @property
    def model_id(self):
        return self._post.model_id

    @property
    def duration_string(self):
        return dates.format_seconds(self.duration) if self.duration else None

    @property
    def log(self):
        return self._log

    @property
    def size(self):
        """
        Returns the size of the media.

        Raises:
            AttributeError: If the 'size' key has not been set yet.
        """
        if "size" not in self.media:
            raise AttributeError(
                "Size is not available yet. It must be set after the request is made."
            )
        return self.media["size"]

    @log.setter
    def log(self, val):
        self._log = val

    def get_text(self):
        """The text for a file name, cleaned once. Cleaning the post's
        cleaned caption a second time turned a "-" space_replacer into "_",
        so the caption was no longer cut at textlength words."""
        # an undated item falls back to 0 (1970), as its file name does
        if self.responsetype != "Profile":
            date_str = arrow.get(self.date or 0).format(data.get_date())
            post = self._post
            if not post.text:
                # no caption: the post id, as before
                return post.file_sanitized_text
            caption = post.file_cleanup(post.text)
            # a caption that cleans to nothing, or only to spaces (or the
            # space_replacer that stands for them), names nothing
            sep = base.settings.get_settings().space_replacer or " "
            if caption.replace(sep, "").strip():
                return caption
            return self.file_cleanup(self.filename or date_str)
        date_str = arrow.get(self.date or 0).format()
        return self.file_cleanup(f"{date_str} {self.text or self.filename}")

    @async_cached_property
    async def _video_adaptation_set(self):
        """Finds and caches the first video/mp4 AdaptationSet."""
        mpd = await self.parse_mpd
        if not mpd:
            return None
        for period in mpd.periods:
            for adapt_set in filter(
                lambda x: x.mime_type == "video/mp4", period.adaptation_sets
            ):
                return adapt_set
        return None

    @async_cached_property
    async def _audio_adaptation_set(self):
        """Finds and caches the first audio/mp4 AdaptationSet."""
        mpd = await self.parse_mpd
        if not mpd:
            return None
        for period in mpd.periods:
            for adapt_set in filter(
                lambda x: x.mime_type == "audio/mp4", period.adaptation_sets
            ):
                return adapt_set
        return None

    @async_cached_property
    async def selected_video_representation(self):
        """
        Finds and caches the specific video Representation object
        based on user's quality settings.
        """
        adapt_set = await self._video_adaptation_set
        if not adapt_set:
            return None

        representations = sorted(
            adapt_set.representations, key=lambda x: x.height, reverse=True
        )
        if not representations:
            return None

        allowed = quality.get_allowed_qualities()
        # Build a map of height -> representation
        # e.g., {'1080': <Repr obj>, '720': <Repr obj>}
        available_map = {str(r.height): r for r in representations}

        # Loop from LOWEST to HIGHEST allowed
        for qual in allowed:
            if qual in available_map:
                return available_map[qual]  # Return first (lowest) match

        # Fallback: return highest available
        return representations[0]

    @async_cached_property
    async def selected_audio_representation(self):
        """Finds and caches the specific audio Representation object."""
        adapt_set = await self._audio_adaptation_set
        if not adapt_set or not adapt_set.representations:
            return None
        # Audio typically only has one representation
        return adapt_set.representations[0]

    async def mpd_video_helper(self, mpd_obj=None):
        # We ignore mpd_obj because our helper properties are cached
        adapt_set = await self._video_adaptation_set
        selected_repr = await self.selected_video_representation

        if not adapt_set or not selected_repr:
            return None

        kId = None
        for prot in adapt_set.content_protections:
            if prot.value is None:
                kId = prot.pssh[0].pssh
                break

        origname = f"{selected_repr.base_urls[0].base_url_value}"
        return {
            "origname": origname,
            "pssh": kId,
            "type": "video",
            "name": f"tempvid_{self.id}_{self.post_id}",
            "ext": "mp4",
        }

    async def mpd_audio_helper(self, mpd_obj=None):
        # We ignore mpd_obj because our helper properties are cached
        adapt_set = await self._audio_adaptation_set
        selected_repr = await self.selected_audio_representation

        if not adapt_set or not selected_repr:
            return None

        kId = None
        for prot in adapt_set.content_protections:
            if prot.value is None:
                kId = prot.pssh[0].pssh
                # escaped: a base64 PSSH can hold "+" and "/", which as a raw
                # regex would break the pattern and every log line after it
                sensitive.add_sensitive_pattern(
                    re.compile(re.escape(str(kId))), "pssh_code"
                )
                break

        origname = f"{selected_repr.base_urls[0].base_url_value}"
        return {
            "origname": origname,
            "pssh": kId,
            "type": "audio",
            "name": f"tempaudio_{self.id}_{self.post_id}",
            "ext": "mp4",
        }

    def normal_quality_helper(self):
        if self.mediatype != "Videos":
            return "source"

        allowed = quality.get_allowed_qualities()
        available = self._media.get("videoSources", {})

        # Check from highest to lowest preferred quality
        for qual in allowed:
            # Check if the quality (e.g., '240', '720', or 'source')
            # is a key in the available sources.
            if available.get(qual):
                return qual  # Return the FIRST (lowest) match we find
        # Fallback if *none* of your allowed qualities were available
        return "source"

    async def alt_quality_helper(self, mpd_obj=None):
        # We ignore mpd_obj because our helper properties are cached
        selected_repr = await self.selected_video_representation
        if not selected_repr:
            return None
        return str(selected_repr.height)

    async def _get_final_filename_async(self):
        filename = self.filename or str(self.id)
        if self.mediatype == "Videos":
            filename = re.sub("_[a-z0-9]+$", "", filename)
            quality_placeholder = await self.selected_quality_placeholder
            filename = f"{filename}_{quality_placeholder}"

        try:
            # file_cleanup puts in space_replacer
            filename = self.file_cleanup(filename)
        except Exception as e:
            log.debug(f"Error creating final filename: {e}")

        return filename
