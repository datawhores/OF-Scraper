import logging
from collections import Counter, defaultdict
from typing import Union

from rich.markup import escape

import ofscraper.commands.scraper.actions.download.utils.failure as failure
from ofscraper.classes.of.media import Media
from ofscraper.classes.of.posts import Post
from ofscraper.managers.utils.state import EActivity, string_to_activity

log = logging.getLogger("shared")


def _format_bytes(total_bytes: int) -> str:
    """Format byte counts consistently across per-creator and global summaries."""
    if total_bytes > 1024 * 1024 * 1024:
        return f"{total_bytes / (1024**3):.2f} GB"
    return f"{total_bytes / (1024**2):.2f} MB"


def _styled(text: str, style: str, on: bool) -> str:
    """``text`` in Rich ``style`` markup when ``on``, else plain."""
    return f"[{style}]{text}[/{style}]" if on else text


def _count(n: int, label: str, style: str) -> str:
    """``"<n> <label>"``, in ``style`` only when ``n`` is above zero."""
    return _styled(f"{n} {label}", style, n > 0)


def _compact_stat_str(stat_obj) -> str:
    """Compact summary string for end-of-run per-creator output, omitting zero sub-counters."""
    if isinstance(stat_obj, DownloadStats):
        parts = []
        if stat_obj.video_count:
            parts.append(_count(stat_obj.video_count, "videos", "bold green"))
        if stat_obj.audio_count:
            parts.append(_count(stat_obj.audio_count, "audios", "bold green"))
        if stat_obj.photo_count:
            parts.append(_count(stat_obj.photo_count, "photos", "bold green"))
        if stat_obj.skipped_count:
            parts.append(_count(stat_obj.skipped_count, "skipped", "bold yellow"))
        if stat_obj.failed_count:
            parts.append(_count(stat_obj.failed_count, "failed", "bold red"))
        if stat_obj.stopped_count:
            parts.append(f"{stat_obj.stopped_count} stopped")
        if stat_obj.total_bytes:
            size_str = _format_bytes(stat_obj.total_bytes)
            return f"([bold]{size_str}[/bold]) {', '.join(parts)}" if parts else f"([bold]{size_str}[/bold])"
        return ", ".join(parts)
    if isinstance(stat_obj, MetadataStats):
        parts = []
        if stat_obj.changed_video:
            parts.append(_count(stat_obj.changed_video, "videos", "bold green"))
        if stat_obj.changed_audio:
            parts.append(_count(stat_obj.changed_audio, "audios", "bold green"))
        if stat_obj.changed_photo:
            parts.append(_count(stat_obj.changed_photo, "photos", "bold green"))
        if stat_obj.unchanged_count:
            parts.append(_count(stat_obj.unchanged_count, "unchanged", "bold yellow"))
        if stat_obj.skipped_count:
            parts.append(_count(stat_obj.skipped_count, "skipped", "bold yellow"))
        if stat_obj.failed_count:
            parts.append(_count(stat_obj.failed_count, "failed", "bold red"))
        return ", ".join(parts)
    if isinstance(stat_obj, TextStats):
        parts = []
        if stat_obj.text_count:
            parts.append(_count(stat_obj.text_count, "text", "bold green"))
        if stat_obj.skipped_count:
            parts.append(f"{stat_obj.skipped_count} already saved")
        if stat_obj.failed_count:
            parts.append(_count(stat_obj.failed_count, "failed", "bold red"))
        return ", ".join(parts)
    if isinstance(stat_obj, LikeStats):
        parts = []
        if stat_obj.posts_liked:
            parts.append(_count(stat_obj.posts_liked, "liked", "bold green"))
        if stat_obj.posts_unliked:
            parts.append(_count(stat_obj.posts_unliked, "unliked", "bold green"))
        if stat_obj.posts_unchanged:
            parts.append(_count(stat_obj.posts_unchanged, "unchanged", "bold"))
        if stat_obj.posts_failed:
            parts.append(_count(stat_obj.posts_failed, "failed", "bold red"))
        return ", ".join(parts)
    return str(stat_obj)


