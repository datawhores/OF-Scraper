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


class WatchList:
    """``creators`` holds them as ``{account id: username}`` and is kept up to date by ``follow``."""

    def __init__(self, named, saved, not_found):
        self.creators = {}
        self.looked_up = asyncio.Event()  # the first time is done
        self.changed = asyncio.Event()
        self._named = list(named or ())
        self._read_saved = saved  # gives the names in a config
        self._not_found = not_found
        self._saved = []
        self._stamp = None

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
        while True:
            names = self.names()
            known &= set(names)
            removed = [uid for uid, name in self.creators.items() if name not in names]
            for uid in removed:
                del self.creators[uid]
            # one that's taken out and put back is looked up at once
            failed = [name for name in failed if name in names]
            now = asyncio.get_running_loop().time()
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
            if found or removed:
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
