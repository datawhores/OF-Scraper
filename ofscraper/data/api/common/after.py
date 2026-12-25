import logging

import ofscraper.utils.settings as settings
from ofscraper.data.api.common.cache.read import read_full_after_scan_check
from ofscraper.scripts.skip_download_script import retry_permanent_skips

log = logging.getLogger("shared")


def get_after_pre_checks(model_id, api):
    if settings.get_settings().after is not None:
        log.debug(f"{api}: using provided value for after")
        if settings.get_settings().after != 0:
            return settings.get_settings().after.float_timestamp
        else:
            return 0
    elif settings.self_media_only():
        # an older or imported database may not list the media the account
        # sent, so it can't say which older messages still have some
        log.debug(f"{api}: doing full scan for --self-media-only")
        return 0
    elif getattr(settings.get_settings(), "mark_stray", False):
        # Without an explicit lower bound the comparison covers the whole area.
        return 0
    elif not settings.get_settings().incremental_downloads:
        log.debug(f"{api}: incremental download is disabled using 0")
        return 0
    elif read_full_after_scan_check(model_id, api):
        log.debug(f"{api}: full scan has been triggered")
        return 0
    elif retry_permanent_skips():
        # the permanently skipped files can be in any post, older than the
        # last scan's (#354)
        log.debug(f"{api}: doing full scan for --retry-permanent-skips")
        return 0
    # scan action
    for setting in settings.get_settings().actions:
        if setting in {"like", "unlike"}:
            log.debug(f"{api}: doing full scan for action like/unlike")
            return 0