def _has_reportable_activity(stat_obj) -> bool:
    if isinstance(stat_obj, TextStats):
        return stat_obj.text_count > 0 or stat_obj.failed_count > 0
    return (
        stat_obj.has_changes
        or getattr(stat_obj, "failed_count", 0) > 0
        or getattr(stat_obj, "posts_failed", 0) > 0
    )


class MetadataStats:
    """Holds statistics for metadata update activities."""

    def __init__(self, name: str):
        self.name = name
        self.changed_video = 0
        self.changed_audio = 0
        self.changed_photo = 0
        self.unchanged_count = 0
        self.skipped_count = 0
        self.failed_count = 0

    @property
    def total_changed(self):
        return self.changed_video + self.changed_audio + self.changed_photo

    @property
    def has_changes(self):
        return self.changed_video > 0 or self.changed_audio > 0 or self.changed_photo

    def __str__(self):
        videos_str = _count(self.changed_video, "videos", "bold green")
        audios_str = _count(self.changed_audio, "audios", "bold green")
        photos_str = _count(self.changed_photo, "photos", "bold green")
        unchanged_str = _count(self.unchanged_count, "items unchanged", "bold yellow")
        skipped_str = _count(self.skipped_count, "skipped", "bold yellow")
        failed_str = _count(self.failed_count, "failed", "bold red")
        return (
            f"({self.total_changed} changed media item total "
            f"[{videos_str}, {audios_str}, {photos_str}], "
            f"{unchanged_str}, {skipped_str}, {failed_str})"
        )


class TextStats:
    """Holds statistics for text download activities."""

    def __init__(self, name: str):
        self.name = name
        self.text_count = 0
        # text files already saved by an earlier run; a post with no
        # caption isn't counted
        self.skipped_count = 0
        self.failed_count = 0

    def __str__(self):
        text_str = _count(self.text_count, "text", "bold green")
        failed_str = _count(self.failed_count, "failed", "bold red")
        return f"\\[{text_str}, {self.skipped_count} already saved, {failed_str}]"

    @property
    def has_changes(self):
        return self.text_count > 0 or self.skipped_count > 0 or self.failed_count > 0


class DownloadStats:
    """Holds statistics for download-related activities."""

    def __init__(self, name: str):
        self.name = name
        self.total_bytes = 0
        self.video_count = 0
        self.audio_count = 0
        self.photo_count = 0
        self.skipped_count = 0
        self.failed_count = 0
        self.stopped_count = 0
        # why files failed: {reason: files}
        self.failed_reasons = Counter()
        # protected videos skipped because no DRM keys are set up
        self.missing_keys_count = 0

    @property
    def total_count(self):
        return self.video_count + self.audio_count + self.photo_count

    @property
    def has_changes(self):
        return self.total_count > 0 or self.skipped_count > 0 or self.failed_count > 0 or self.stopped_count > 0

    def __str__(self):
        # Format size
        size_str = _format_bytes(self.total_bytes)

        size_str = _styled(size_str, "bold", self.total_bytes > 0)
        videos_str = _count(self.video_count, "videos", "bold green")
        audios_str = _count(self.audio_count, "audios", "bold green")
        photos_str = _count(self.photo_count, "photos", "bold green")
        skipped_str = _count(self.skipped_count, "skipped", "bold yellow")
        failed_str = _count(self.failed_count, "failed", "bold red")
        downloads_str = _styled(
            f"{self.total_count} downloads total", "bold", self.has_changes
        )
        return (
            f"({size_str}) ({downloads_str} "
            f"\\[{videos_str}, {audios_str}, {photos_str}], "
            f"{skipped_str}, {failed_str}, {self.stopped_count} stopped)"
        )


