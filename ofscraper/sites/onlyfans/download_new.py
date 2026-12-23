"""Download chosen creators' new posts and messages as they arrive (``--download-new``).

OnlyFans' own socket says when a post appears or changes and when a message comes in (see ``site_socket``). A post is
given by its id only, so it's looked up once to see whose it is and whether it holds media this account can open.

Then the creator gets a short scan in a process of its own, as a daemon gives each profile. It's an ordinary scan with
the user's own options: it starts at the newest saved post, so it also finds what the socket didn't report. A scan of
just the new post (``--post-id``) would make that post the newest saved one, and later scans would leave out anything
missed before it. So ``--post-id`` is only used after that scan, for an older post that was opened up.
"""

import asyncio
import logging
import os
import subprocess
import sys

import arrow

import ofscraper.main.close.exit_status as exit_status
import ofscraper.utils.live.turns as turns
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths
from ofscraper.sites.onlyfans import mark_read

log = logging.getLogger("shared")

POST_EVENT = "post_updated"
MESSAGE_EVENT = mark_read.EVENT
TIMELINE, MESSAGES = "timeline", "messages"

READY_WAITS = (15, 30, 60, 120, 300)  # until media that is still being prepared can be opened
LOOKUP_WAITS = (5, 30)  # after a lookup that failed
OLD_AFTER = 3600  # a post this old may be from before the last scan
SEEN_MAX = 5000
STOP_WAIT = 10

# What the short scan decides itself, by the options' names. The user's other options are kept.
_OWN = {
    "daemon", "daemon_jitter", "profiles", "live", "live_watch", "live_interval", "live_jitter", "live_max",
    "live_chat", "mark_read", "download_new", "refresh_users", "actions", "dry_run", "dry_run_json", "posts",
    "download_area", "like_area", "post_id", "media_id", "label", "scrape_paid", "list_paid_creators", "before",
    "after", "force_all", "redownload", "retry_permanent_skips", "migrate_sqlite_to_postgres",
}
# The creators are named by --download-new, so options that choose creators don't apply.
_CREATOR_GROUPS = {
    "User Selection Options", "User List Filter Options", "Advanced User List Filter Options",
    "Model Sort & Processing Order Options", "Advanced Search & Processing Options",
}


def scan_command(name, areas, post_ids=(), raw_argv=None):
    """The command line of one short scan."""
    import ofscraper.commands.scraper.multi_profile as multi_profile
    from ofscraper.utils.args.parse.commands.main import program

    own = {
        flag
        for option in program.params
        if option.name in _OWN or getattr(getattr(option, "group", None), "title", None) in _CREATOR_GROUPS
        for flag in (*option.opts, *option.secondary_opts)
    }
    prefix = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "ofscraper"]
    command = [*prefix, "--usernames", name, "--action", "download", "--posts", ",".join(sorted(areas))]
    if post_ids:
        command += ["--post-id", ",".join(sorted(post_ids))]
    return command + multi_profile._strip_parent_flags(sys.argv[1:] if raw_argv is None else raw_argv, strip=own)


def _scan_env():
    """The scan keeps its own status file, and leaves the temp files of a recording alone."""
    return {
        **os.environ,
        "OFSC_STATUS_FILE": str(common_paths.get_profile_path() / "download_new_status.json"),
        "OFSC_BATCH_TEMPFILE_CLEANUP": "False",
    }


async def _run(command) -> int:
    """Run one scan and give its exit code. It's stopped when this is cancelled."""
    import ofscraper.commands.scraper.multi_profile as multi_profile

    # its own group, so a Ctrl+C in the terminal reaches it once, from here
    group = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    proc = subprocess.Popen(command, env=_scan_env(), **quiet, **group)
    try:
        while proc.poll() is None:
            await asyncio.sleep(0.2)
        return proc.returncode
    finally:
        if proc.poll() is None:
            await asyncio.to_thread(multi_profile._stop_child, proc, STOP_WAIT)


def _openable(item) -> frozenset:
    """The ids of the media this account can open now."""
    return frozenset(
        str(m.get("id")) for m in item.get("media") or [] if isinstance(m, dict) and m.get("canView") is True
    )


def _is_old(item) -> bool:
    try:
        return arrow.utcnow().float_timestamp - arrow.get(item["postedAt"]).float_timestamp > OLD_AFTER
    except (KeyError, TypeError, ValueError):
        return False


