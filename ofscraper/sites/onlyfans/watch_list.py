"""The creators ``--mark-read`` and ``--download-new`` are for, which can change while the watcher runs.

They are the ones named with the option plus the ones listed in ``config.json``. The file is looked at every few
seconds and read again when it changed, so adding a creator needs no restart, which would cut off a recording.
"""

import asyncio
import logging

import ofscraper.utils.config.file as config_file
import ofscraper.utils.paths.common as common_paths
from ofscraper.sites.onlyfans import mark_read

log = logging.getLogger("shared")

LOOK_EVERY = 5
RETRY_EVERY = 60
ALL_REFRESH_EVERY = 300
ALL_TOKENS = frozenset({"all", "*"})


def is_all_token(name: str) -> bool:
    return isinstance(name, str) and name.strip().lower() in ALL_TOKENS


class WatchList:
    """``creators`` holds them as ``{account id: username}`` and is kept up to date by ``follow``."""

    def __init__(self, named, saved, not_found, *, all_creators=None):
        self.creators = {}
        self.looked_up = asyncio.Event()  # the first time is done
        self.changed = asyncio.Event()
        self._named = list(named or ())
        self._read_saved = saved  # gives the names in a config
        self._not_found = not_found
        self._all_creators = all_creators  # async (c) -> {uid: username} for "all"
        self._saved = []
        self._stamp = None
        self.is_all = any(is_all_token(n) for n in self._named)

    def names(self) -> list:
        """Who's wanted now. While the file can't be read, as halfway through an edit, its last list stays."""
        try:
            found = common_paths.get_config_path().stat()
            stamp = (found.st_mtime_ns, found.st_size)
            if stamp != self._stamp:
                self._saved = self._read_saved(config=config_file.read_file())
                self._stamp = stamp
        except FileNotFoundError:
            config_file.keep_file()
        except (OSError, ValueError) as e:
            log.debug(f"config.json couldn't be read, so the creators stay as they are: {type(e).__name__}")
        return mark_read.clean_names([*self._named, *self._saved])

    async def follow(self, c):
        """Keep ``creators`` up to date until cancelled."""
        known = set()  # the names that don't have to be looked up
        failed, retry_at = [], 0
        all_map: dict[str, str] = {}
        all_refresh_at = 0.0
        was_all = False
        while True:
            raw_names = self.names()
            want_all = any(is_all_token(n) for n in raw_names)
            self.is_all = want_all
            names = [n for n in raw_names if not is_all_token(n)]
            now = asyncio.get_running_loop().time()
            changed = False

            if want_all and self._all_creators is not None:
                if not was_all or now >= all_refresh_at:
                    import aiohttp
                    import httpx

                    from ofscraper.managers.sessionmanager.curl_transport import (
                        CurlError,
                    )

                    try:
                        fetched = await self._all_creators(c)
                        if isinstance(fetched, dict):
                            new_all = {str(uid): str(uname) for uid, uname in fetched.items() if uname}
                            if new_all != all_map:
                                changed = True
                            all_map = new_all
                            all_refresh_at = now + ALL_REFRESH_EVERY
                    except (
                        aiohttp.ClientError,
                        httpx.HTTPError,
                        CurlError,
                        TimeoutError,
                        OSError,
                        RuntimeError,
                        ValueError,
                        KeyError,
                        TypeError,
                    ) as e:
                        log.warning(f"Couldn't refresh active creators for watch list: {e}")
                        all_refresh_at = now + RETRY_EVERY
            elif was_all:
                if all_map:
                    all_map = {}
                    changed = True
            was_all = want_all

            known &= set(names)
            keep_ids = set(all_map)
            removed = [
                uid for uid, name in self.creators.items()
                if uid not in keep_ids and name not in names
            ]
            for uid in removed:
                del self.creators[uid]
            if all_map:
                for uid, uname in all_map.items():
                    if self.creators.get(uid) != uname:
                        self.creators[uid] = uname
                        changed = True
            # one that's taken out and put back is looked up at once
            failed = [name for name in failed if name in names]
            wanted = [name for name in names if name not in known and (name not in failed or now >= retry_at)]
            found = {}
            if wanted:
                found, again = await mark_read.find_ids(c, wanted, self._not_found)
                self.creators.update(found)
                known.update(name for name in wanted if name not in again)
                for name in again:
                    if name not in failed:
                        log.warning(f"{name} couldn't be looked up on OnlyFans; trying again every minute")
                if again:
                    retry_at = asyncio.get_running_loop().time() + RETRY_EVERY
                failed = [name for name in names if name in again or (name in failed and name not in known)]
            if found or removed or changed:
                self.changed.set()
            self.looked_up.set()
            await asyncio.sleep(LOOK_EVERY)

    async def wait_for_change(self, longest):
        """Until the creators change, or ``longest`` seconds."""
        try:
            await asyncio.wait_for(self.changed.wait(), longest)
        except TimeoutError:
            pass
        self.changed.clear()
