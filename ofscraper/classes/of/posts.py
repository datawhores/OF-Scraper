import json
import logging

import arrow

import ofscraper.classes.of.base as base
import ofscraper.classes.of.fields as fields
import ofscraper.classes.of.media as Media
import ofscraper.data.api.profile as profile
import ofscraper.filters.media.filters as helpers
import ofscraper.utils.ads as ads
import ofscraper.utils.config.data as data
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.settings as settings
from ofscraper.utils.config.naming_check import RESPONSETYPE_KEYS

log = logging.getLogger("shared")

# The areas block_ads judges as posts (Post.is_ad)
POST_AREAS = ("Timeline", "Archived", "Pinned", "Streams")

BLOCK_ADS = "block_ads"
# Each per-post media filter, with the setting a user would change to keep
# what it leaves out (reported by PostCollection.log_left_out).
MEDIA_FILTERS = (
    ("--media-type or download_options.filter", helpers.mediatype_type_filter),
    ("--after or --before", helpers.posts_date_filter_media),
    ("--only-timed or --skip-timed", helpers.temp_post_filter),
    ("--filter", helpers.post_text_filter),
    ("--neg-filter", helpers.post_neg_text_filter),
    (BLOCK_ADS, helpers.post_ads_filter),
    ("--protected-only or --normal-only", helpers.download_type_filter),
    ("--mass-only or --mass-skip", helpers.mass_msg_filter),
    (
        "--length-min, --length-max, length_min or length_max",
        helpers.media_length_filter,
    ),
    ("--media-id", helpers.media_id_filter),
    ("--post-id", helpers.post_id_filter),
)


def responsetype_folder(responsetype, config=None):
    """The folder an area's posts are saved under, from the responsetype
    section, for a post that isn't archived: the area capitalized when it
    sets none ("messages" -> "Messages")"""
    response_key = str(responsetype).lower()
    response_key = RESPONSETYPE_KEYS.get(response_key, response_key)
    response = data.responsetype(config=config).get(response_key)
    if response in (None, ""):
        return str(responsetype).capitalize()
    return response.capitalize()


def archived_folder(config=None):
    """The folder archived posts are saved under, whatever their area"""
    return (data.get_archived_responsetype(config=config) or "Archived").capitalize()


