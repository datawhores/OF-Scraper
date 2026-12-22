"""Why a file failed, in a few words, for the summary at the end of a run."""

import asyncio
import errno

import aiohttp
import httpx

import ofscraper.utils.of_env.of_env as of_env
from ofscraper.utils.checkers import http_status

OTHER = "another reason: see the log"
MISSING_KEYS = "CDM keys not found"


def failure_group(error):
    """A short description shared by files that failed the same way. It never
    holds the error's own text, which can carry a signed link or a name."""
    status = getattr(error, "reply_status", None) or http_status(error)
    if getattr(error, "drm_key_request", False) and status:
        if status in (429,) or status >= 500:
            return f"OnlyFans couldn't answer the request for the DRM key ({status}). Try again later"
        return (
            f"OnlyFans refused the request for the DRM key ({status}). If other files "
            "download, try without a VPN, then with new DRM key files"
        )
    if status == 403:
        return (
            "the server refused the download (403). Try again, without a VPN if you use one"
        )
    if status in (404, 410):
        return f"the file is no longer there ({status})"
    if status == 429:
        return "too many requests (429). Try again later"
    if status and status >= 500:
        return f"the server had an error ({status}). Try again later"
    if status and status >= 400:
        return f"the server refused the download ({status})"
    if (
        getattr(error, "errno", None) == errno.ENOSPC
        or str(error) == of_env.getattr("SPACE_DOWNLOAD_MESSAGE")
    ):
        return "the disk is full, or below the free-space limit"
    if isinstance(error, PermissionError):
        return "the file couldn't be written: no permission, or another program has it open"
    if isinstance(
        error,
        (asyncio.TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, httpx.TransportError),
    ):
        return "the connection was lost or timed out. Run it again to continue"
    return OTHER
