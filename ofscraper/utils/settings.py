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
import re
import threading
from copy import deepcopy

import arrow

import ofscraper.utils.args.accessors.read as read_args
import ofscraper.utils.args.mutators.write as write_args
import ofscraper.utils.config.data as config_data
import ofscraper.utils.config.naming_check as naming_check
import ofscraper.utils.const as const
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.utils.args.mutators.user import (
    resetUserFilters as resetUserFiltersArgs,
)
from ofscraper.utils.args.mutators.user import (
    resetUserSelect as resetUserSelectArg,
)
from ofscraper.utils.config.utils.wrapper import config_snapshot
from ofscraper.utils.of_env.load import load_env_files

# Global lock and settings cache
_init_lock = threading.Lock()
settings = {}

# =========================================================================
# SETTINGS MANAGEMENT & HELPERS
# =========================================================================


def get_args(copy=False):
    args = read_args.retriveArgs()
    return deepcopy(args) if copy else args


def update_args(args):
    global settings
    write_args.setArgs(args)
    with _init_lock:
        settings = setup_settings()


def update_settings():
    global settings
    with _init_lock:
        settings = setup_settings()


def chosen_env_files(args):
    """--env-files if given, else config.json's env_files, as a list of paths."""
    value = getattr(args, "env_files", None) or config_data.get_env_files()
    if isinstance(value, str):
        return [x for x in re.split(r",| ", value) if x.strip()]
    return [str(x).strip() for x in value] if value else []


def get_settings():
    global settings
    if not settings:
        with _init_lock:
            if not settings:
                settings = setup_settings()
    return settings


def setup_settings():
    global settings
    # Command-line files replace the configured list. Load them before the merge.
    load_env_files(chosen_env_files(get_args()))
    of_env.get_all_configs(forced=True)
    settings = merged_settings()
    return settings


def allow_dupes():
    """True when media in several posts is downloaded once per post
    (`allow_dupe_downloads`, merged in merged_settings)."""
    return bool(getattr(get_settings(), "allow_dupe_downloads", False))


def self_media_only():
    """True when only the media the account itself sent is downloaded (--self-media-only)."""
    return bool(getattr(get_settings(), "self_media_only", False))


def skip_purchased_dupes():
    """True when, with allow-dupes on, a Purchased copy of media that's in
    another post isn't downloaded (--skip-purchased-dupes)."""
    return allow_dupes() and bool(
        getattr(get_settings(), "skip_purchased_dupes", False)
    )


def resetUserFilters():
    global settings
    write_args.setArgs(resetUserFiltersArgs())
    settings = setup_settings()


def resetUserSelect():
    global settings
    write_args.setArgs(resetUserSelectArg())
    settings = setup_settings()


_warned_dynamic_rule = None


def _warn_rejected_dynamic_rule(args, used):
    # get_dynamic() runs often and settings are merged several times a run,
    # so the fallback is reported here, once for each rejected value
    global _warned_dynamic_rule
    if args.dynamic_rules:
        return
    configured = config_data.get_dynamic_configured()
    if (
        configured
        and str(configured).lower() != used
        and _warned_dynamic_rule != (configured, used)
    ):
        _warned_dynamic_rule = (configured, used)
        removed = const.REMOVED_DYNAMIC_RULES.get(str(configured).lower())
        logging.getLogger("shared").warning(
            f"dynamic-mode-default '{configured}' is not accepted"
            + (f" (removed: {removed})" if removed else "")
            + f"; using '{used}'"
        )


