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
        before = []
        while True:
            names = self.names()
            if names != before:
                for uid in [uid for uid, name in self.creators.items() if name not in names]:
                    del self.creators[uid]
                added = [name for name in names if name not in before]
                self.creators.update(await mark_read.find_ids(c, added, self._not_found))
                before = names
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