class Arrivals:
    """Looks into each event, and scans the creators that have something new."""

    def __init__(self, c, creators: dict, scan=_run):
        self.c = c
        self.creators = creators
        self.scan = scan
        self.jobs = {}  # name -> {area: ids of its older posts}
        self.work = asyncio.Event()
        self.seen = {}  # (area, id) -> its openable media at the last scan
        self.tasks = {}

    def on_post(self, value):
        """The socket's handler for a new or changed post."""
        self._follow(TIMELINE, str(value), self._post(str(value)))

    def on_message(self, message):
        """The socket's handler for a new message."""
        uid = mark_read.sender(message)
        if uid in self.creators and message.get("media"):
            self._follow(MESSAGES, str(message["id"]), self._message(uid, message))

    def _follow(self, area, ident, look):
        key = (area, ident)
        if key in self.tasks:
            # looked into already: that sees the change as well
            look.close()
            return
        task = self.tasks[key] = asyncio.create_task(look)
        task.add_done_callback(lambda _: self.tasks.pop(key, None))

    async def _read(self, url):
        """The reply, ``{}`` when it isn't there, or None when asking failed."""
        try:
            async with self.c.requests_async(url=url) as r:
                if r.status == 404:
                    return {}
                data = await r.json_() if 200 <= r.status < 300 else None
        except Exception as e:
            log.debug(f"--download-new: a lookup failed: {type(e).__name__}")
            return None
        return data if isinstance(data, dict) else None

    async def _lookup(self, url, pick=lambda data: data):
        for wait in (*LOOKUP_WAITS, None):
            data = await self._read(url)
            if data is not None or wait is None:
                return pick(data or {})
            await asyncio.sleep(wait)

    async def _post(self, ident):
        async def read():
            return await self._lookup(of_env.getattr("INDIVIDUAL_TIMELINE").format(ident))

        post = await read()
        await self._wait_until_ready(TIMELINE, ident, str((post.get("author") or {}).get("id")), post, read)

    async def _message(self, uid, message):
        ident = str(message["id"])

        def pick(data):
            return next((m for m in data.get("list") or [] if str(m.get("id")) == ident), {})

        async def read():
            return await self._lookup(of_env.getattr("messageSPECIFIC").format(uid, ident), pick)

        await self._wait_until_ready(MESSAGES, ident, uid, message, read)

    async def _wait_until_ready(self, area, ident, uid, item, read):
        name = self.creators.get(uid)
        if name is None:
            return
        for wait in READY_WAITS:
            if item.get("isMediaReady") is not False:
                break
            await asyncio.sleep(wait)
            item = await read() or item
        media = _openable(item)
        if not media or self.seen.get((area, ident)) == media:
            return
        if len(self.seen) >= SEEN_MAX:
            self.seen.clear()
        self.seen[area, ident] = media
        self.add(name, area, {ident} if area == TIMELINE and _is_old(item) else ())

    def add(self, name, area, older=()):
        """Have one area of a creator scanned, then its older posts by id."""
        self.jobs.setdefault(name, {}).setdefault(area, set()).update(older)
        self.work.set()

    async def _scan_creator(self, name, areas: dict):
        log.info(f"{name}: something new, downloading it")
        older = set().union(*areas.values())
        commands = [scan_command(name, areas)]
        if older:
            commands.append(scan_command(name, [TIMELINE], older))
        for command in commands:
            async with turns.scanning_async():
                code = await self.scan(command)
            if code != exit_status.OK:
                try:
                    why = exit_status.label(code)
                except ValueError:
                    why = f"exit {code}"
                log.warning(f"{name}: downloading what's new finished with status {code} ({why})")
                return

    async def scans(self):
        """Scan the creators that were added, one at a time, until cancelled."""
        while True:
            await self.work.wait()
            self.work.clear()
            while self.jobs:
                name = next(iter(self.jobs))
                areas = self.jobs.pop(name)
                try:
                    await self._scan_creator(name, areas)
                except OSError as e:
                    log.warning(f"{name}: couldn't start a scan for what's new: {e}")

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(c, names, handlers: dict):
    """Download what the named creators post and send until cancelled. Adds its handlers to the socket's."""
    creators = await mark_read.find_ids(
        c, mark_read.clean_names(names), "--download-new: {} wasn't found on OnlyFans, so nothing of theirs is downloaded"
    )
    if not creators:
        return
    arrivals = Arrivals(c, creators)
    handlers.setdefault(POST_EVENT, []).append(arrivals.on_post)
    handlers.setdefault(MESSAGE_EVENT, []).append(arrivals.on_message)
    log.info(f"Downloading new posts and messages from {', '.join(creators.values())} as they arrive")
    try:
        await arrivals.scans()
    finally:
        await arrivals.close()