@config_snapshot()
def merged_settings():
    args = read_args.retriveArgs()
    merged = deepcopy(args)
    # --- FFMPEG---
    merged.ffmpeg=config_data.get_ffmpeg() or of_env.getattr("FFMPEG_DEFAULT")

    # --- Cache Logic ---
    # the mode name; get_cache_mode() returns the diskcache storage class
    cache_mode = config_data.cache_mode_helper()
    merged.cached_disabled = args.no_cache or cache_mode == "disabled"
    merged.api_cached_disabled = (
        args.no_cache
        or args.no_api_cache
        or cache_mode == "api_disabled"
        or cache_mode == "disabled"
    )

    # --- Site: --site for this run, else the profile's site.json, else OnlyFans ---
    import ofscraper.sites as sites

    merged.site = sites.resolve_site(args)

    # --- Basic Config Overrides ---
    merged.key_mode = args.key_mode or config_data.get_key_mode()
    merged.dynamic_rules = args.dynamic_rules or config_data.get_dynamic()
    _warn_rejected_dynamic_rule(args, merged.dynamic_rules)
    # each flag given decides for the run (--download-bars or --no-download-bars);
    # left out (None), config.json decides
    merged.download_bars = (
        args.downloadbars if args.downloadbars is not None else config_data.get_show_downloadprogress()
    )
    merged.discord_level = args.discord_level or config_data.get_discord()
    merged.log_level = args.log_level or of_env.getattr("DEFAULT_LOG_LEVEL")
    merged.trunicate = not args.original if args.original is not None else config_data.get_truncation()

    # --- Ad Blocking & Filters ---
    merged.block_ads = bool(args.block_ads if args.block_ads is not None else config_data.get_block_ads())
    merged.block_sticker_ads = bool(config_data.get_block_sticker_ads())
    merged.block_blurred_previews = bool(config_data.get_block_blurred_previews())
    merged.neg_filter = list(args.neg_filter or [])

    # --- Lists ---
    def _listhelper(out):
        if not out:
            return []
        if isinstance(out, str):
            out = out.split(",")
        if isinstance(out, list):
            # list names are matched lowercased, as the command line does
            return [str(x).strip().lower() for x in out if str(x).strip()]
        return []

    merged.userlist = _listhelper(args.userlist or config_data.get_default_userlist())
    merged.blacklist = _listhelper(
        args.blacklist or config_data.get_default_blacklist()
    )

    # --- File & Download Settings ---
    merged.text_type = args.text_type or config_data.get_textType()
    merged.forbidden_characters = config_data.get_forbidden_characters()
    merged.space_replacer = args.space_replacer or config_data.get_spacereplacer()
    if not naming_check.space_replacer_ok(merged.space_replacer):
        # "/" would make folders, and a backslash or ":" can't be in a name
        merged.space_replacer = " "
    merged.text_length = (
        args.textlength
        if args.textlength is not None
        else config_data.get_textlength()
    )
    # 0 from the cart sidebar means "no limit" and must override the config
    merged.size_max = (
        args.size_max if args.size_max is not None else config_data.get_filesize_max()
    )
    merged.size_min = (
        args.size_min if args.size_min is not None else config_data.get_filesize_min()
    )
    merged.download_sems = args.download_sem or config_data.get_download_semaphores()
    merged.system_free_min = args.system_free_min or config_data.get_system_freesize()
    merged.max_post_count = (
        args.max_count if args.max_count is not None else config_data.get_max_post_count()
    )
    merged.mediatypes = args.mediatypes or config_data.get_filter()
    merged.verify_all_integrity = config_data.get_verify_all_integrity()
    merged.photo_preview_fallback = str(
        config_data.get_photo_preview_fallback()
    ).strip().lower() in ("true", "1")

    dl_limit = (
        args.download_limit
        if args.download_limit is not None
        else config_data.get_download_limit()
    )
    merged.download_limit = max(dl_limit, 1024) if dl_limit else dl_limit

    merged.length_max = (
        args.length_max if args.length_max is not None else config_data.get_max_length()
    )
    merged.length_min = (
        args.length_min if args.length_min is not None else config_data.get_min_length()
    )

    # --- Credentials & Scripts ---
    merged.private_key = args.private_key or config_data.get_private_key()
    merged.client_id = args.client_id or config_data.get_client_id()
    hash_mode = config_data.get_hash()
    if hash_mode is None:
        hash_mode = of_env.getattr("HASHED_DEFAULT")
    merged.hash = None if config_data.hash_is_off(hash_mode) else hash_mode
    merged.post_script = args.post_script or config_data.get_post_script()
    merged.alert_script = getattr(args, "alert_script", None) or config_data.get_alert_script()
    merged.after_action_script = (
        args.after_action_script or config_data.get_after_action_script()
    )
    merged.naming_script = args.naming_script or config_data.get_naming_script()
    merged.skip_download_script = (
        args.skip_download_script or config_data.get_skip_download_script()
    )
    merged.after_download_script = (
        args.after_download_script or config_data.get_after_download_script()
    )

    # --- System Flags ---
    merged.rotate_logs = config_data.get_rotate_logs()
    merged.auto_resume = (
        False if args.no_auto_resume else config_data.get_part_file_clean()
    )
    merged.incremental_downloads = (
        False if merged.cached_disabled else config_data.get_incremental_downloads()
    )
    merged.logs_expire_time = config_data.get_logs_expire()
    merged.ssl_verify = config_data.get_ssl_verify()

    merged.skip_unavailable_content = (
        config_data.get_skip_unavailable_content()
        if hasattr(config_data, "get_skip_unavailable_content")
        else False
    )

    # --- Environment Files ---
    merged.env_files = chosen_env_files(args)

    # --- Duplicate media: --allow-dupes/--no-allow-dupes, else ALLOW_DUPE_MEDIA ---
    allow_dupe_downloads = getattr(args, "allow_dupe_downloads", None)
    merged.allow_dupe_downloads = (
        bool(of_env.getattr("ALLOW_DUPE_MEDIA"))
        if allow_dupe_downloads is None
        else allow_dupe_downloads
    )
    merged.skip_purchased_dupes = bool(getattr(args, "skip_purchased_dupes", False))

    # --- Restricted creators: --restricted, else RESTRICTED_USERS ---
    # as the other yes/no filters: True keeps only them, False leaves them out
    restricted = getattr(args, "restricted", None) or of_env.getattr("RESTRICTED_USERS")
    merged.restricted = {"only": True, "skip": False}.get(
        str(restricted).strip().lower()
    )

    # --- CLI Overrides ---
    merged.text = args.text or args.text_only
    merged.text_only = args.text_only
    # --nfo or --no-nfo decides for one run; left out, download_options.nfo
    nfo = getattr(args, "nfo", None)
    merged.nfo = (
        bool(nfo)
        if nfo is not None
        else str(config_data.get_nfo()).strip().lower() in ("true", "1")
    )

    if args.redownload:
        merged.force_all = True
        merged.after = arrow.get("2000")
        merged.before = arrow.now().shift(days=1)

    return merged
