import logging
from typing import Iterable

import ofscraper.data.api.profile as profile
import ofscraper.filters.media.filters as helpers
import ofscraper.utils.settings as settings
from ofscraper.classes.of.media import Media
from ofscraper.classes.of.posts import BLOCK_ADS, Post

log = logging.getLogger("shared")


class PostCollection:
    """
    Manages a de-duplicated collection of Post objects. It orchestrates
    the filtering and preparation of posts and their media for various actions.
    """

    def __init__(self, model_id=None, username=None, mode="download"):
        """
        Initializes an empty collection for posts.

        Args:
            model_id (int, optional): The model's ID. Defaults to None.
            username (str, optional): The model's username. Defaults to None.
            mode (str, optional): The operating mode ('download' or 'metadata'). Defaults to 'download'.
        """
        self.username = username
        self.model_id = model_id
        self.mode = mode
        self._posts_map = {}
        self._media_by_id = None
        self._left_out_logged = False
        # reason -> media the final filters left out ("already downloaded")
        self.left_out = {}
        self.scanned_areas = set()
        log.debug(f"Initialized PostCollection for {username}")

    @property
    def posts(self) -> list[Post]:
        """Returns a list of the unique Post objects in the collection."""
        return list(self._posts_map.values())

    @property
    def all_media(self) -> list:
        """
        Collects EVERY media item from EVERY post in the collection,
        regardless of filtering. This is useful for creating a master list.
        """
        return [media for post in self.posts for media in post.all_media]

    @property
    def all_unique_media(self) -> list:
        """
        Takes ALL media from the collection and applies a specific, short
        sequence of download-related filters.

        Returns:
            list: A list of unique Media objects.
        """
        log.debug("Filtering all media with specific download filter sequence...")

        # Start with every piece of media in the collection
        media_to_filter = self.all_media

        # Apply the exact filter sequence you requested
        filtered_media = helpers.dupefiltermedia(media_to_filter)
        log.debug(f"Returning {len(filtered_media)} items after specific filtering.")
        return filtered_media

    def get_media_by_types(self, mediatypes: list[str] or str) -> list:
        """
        Filters all media in the collection by one or more media types.

        Args:
            mediatypes (list[str] or str): A string (e.g., 'videos') or a list of strings
                                        (e.g., ['images', 'gifs']) to filter by.

        Returns:
            list: A flat list of all Media objects that match the given type(s).
        """
        if isinstance(mediatypes, str):
            mediatypes = [mediatypes]

        # Use a set for efficient lookup, and normalize to lowercase for robust matching
        target_types = {t.lower() for t in mediatypes}

        all_media = self.all_media  # Use the existing property to get all media

        # Return a new list containing only media of the matching types
        return [media for media in all_media if media.mediatype.lower() in target_types]

    def add_post(self, item, actions: list[str] = None, overwrite=False):
        """
        Adds a single item (Post, Media, or dict) and returns the resulting Post object.
        """
        if isinstance(item, Iterable):
            raise Exception("item must not be a iteratable")
        return self._process_and_add_post(item, actions or [], overwrite=overwrite)

    def add_posts(self, items: list, actions: list[str] = None, overwrite=False):
        """
        Adds a list of items (Posts, Media, or dicts) to the collection.
        """
        if not isinstance(items, list):
            items = [items]
        actions = actions or []
        new_posts_added = 0
        for item in items:
            # Call the single-item processor
            post = self._process_and_add_post(item, actions, overwrite)
            if post:  # You can track how many were successfully added
                new_posts_added += 1

        if new_posts_added > 0:
            log.info(f"Added {new_posts_added} posts to the collection")

    def get_media_to_download(self) -> list:
        """
        Gets the final, filtered list of media for DOWNLOAD mode.
        """
        filtersettings = settings.get_settings().mediatypes
        log.debug(f"filtering Media to {','.join(filtersettings)}")

        all_media = self._get_prepared_media_from_download_candidates()

        log.debug("Applying final 'download' mode filters to media list...")
        all_media = helpers.seperate_self(all_media)
        all_media = helpers.dupefiltermedia(all_media)
        all_media = helpers.skip_purchased_copies(
            all_media, username=self.username, model_id=self.model_id
        )
        all_media = helpers.previous_download_filter(
            all_media, username=self.username, model_id=self.model_id, left_out=self.left_out
        )
        all_media = helpers.ele_count_filter(all_media, username=self.username)
        all_media = helpers.final_media_sort(all_media)

        log.debug(f"Returning {len(all_media)} final media items for download.")
        self.log_left_out()
        return all_media

    def get_media_for_metadata(self) -> list:
        """
        Gets the final, filtered list of media for METADATA mode.
        """
        all_media = self._get_prepared_media_for_metadata()

        log.debug("Applying final 'metadata' mode filters to media list...")
        all_media = helpers.seperate_self(all_media)
        all_media = helpers.previous_download_filter(
            all_media, username=self.username, model_id=self.model_id, left_out=self.left_out
        )
        all_media = helpers.ele_count_filter(all_media, username=self.username)
        all_media = helpers.final_media_sort(all_media)

        log.debug(f"Returning {len(all_media)} final media items for metadata.")
        self.log_left_out()
        return all_media

    def log_left_out(self):
        """Say once how many media were left out as already downloaded or by
        the per-post filters (by setting), so a run that downloads less than
        expected says why."""
        if self._left_out_logged:
            return
        # with --self-media-only the creator's own media was never wanted
        posts = helpers.own_posts(self.posts) if settings.self_media_only() else self.posts
        totals = {}
        for post in posts:
            for setting, count in (post.left_out or {}).items():
                totals[setting] = totals.get(setting, 0) + count
        downloaded = self.left_out.get("already downloaded", 0)
        if not totals and not downloaded:
            return
        self._left_out_logged = True
        reasons = [f"{count} by {setting}" for setting, count in totals.items()]
        hint = ""
        if downloaded:
            reasons.insert(0, f"{downloaded} already downloaded")
            if settings.get_settings().command == "metadata":
                hint = " (Force All / --force-all updates their metadata too)"
            else:
                hint = (
                    " (Force All / --force-all downloads them again,"
                    " Verify Library resets missing files, or manual --url for one post)"
                )
        total = downloaded + sum(totals.values())
        log.info(
            f"[{self.username}] {total} media left out: {', '.join(reasons)}{hint}"
        )
        blocked = [f"{p.responsetype} {p.id}" for p in posts if (p.left_out or {}).get(BLOCK_ADS)]
        if blocked:
            # to check for posts that aren't ads
            log.debug(f"[{self.username}] posts left out by block_ads: {', '.join(blocked)}")

    def get_media_for_processing(self):
        if settings.get_settings().command == "metadata":
            return self.get_media_for_metadata()
        else:
            return self.get_media_to_download()

    def get_posts_to_like(self) -> list[Post]:
        """
        Gets the final, filtered list of posts to be liked. This method is now
        self-contained and includes the full preparation and filtering pipeline.
        """
        # 1. Determine the action type ('like' or 'unlike') from settings.
        like_action = None
        if "like" in settings.get_settings().actions:
            like_action = True
        elif "unlike" in settings.get_settings().actions:
            like_action = False
        else:
            # If neither action is specified, there's nothing to do.
            log.debug(
                "Skipping like filtering because 'like' or 'unlike' not in actions."
            )
            return []

        like_candidates = helpers.selected_posts(
            [post for post in self.posts if post.is_like_candidate]
        )
        log.info(f"Found {len(like_candidates)} posts in areas eligible for liking.")

        actionable_posts = []
        for post in like_candidates:
            post.prepare_post_for_like(like_action=like_action)
            if post.is_actionable_like:
                actionable_posts.append(post)
        log.debug(f"{len(actionable_posts)} posts are actionable for liking.")

        final_posts_to_like = helpers.sort_by_date(actionable_posts)
        final_posts_to_like = helpers.dupefilterPost(final_posts_to_like)
        final_posts_to_like = helpers.temp_post_filter(final_posts_to_like)
        final_posts_to_like = helpers.final_post_sort(final_posts_to_like)

        log.info(f"Returning {len(final_posts_to_like)} final posts to be liked.")
        return final_posts_to_like

    def get_posts_for_text_download(self) -> list[Post]:
        """
        Filters the list of text candidates to get the final list of posts
        whose text should be downloaded.
        """
        if "download" not in settings.get_settings().actions:
            return []
        if not settings.get_settings().text:
            return []
        text_candidates = helpers.selected_posts(
            [post for post in self.posts if post.is_text_candidate]
        )
        log.info(
            f"Found {len(text_candidates)} posts in areas eligible for text download."
        )

        self._see_who_is_advertised()
        posts_for_text = helpers.sort_by_date(text_candidates)
        posts_for_text = helpers.dupefilterPost(posts_for_text)
        posts_for_text = helpers.temp_post_filter(posts_for_text)
        posts_for_text = helpers.post_text_filter(posts_for_text)
        posts_for_text = helpers.post_neg_text_filter(posts_for_text)
        posts_for_text = helpers.post_ads_filter(posts_for_text)
        posts_for_text = helpers.mass_msg_filter(posts_for_text)

        # With a type filter, keep captions only for posts with a matching item.
        posts_for_text = helpers.captions_by_media_type(posts_for_text)

        posts_for_text = helpers.final_post_sort(posts_for_text)

        log.info(
            f"Found {len(posts_for_text)} posts for text download after final filtering."
        )
        return posts_for_text

    def update_info(self, username: str = None, model_id: str = None):
        if username:
            self.username = username
        if model_id:
            self.model_id = model_id

    def _get_media_by_id(self) -> dict:
        if self._media_by_id is None:
            index = {}
            for media in self.all_media:
                index.setdefault(media.id, []).append(media)
            self._media_by_id = index
        return self._media_by_id

    def find_all_media_with_id(self, id):
        return list(self._get_media_by_id().get(id, ()))

    def times_media_id_found(self, id):
        return len(self._get_media_by_id().get(id, ()))

    def find_media_item(self, id, post_id=None):
        found = self._get_media_by_id().get(id, ())
        if post_id is not None:
            return next(
                (media for media in found if media.post_id == post_id),
                None,
            )
        if found:
            return found[0]

    def posts_with_media_id(self, id):
        found = self._get_media_by_id().get(id, ())
        return list(set(map(lambda x: x.post_id, found)))

    def _see_who_is_advertised(self):
        """Before the first post is judged: whether it's an ad may depend on
        who the others advertise."""
        if settings.get_settings().block_ads:
            for post in self.posts:
                profile.saw_advertised(post.model_id, post.advertised)

    def _get_prepared_media_from_download_candidates(self) -> list:
        """
        Private helper to get download candidates, run per-post filtering,
        and return the aggregated list of media before final filtering.
        """
        candidate_posts = [post for post in self.posts if post.is_download_candidate]
        log.debug(f"Found {len(candidate_posts)} posts marked as download candidates.")

        self._see_who_is_advertised()
        for post in candidate_posts:
            post.prepare_media_for_download()

        all_media = [
            media for post in candidate_posts for media in post.media_to_download
        ]
        log.debug(f"Aggregated {len(all_media)} media items before final filtering.")
        return all_media

    def _get_prepared_media_for_metadata(self) -> list:
        """
        Private helper for getting METADATA candidates.
        """
        # This uses the specific metadata flag
        candidate_posts = [post for post in self.posts if post.is_metadata_candidate]
        log.info(f"Found {len(candidate_posts)} posts marked as metadata candidates.")
        self._see_who_is_advertised()
        for post in candidate_posts:
            post.prepare_media_for_metadata()

        all_media = [
            media for post in candidate_posts for media in post.media_for_metadata
        ]
        log.debug(f"Aggregated {len(all_media)} media items for metadata processing.")
        return all_media

    def _previous_key(self, post, key, overwrite):
        """A refresh may correct the area. Older purchases can lack a type.

        In either case, match across kinds only if all media IDs agree. A
        post without media has nothing to match by, so it keeps its own key,
        also with overwrite.
        """
        if key in self._posts_map or not post.post_media:
            return key
        for kind in ("post", "message", "purchase", "story", "profile"):
            candidate = (kind, str(post.id))
            other = self._posts_map.get(candidate)
            if other is None:
                continue
            # the same test post_key uses for a purchase of unknown kind
            if not overwrite and not any(
                helpers.is_untyped_purchase(p) for p in (post, other)
            ):
                continue
            if {m.id for m in other.all_media} == {m.id for m in post.all_media}:
                return candidate
        return key

    def _process_and_add_post(self, item, actions: list[str], overwrite: bool):
        """Keep the best copy and all actions requested for the same post."""
        if isinstance(item, Media):
            item = item.post
        if isinstance(item, dict):
            item = Post(item, self.model_id, self.username, mode=self.mode)
        if not isinstance(item, Post) or not item.post.get("id"):
            log.info("Skipping invalid post or missing ID")
            return None

        key = helpers.post_key(item)
        old_key = self._previous_key(item, key, overwrite)
        previous = None if overwrite else self._posts_map.get(old_key)
        kept = helpers.preferred_post(previous, item)
        if old_key != key and kept is item:
            del self._posts_map[old_key]
        self._posts_map[helpers.post_key(kept)] = kept
        self._media_by_id = None

        if previous is not None and previous is not item:
            other = previous if kept is item else item
            kept.is_like_candidate |= other.is_like_candidate
            kept.is_download_candidate |= other.is_download_candidate
            kept.is_text_candidate |= other.is_text_candidate
            kept.is_metadata_candidate |= other.is_metadata_candidate
            if other.responsetype != "Paid" or getattr(other, "found_outside_purchased", False):
                kept.found_outside_purchased = True

        kept.is_like_candidate |= "like" in actions
        kept.is_download_candidate |= "download" in actions
        kept.is_text_candidate |= "text" in actions
        kept.is_metadata_candidate |= "metadata" in actions
        return kept