class LikeStats:
    """Holds statistics for liking/unliking posts."""

    def __init__(self, name: str):
        self.name = name
        self.posts_checked = 0
        self.posts_liked = 0
        self.posts_unliked = 0
        self.posts_failed = 0

    @property
    def posts_changed(self):
        return self.posts_liked + self.posts_unliked

    @property
    def posts_unchanged(self):
        return self.posts_checked - self.posts_changed - self.posts_failed

    @property
    def has_changes(self):
        return self.posts_changed > 0 or self.posts_failed > 0

    def __str__(self):
        liked_str = _count(self.posts_liked, "liked", "bold green")
        unliked_str = _count(self.posts_unliked, "unliked", "bold green")
        failed_str = _count(self.posts_failed, "failed", "bold red")
        unchanged_str = _count(self.posts_unchanged, "unchanged", "bold")
        checked_str = _count(self.posts_checked, "posts checked", "bold")
        return (
            f"[{checked_str}, "
            f"({liked_str}, {unliked_str}), "
            f"{unchanged_str}, {failed_str}]"
        )


class StatsManager:
    def __init__(self):
        # Using defaultdict simplifies adding new users and activities.
        # Structure: {username: {activity_enum: StatObject}}
        self._stats = defaultdict(dict)

    def update_stats(
        self, username: str, activity: Union[str, EActivity], data_list: list
    ):
        """
        A unified entry point to update stats for any activity.
        It dispatches the data to the correct internal update method.
        """
        # Get or create the stat object first
        stat_obj = self._get_stat_obj(username, activity)
        activity_enum = (
            string_to_activity(activity) if isinstance(activity, str) else activity
        )

        # Dispatch to the correct private helper based on the activity type
        if activity_enum in [
            EActivity.ScrapeActivity.DOWNLOAD,
            EActivity.PaidActivity.SCRAPE_PAID_DOWNLOAD,
        ]:
            self._update_download_stats_helper(stat_obj, data_list)
        elif activity_enum in [
            EActivity.ScrapeActivity.LIKE,
            EActivity.ScrapeActivity.UNLIKE,
        ]:
            self._update_like_stats_helper(stat_obj, data_list)
        elif activity_enum == EActivity.ScrapeActivity.TEXT:
            self._update_text_stats_helper(stat_obj, data_list)
        elif activity_enum in [
            EActivity.ScrapeActivity.METADATA,
            EActivity.PaidActivity.SCRAPE_PAID_METADATA,
        ]:
            self._update_metadata_stats_helper(stat_obj, data_list)

    def update_and_print_stats(
        self,
        username: str,
        activity: Union[str, EActivity],
        data_list: list,
        ignore_missing=False,
    ):
        """
        A convenience method that updates the stats for an activity and then
        immediately prints the summary for that specific activity.
        """
        self.update_stats(username, activity, data_list)
        self.print_user_activity_summary(
            username, activity, ignore_missing=ignore_missing
        )
    def print_summary_by_activity(self):
        """Builds a complete summary string grouped by activity and logs it once."""
        if not self._stats:
            return

        stats_by_activity = defaultdict(list)
        for username, activity_dict in self._stats.items():
            for activity, stat_obj in activity_dict.items():
                stats_by_activity[activity].append((username, stat_obj))

        if not stats_by_activity:
            return

        output_lines = ["\n\n--- Final Stats Summary ---"]
        any_active = False
        for activity in sorted(stats_by_activity.keys(), key=lambda x: x.name):
            user_stat_list = stats_by_activity[activity]
            active = [
                (username, stat_obj)
                for username, stat_obj in sorted(user_stat_list, key=lambda x: x[0])
                if _has_reportable_activity(stat_obj)
            ]
            if active:
                any_active = True
            unchanged_count = len(user_stat_list) - len(active)

            activity_header = escape(user_stat_list[0][1].name)
            output_lines.append(f"\n--- {activity_header} ---")

            for username, stat_obj in active:
                prefix = escape(f"[{username}][{stat_obj.name}]")
                output_lines.append(f"[bold]{prefix}[/bold] {_compact_stat_str(stat_obj)}")
            if unchanged_count:
                label = "creator" if unchanged_count == 1 else "creators"
                output_lines.append(f"{unchanged_count} unchanged {label}")

        # When only a single creator and activity had reportable changes,
        # print_user_activity_summary() already reported it; skip the duplicate block.
        if any_active and len(self._stats) == 1 and len(stats_by_activity) == 1:
            return
        (log.warning if any_active else log.info)("\n".join(output_lines))

    def print_user_activity_summary(
        self, username: str, activity: Union[str, EActivity], ignore_missing=False
    ):
        """
        Prints a formatted summary for a single activity for a specific user.
        The prefix is bolded only if there are non-zero stats.
        """
        try:
            activity_enum = (
                string_to_activity(activity) if isinstance(activity, str) else activity
            )
            stat_obj = self._stats[username][activity_enum]

            # Create the plain prefix first
            prefix = escape(f"[{username}][{stat_obj.name}]")

            # Conditionally apply bolding based on the has_changes property
            formatted_prefix = (
                f"[bold]{prefix}[/bold]" if stat_obj.has_changes else prefix
            )

            # Build the final output string and log it once
            output_string = f"{formatted_prefix} {stat_obj}\n"
            log.warning(output_string)

        except KeyError as err:
            if not ignore_missing:
                raise KeyError(
                    f"No statistics found for user '{username}' and activity '{activity}'."
                ) from err

    def clear_scraper_activity_stats(self):
        """
        Removes all stat entries for any activity that is a ScrapeActivity
        across all users, while leaving other activity types untouched.
        """
        self._clear_group_stats(EActivity.ScrapeActivity)
        # a new run: the timeline's full-rescan hint may show again
        import ofscraper.data.api.common.scan_range as scan_range

        scan_range.reset_hint()
        log.debug("Cleared scrape activity statistics.")

    def clear_paid_stats(self):
        """
        Removes all stat entries for any activity that is a PaidActivity
        across all users, while leaving other activity types untouched.
        """
        self._clear_group_stats(EActivity.PaidActivity)

    def _clear_group_stats(self, group):
        """Removes every user's stats for the activities in ``group``."""
        for user_activities in list(self._stats.values()):
            for activity in [a for a in user_activities if isinstance(a, group)]:
                del user_activities[activity]

    def clear_activity_stats(self, activity: Union[str, EActivity]):
        """
        Removes all stat entries for a specific activity across all users.
        This is useful for resetting counters before a new run.
        """
        # Convert the activity string to an enum for consistent key lookup
        activity_enum = (
            string_to_activity(activity) if isinstance(activity, str) else activity
        )

        # Iterate through all users in the stats dictionary
        for username in list(self._stats.keys()):
            # Use .pop() to safely remove the key if it exists
            self._stats[username].pop(activity_enum, None)

    def clear_all_stats(self):
        """
        Resets all statistics for all users and all activities.
        """
        self._stats = defaultdict(dict)
        log.debug("All statistics have been cleared.")

    def _update_download_stats_helper(
        self, stat_obj: DownloadStats, media_list: list[Media]
    ):
        """Private helper to update download stats."""
        for media in media_list:
            if getattr(media, "download_stopped", False):
                stat_obj.stopped_count += 1
            elif getattr(media, "download_unstarted", False):
                continue
            elif not media.download_attempted:
                stat_obj.skipped_count += 1
                if getattr(media, "download_reason", None) == failure.MISSING_KEYS:
                    stat_obj.missing_keys_count += 1
            elif not media.download_succeeded:
                stat_obj.failed_count += 1
                stat_obj.failed_reasons[
                    getattr(media, "download_failure", None) or failure.OTHER
                ] += 1
            else:
                stat_obj.total_bytes += media.size or 0
                mtype = media.mediatype.lower()
                if mtype == "videos":
                    stat_obj.video_count += 1
                elif mtype == "audios":
                    stat_obj.audio_count += 1
                elif mtype == "images":
                    stat_obj.photo_count += 1

    def _update_like_stats_helper(self, stat_obj: LikeStats, post_list: list[Post]):
        """Private helper to update like stats."""
        for post in post_list:
            stat_obj.posts_checked += 1
            if post.favorited and post.like_success:
                stat_obj.posts_liked += 1
            elif not post.favorited and post.like_success:
                stat_obj.posts_unliked += 1
            elif not post.like_success:
                stat_obj.posts_failed += 1

    def _update_text_stats_helper(self, stat_obj: TextStats, post_list: list[Post]):
        """Private helper to update text download stats."""
        for post in post_list:
            if post.text_status == "saved":
                stat_obj.text_count += 1
            elif post.text_status == "exists":
                stat_obj.skipped_count += 1
            elif post.text_status == "failed":
                stat_obj.failed_count += 1

    def _update_metadata_stats_helper(
        self, stat_obj: MetadataStats, media_list: list[Media]
    ):
        """Private helper that contains the loop logic for metadata stats."""
        for media in media_list:
            if not media.metadata_attempted:
                stat_obj.skipped_count += 1
            elif media.metadata_succeeded is False:
                stat_obj.failed_count += 1
            elif media.metadata_succeeded is True:
                mtype = media.mediatype.lower()
                if mtype == "videos":
                    stat_obj.changed_video += 1
                elif mtype == "audios":
                    stat_obj.changed_audio += 1
                elif mtype == "images":
                    stat_obj.changed_photo += 1
            elif media.metadata_succeeded is None:  # Unchanged
                stat_obj.unchanged_count += 1

    def _get_user_summary_string(self, username: str) -> str:
        if username not in self._stats:
            return ""
        lines = []

        for stat_obj in self._stats[username].values():
            prefix = escape(f"[{username}][{stat_obj.name}]")
            # Conditionally apply bolding based on the has_changes property
            formatted_prefix = (
                f"[bold]{prefix}[/bold]" if stat_obj.has_changes else prefix
            )
            lines.append(f"{formatted_prefix} {stat_obj}")
        return "\n".join(lines) if len(lines) > 1 else ""

    def _get_stat_obj(self, username: str, activity: Union[str, EActivity]):
        """
        Internal factory that gets or creates the correct stat object
        for any given activity.
        """
        activity_enum = (
            string_to_activity(activity) if isinstance(activity, str) else activity
        )

        if activity_enum not in self._stats[username]:
            activity_name = activity_enum.name.capitalize()

            # Route to the correct Stat class based on the enum member
            if activity_enum in [
                EActivity.ScrapeActivity.METADATA,
                EActivity.PaidActivity.SCRAPE_PAID_METADATA,
            ]:
                self._stats[username][activity_enum] = MetadataStats(
                    name=f"Action {activity_name}"
                )
            elif activity_enum == EActivity.ScrapeActivity.TEXT:
                self._stats[username][activity_enum] = TextStats(
                    name="Action Text Download"
                )
            elif activity_enum in [
                EActivity.ScrapeActivity.LIKE,
                EActivity.ScrapeActivity.UNLIKE,
            ]:
                self._stats[username][activity_enum] = LikeStats(
                    name=f"Action {activity_name}"
                )
            else:  # Default for DOWNLOAD and SCRAPE_PAID_DOWNLOAD
                self._stats[username][activity_enum] = DownloadStats(
                    name=f"Action {activity_name}"
                )

        return self._stats[username][activity_enum]

    def failed_count(self) -> int:
        """Total failed items recorded across all users and activities."""
        total = 0
        for activity_dict in self._stats.values():
            for stat_obj in activity_dict.values():
                total += getattr(stat_obj, "failed_count", 0)
                total += getattr(stat_obj, "posts_failed", 0)
        return total

    def totals(self, per_creator=False) -> dict:
        """The run's totals across all creators and activities, as a plain dict.

        ``downloads``: videos, audios, photos, skipped, failed, stopped and
        bytes; ``metadata``: videos, audios and photos changed, unchanged and
        failed; ``text``: saved, skipped (already saved by an earlier run) and
        failed; ``creators_active``: how
        many creators had any activity. With per_creator, ``per_creator`` also
        lists each creator's downloads (username, new_files, bytes, failed),
        in name order.
        """
        downloads = dict.fromkeys(
            ("videos", "audios", "photos", "skipped", "failed", "stopped", "bytes"), 0
        )
        metadata = dict.fromkeys(("videos", "audios", "photos", "unchanged", "failed"), 0)
        text = dict.fromkeys(("saved", "skipped", "failed"), 0)
        active = set()
        creators = {}
        for username, activity_dict in self._stats.items():
            for stat_obj in activity_dict.values():
                if stat_obj.has_changes:
                    active.add(username)
                if isinstance(stat_obj, DownloadStats):
                    downloads["videos"] += stat_obj.video_count
                    downloads["audios"] += stat_obj.audio_count
                    downloads["photos"] += stat_obj.photo_count
                    downloads["skipped"] += stat_obj.skipped_count
                    downloads["failed"] += stat_obj.failed_count
                    downloads["stopped"] += stat_obj.stopped_count
                    downloads["bytes"] += stat_obj.total_bytes
                    mine = creators.setdefault(
                        username,
                        {"username": username, "new_files": 0, "bytes": 0, "failed": 0},
                    )
                    mine["new_files"] += stat_obj.total_count
                    mine["bytes"] += stat_obj.total_bytes
                    mine["failed"] += stat_obj.failed_count
                elif isinstance(stat_obj, MetadataStats):
                    metadata["videos"] += stat_obj.changed_video
                    metadata["audios"] += stat_obj.changed_audio
                    metadata["photos"] += stat_obj.changed_photo
                    metadata["unchanged"] += stat_obj.unchanged_count
                    metadata["failed"] += stat_obj.failed_count
                elif isinstance(stat_obj, TextStats):
                    text["saved"] += stat_obj.text_count
                    text["skipped"] += stat_obj.skipped_count
                    text["failed"] += stat_obj.failed_count
        result = {
            "downloads": downloads,
            "metadata": metadata,
            "text": text,
            "creators_active": len(active),
        }
        if per_creator:
            result["per_creator"] = [creators[name] for name in sorted(creators)]
        return result

    def _why_not_downloaded(self) -> list:
        """The summary's lines on why files failed, or were skipped for want
        of DRM keys. Empty when there's nothing to explain."""
        reasons, missing_keys = Counter(), 0
        for activity_dict in self._stats.values():
            for stat_obj in activity_dict.values():
                if isinstance(stat_obj, DownloadStats):
                    reasons += stat_obj.failed_reasons
                    missing_keys += stat_obj.missing_keys_count
        lines = []
        if reasons:
            lines.append("\nWhy files failed:")
            lines.extend(f" ➜ {count}: {reason}" for reason, count in reasons.most_common())
        if missing_keys:
            videos = "protected video" if missing_keys == 1 else "protected videos"
            lines.append(
                f"\n{missing_keys} {videos} skipped: no DRM keys are set up"
                " (client-id and private-key in the config's CDM options)"
            )
        return lines

    def print_global_summary(self):
        """Builds and logs a grand total summary across all models and activities."""
        if not self._stats:
            return

        totals = self.totals()
        d, m, t = totals["downloads"], totals["metadata"], totals["text"]
        dl_vids, dl_auds, dl_pics = d["videos"], d["audios"], d["photos"]
        dl_skip, dl_fail, dl_stop, dl_bytes = d["skipped"], d["failed"], d["stopped"], d["bytes"]
        meta_vids, meta_auds, meta_pics = m["videos"], m["audios"], m["photos"]
        meta_unchanged, meta_fail = m["unchanged"], m["failed"]
        text_count, text_skip, text_fail = t["saved"], t["skipped"], t["failed"]


        # 4. Build the Output String
        has_dl = any([dl_vids, dl_auds, dl_pics, dl_skip, dl_fail, dl_stop])
        # metadata not attempted, summed apart from the totals above
        meta_skip = sum(
            stat_obj.skipped_count
            for activity_dict in self._stats.values()
            for stat_obj in activity_dict.values()
            if isinstance(stat_obj, MetadataStats)
        )
        has_meta = any([meta_vids, meta_auds, meta_pics, meta_unchanged, meta_skip, meta_fail])
        has_text = any([text_count, text_skip, text_fail])
        like_stats = [
            stat_obj
            for activity_dict in self._stats.values()
            for stat_obj in activity_dict.values()
            if isinstance(stat_obj, LikeStats)
        ]
        posts_liked = sum(s.posts_liked for s in like_stats)
        posts_unliked = sum(s.posts_unliked for s in like_stats)
        posts_like_unchanged = sum(s.posts_unchanged for s in like_stats)
        posts_like_failed = sum(s.posts_failed for s in like_stats)
        has_like = any([posts_liked, posts_unliked, posts_like_unchanged, posts_like_failed])

        if not (has_dl or has_meta or has_text or has_like):
            log.info("Run complete: no new items, updates, or failures.")
            return

        output_lines = [
            "\n" + "=" * 50,
            "📊 GLOBAL RUN TOTALS (ALL MODELS)",
            "=" * 50
        ]

        if has_dl:
            total_dl = dl_vids + dl_auds + dl_pics
            output_lines.append("\n--- MEDIA DOWNLOADS ---")
            if total_dl:
                output_lines.append(f" ➜ TOTAL ITEMS: {total_dl}")
            if dl_bytes:
                output_lines.append(f" ➜ TOTAL DATA:  {_format_bytes(dl_bytes)}")
            if dl_vids:
                output_lines.append(f" ➜ VIDEOS:      {dl_vids} downloaded")
            if dl_auds:
                output_lines.append(f" ➜ AUDIOS:      {dl_auds} downloaded")
            if dl_pics:
                output_lines.append(f" ➜ IMAGES:      {dl_pics} downloaded")
            if dl_skip:
                output_lines.append(f" ➜ SKIPPED:     {dl_skip} overall")
            if dl_fail:
                output_lines.append(f" ➜ FAILED:      {dl_fail} overall")
            if dl_stop:
                output_lines.append(f" ➜ STOPPED:     {dl_stop} overall")
            output_lines.extend(self._why_not_downloaded())
            if dl_fail:
                output_lines.append(
                    "\nSome downloads failed: run `ofscraper doctor --online` to check your"
                    " setup (auth, ffmpeg, DRM key files, folders)"
                )

        if has_meta:
            total_meta = meta_vids + meta_auds + meta_pics
            output_lines.append("\n--- METADATA UPDATES ---")
            if total_meta:
                output_lines.append(f" ➜ TOTAL CHANGED: {total_meta}")
            if meta_vids:
                output_lines.append(f" ➜ VIDEOS:        {meta_vids} changed")
            if meta_auds:
                output_lines.append(f" ➜ AUDIOS:        {meta_auds} changed")
            if meta_pics:
                output_lines.append(f" ➜ IMAGES:        {meta_pics} changed")
            if meta_unchanged:
                output_lines.append(f" ➜ UNCHANGED:     {meta_unchanged} overall")
            if meta_skip:
                output_lines.append(f" ➜ SKIPPED:       {meta_skip} overall")
            if meta_fail:
                output_lines.append(f" ➜ FAILED:        {meta_fail} overall")

        if has_text:
            output_lines.append("\n--- TEXT / MESSAGES ---")
            if text_count:
                output_lines.append(f" ➜ SAVED:         {text_count}")
            if text_skip:
                output_lines.append(f" ➜ ALREADY SAVED: {text_skip}")
            if text_fail:
                output_lines.append(f" ➜ FAILED:        {text_fail}")

        if has_like:
            output_lines.append("\n--- LIKES / UNLIKES ---")
            if posts_liked:
                output_lines.append(f" ➜ LIKED:         {posts_liked}")
            if posts_unliked:
                output_lines.append(f" ➜ UNLIKED:       {posts_unliked}")
            if posts_like_unchanged:
                output_lines.append(f" ➜ UNCHANGED:     {posts_like_unchanged}")
            if posts_like_failed:
                output_lines.append(f" ➜ FAILED:        {posts_like_failed}")

        output_lines.append("\n" + "=" * 50 + "\n")

        # 5. Log the final warning block
        log.warning("\n".join(output_lines))