class Post(base.base):
    """
    Represents a single post from OnlyFans.
    This class holds its own data and the logic to perform detailed filtering on its media.
    Its eligibility for actions is determined externally and stored in boolean flags.
    """

    def __init__(
        self,
        post,
        model_id,
        username,
        responsetype=None,
        label=None,
        mode="download",
        purchased=False,
    ):
        super().__init__()
        self._post = post
        self._data = fields.PostData.from_api(post)
        self._favorited = bool(self._data.is_favorite)
        self._model_id = int(model_id) if model_id else None
        self._username = username
        self._responsetype = responsetype
        self._label = label
        self._all_media_cache = None
        # from the purchases list, for a caller that keeps the post's own type
        self._purchased = purchased

        self.is_download_candidate = False
        self.is_like_candidate = False
        self.is_text_candidate = False

        self.is_actionable_like = False

        self.like_attempted = False
        self.like_success = None

        # "saved", "exists" (already saved) or "failed"; None when the post
        # has no text to save
        self.text_status = None

        self.is_metadata_candidate = False

        self.media_for_metadata = []
        self.media_to_download = []
        # setting -> how many of this post's media the filters left out,
        # counted the first time the filters run (None until then)
        self.left_out = None

    # --------------------------------------------------------------------------------
    # --- Action Preparation & Marking Methods ---
    # --------------------------------------------------------------------------------

    def prepare_media_for_download(self):
        """
        Processes this post's media to determine which items are candidates
        for download, assuming this post has already been marked as a download candidate.
        """
        media = self.media
        if self.media_to_download:
            return self.media_to_download
        if not media:
            return []
        media = self._apply_media_filters(media)
        self.media_to_download = media
        return media

    def prepare_media_for_metadata(self):
        """
        Processes this post's media to determine which items are candidates
        for download, assuming this post has already been marked as a download candidate.
        """
        media = self.media
        if self.media_for_metadata:
            return self.media_for_metadata
        if not media:
            return []
        media = self._apply_media_filters(media)
        self.media_for_metadata = media
        return media

    def prepare_post_for_like(self, like_action=True):
        """
        Determines if this post is specifically actionable for a like/unlike,
        assuming this post has already been marked as a like candidate.
        """
        is_candidate = self.opened and self.responsetype in {
            "Timeline",
            "Archived",
            "Pinned",
            "Streams",
        }
        if not is_candidate:
            self.is_actionable_like = False
            return

        if like_action and not self.favorited:
            self.is_actionable_like = True
        elif not like_action and self.favorited:
            self.is_actionable_like = True
        else:
            self.is_actionable_like = False

    def mark_post_liked(self, success=True):
        """
        Updates the success status of the post after a like/unlike attempt.
        """
        self.like_attempted = True
        self.like_success = success
        if success:
            self._post["isFavorite"] = self._favorited = True
            self.is_actionable_like = False

    def mark_post_unliked(self, success=True):
        """
        Updates the success status of the post after a like/unlike attempt.
        """
        self.like_attempted = True
        self.like_success = success
        if success:
            self._post["isFavorite"] = self._favorited = False
            self.is_actionable_like = False

    def mark_like_attempt(self):
        """
        Updates the status of the post before a like/unlike attempt.
        """
        self.like_attempted = True

    def mark_text(self, status: str):
        """Records what became of the post's text file: "saved", "exists"
        or "failed"."""
        self.text_status = status

    # --------------------------------------------------------------------------------
    # --- Data Access Properties (Complete) ---
    # --------------------------------------------------------------------------------

    @property
    def post_media(self):
        return self._data.media or []

    @property
    def label(self):
        return self._label.capitalize() if self._label else None

    @property
    def label_string(self):
        return self.label or "None"

    @property
    def post(self):
        return self._post

    @property
    def model_id(self):
        return self._model_id

    @property
    def username(self):
        return self._username.lower() if self._username else None

    @property
    def archived(self):
        return 1 if self._data.is_archived else 0

    @property
    def pinned(self):
        return 1 if self._data.is_pinned else 0

    @property
    def stream(self):
        return 1 if self._data.stream_id else 0

    @property
    def favorited(self):
        return self._favorited

    @property
    def opened(self):
        return 1 if self._data.is_opened else 0

    @property
    def regular_timeline(self):
        return not self.archived and not self.pinned

    @property
    def db_sanitized_text(self):
        return self.db_cleanup(self.text)

    @property
    def file_sanitized_text(self):
        # a caption of nothing a file name can hold ("???") names nothing
        return self.file_cleanup(self.text or self.id) or str(self.id)

    @property
    def text(self):
        return self._data.text

    @property
    def db_text(self):
        return self.text if not data.get_sanitizeDB() else self.db_sanitized_text

    @property
    def title(self):
        return self._data.title

    @property
    def responsetype(self):
        # Prioritize the internal explicit type if set
        if self._responsetype:
            res_type = str(self._responsetype).capitalize()
            if res_type == "Message":
                return "Messages"
            return res_type

        # A message's own flags (such as isPinned in a chat) describe the chat
        # item, not a timeline/archived/pinned post; reading them as post areas
        # sends DRM license requests to /drm/post/ instead of /drm/message/.
        raw_type = self._data.response_type
        if raw_type == "message":
            return "Messages"

        # Check boolean flags; archived before pinned, as the folder
        # (modified_responsetype) does
        if self.archived:
            return "Archived"
        if self.pinned:
            return "Pinned"
        if self.stream:
            return "Streams"

        # Fallback to raw API response type
        if raw_type == "post":
            return "Timeline"

        # Capitalize the raw type
        return str(raw_type).capitalize() if raw_type else "Unknown"

    @property
    def purchase_type(self):
        """``post`` or ``message`` for an OnlyFans purchase, from its ``responseType``.

        None for anything not scraped as a purchase, and for Fansly purchases,
        which are bought media items rather than posts or messages. The check
        command builds purchases with their own type (Timeline, Messages) and
        ``purchased=True``.
        """
        if not self._purchased and str(self._responsetype or "").lower() != "paid":
            return None
        raw = str(self._data.response_type or "").lower()
        return raw if raw in {"post", "message"} else None

    @property
    def group_id(self):
        """The Fansly conversation id of a message (``groupId``), else None."""
        value = self._data.group_id
        return str(value) if value else None

    @property
    def highlight_id(self):
        """The id of the OnlyFans highlight the story was scraped from
        (``highlightId``, added by the highlights scrape), else None."""
        value = str(self._data.highlight_id or "")
        # isdigit() alone also takes superscript and non-ASCII digits, which int() reads differently or not at all
        return int(value) if value.isascii() and value.isdigit() else None

    @property
    def db_mentions(self):
        """The Fansly ``accountMentions`` list as JSON, as the API sent it.

        None when the item has no such list (OnlyFans, Fansly messages).
        """
        mentions = self._data.mentions
        if not isinstance(mentions, list):
            return None
        return json.dumps(mentions, separators=(",", ":"), ensure_ascii=False)

    @property
    def id(self):
        return self._post["id"]

    @property
    def date(self):
        return self._data.date

    @property
    def formatted_date(self):
        if not self.date:
            return None
        return arrow.get(self.date).format("YYYY-MM-DD HH:mm:ss")

    @property
    def value(self):
        return "free" if self.price == 0 else "paid"

    @property
    def price(self):
        return float(self._data.price or 0)

    @property
    def free(self):
        """Whether this has no price and isn't a purchase, which may come
        without its price."""
        return not self.price and not self._purchased and self.responsetype != "Paid"

    @property
    def paid(self):
        return bool(
            self._data.is_open
            or self._data.is_opened
            or len(self.media) > 0
            or self.price != 0
        )

    @property
    def fromuser(self):
        if self._data.from_user:
            return int(self._data.from_user["id"])
        else:
            return self._model_id

    @property
    def preview(self):
        return self._data.preview

    @property
    def media(self) -> list[Media.Media]:
        """Returns a list of all viewable media objects for this post."""
        if (
            int(self.fromuser) != int(self.model_id)
            and of_env.getattr("FILTER_SELF_MEDIA")
            and not settings.self_media_only()
        ):
            # a message the account sent: its media is kept only with the
            # FILTER_SELF_MEDIA setting off, or with --self-media-only
            return []
        return [x for x in self.all_media if x.canview is True]

    @property
    def all_media(self) -> list[Media.Media]:
        """Returns a list of all media objects for this post, regardless of view status."""
        raw_media = self.post_media
        if (
            self._all_media_cache is None
            or len(self._all_media_cache) != len(raw_media)
        ):
            self._all_media_cache = [
                Media.Media(item, idx, self) for idx, item in enumerate(raw_media)
            ]
        return list(self._all_media_cache)

    @property
    def expires(self):
        return self._data.expires is not None

    @property
    def gone_in_a_day(self):
        """Whether it was posted to disappear within a day."""
        if not self.expires or not self.date:
            return False
        try:
            return (arrow.get(self._data.expires) - arrow.get(self.date)).total_seconds() <= ads.AD_POST_SECONDS
        except ValueError:  # not a date
            return False

    @property
    def mass(self):
        return self._data.is_from_queue

    @property
    def advertised(self) -> set:
        """The other creators this names, when it's free and has only a few
        files, as advertising messages and posts are."""
        if self.price or len(self.post_media) > ads.AD_MESSAGE_FILES:
            return set()
        if self.responsetype not in (*POST_AREAS, "Messages"):
            return set()
        return ads.other_creators(self.text, self.username)

    @property
    def is_ad(self):
        """Whether block_ads leaves this out: a free post or message with only
        a few files that has promo wording such as "free vip", or a message
        that sends you to another creator, by name or by wording such as "her
        new page". From an account in an ad network, wording such as
        "when you sub" counts too. A post that does may be a collaboration, so
        it counts only when it disappears within a day or the creator is in an
        ad network. Stories and purchases never do."""
        if not self.free or len(self.post_media) > ads.AD_MESSAGE_FILES:
            return False
        if self.responsetype not in (*POST_AREAS, "Messages"):
            return False
        if ads.promo_wording(self.text):
            return True
        elsewhere = bool(self.advertised) or ads.advertises_unnamed(self.text)
        if not elsewhere and not ads.promoter_wording(self.text):
            return False
        if elsewhere and (self.responsetype == "Messages" or self.gone_in_a_day):
            return True
        return profile.in_ad_network(self.model_id)

    @property
    def modified_responsetype(self):
        if self.archived:
            return archived_folder()
        else:
            return responsetype_folder(self.responsetype)

    def _apply_media_filters(self, media: list) -> list:
        """
        Private helper to run a list of media through all configured filters.
        """
        media = helpers.sort_by_date(media)
        left_out = {}
        for setting, step in MEDIA_FILTERS:
            before = len(media)
            media = step(media)
            if len(media) < before:
                left_out[setting] = left_out.get(setting, 0) + before - len(media)
        if self.left_out is None:
            self.left_out = left_out
        return media
