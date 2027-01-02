"""Download chosen creators' new posts and messages as they arrive (``--download-new``).

OnlyFans' own socket says when a post appears or changes and when a message comes in (see ``site_socket``). A post is
given by its id only, so it's looked up once to see whose it is and whether it holds media this account can open.

Then the creator gets a short scan in a process of its own, as a daemon gives each profile. It's an ordinary scan with
the user's own options: it starts at the newest saved post, so it also finds what the socket didn't report. A scan of
just the new post (``--post-id``) would make that post the newest saved one, and later scans would leave out anything
missed before it. So ``--post-id`` is only used after that scan, for an older post that was opened up.

When an account that sold its posts one by one starts charging for the subscription, all of them can open at once, and
no event is known to say so. So at the start and every hour, each creator's newest posts are compared with what the
database has as locked. A few that opened are downloaded by id; more lead to a scan of all the creator's posts.

Watch (``--watch-areas``) is only for what's new: with ``since``, its start, every scan begins there, so a creator who
was never downloaded doesn't get everything they ever posted. Such a scan makes the creator's next ordinary run a full
one, so what was posted before Watch isn't left out then.
"""

import asyncio
import logging
import os
import subprocess
import sys

import arrow

import ofscraper.main.close.exit_status as exit_status
import ofscraper.utils.config.file as config_file
import ofscraper.utils.live.turns as turns
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths
from ofscraper.db.operations_ import wrapper
from ofscraper.db.operations_.media import get_model_media_status
from ofscraper.sites.onlyfans import mark_read

log = logging.getLogger("shared")

# tests replace this, not arrow
_now = arrow.utcnow

POST_EVENT = "post_updated"
MESSAGE_EVENT = mark_read.EVENT
TIMELINE, MESSAGES = "timeline", "messages"
DEFAULT_AREAS = frozenset({TIMELINE, MESSAGES})
_AREA_ALIASES = {
    "posts": TIMELINE,
    "post": TIMELINE,
    "timeline": TIMELINE,
    "messages": MESSAGES,
    "message": MESSAGES,
}


def normalize_areas(areas) -> frozenset[str]:
    """Normalize watch content areas into a subset of ``{TIMELINE, MESSAGES}``."""
    if areas is None:
        return DEFAULT_AREAS
    out = {_AREA_ALIASES[str(a).strip().lower()] for a in areas if str(a).strip().lower() in _AREA_ALIASES}
    return frozenset(out)


def _areas_label(areas: frozenset[str]) -> str:
    if TIMELINE in areas and MESSAGES in areas:
        return "new posts and messages"
    if TIMELINE in areas:
        return "new posts"
    if MESSAGES in areas:
        return "new messages"
    return "new content"

READY_WAITS = (15, 30, 60, 120, 300)  # until media that is still being prepared can be opened
LOOKUP_WAITS = (5, 30)  # after a lookup that failed
OLD_AFTER = 3600  # a post this old may be from before the last scan
SEEN_MAX = 5000
CHECK_EVERY = 3600
SCAN_ALL_FROM = 3  # this many newest posts opened: the older ones may have too
ALL_LOCKED_CHECK_LIMIT = 25  # skip bulk locked-post sweep when watching >N active creators via "all"
EVERY_AREA = ("archived", "pinned", "streams", TIMELINE)
STOP_WAIT = 10
CONFIG_WAIT = 5

# What the short scan decides itself, by the options' names. The user's other options are kept.
_OWN = {
    "daemon", "daemon_jitter", "profiles", "live", "live_watch", "live_interval", "live_jitter",
    "live_max", "live_chat", "live_view", "mark_read", "download_new", "watch_areas", "watch_interval", "refresh_users",
    "actions", "dry_run", "dry_run_json", "posts", "download_area", "like_area", "post_id", "media_id", "label",
    "scrape_paid", "list_paid_creators", "before", "after", "force_all", "redownload", "retry_permanent_skips",
    "migrate_sqlite_to_postgres",
}
# The creators are named by --download-new, so options that choose creators don't apply, unless it's all of them.
_CREATOR_GROUPS = {
    "User Selection Options", "User List Filter Options", "Advanced User List Filter Options",
    "Model Sort & Processing Order Options", "Advanced Search & Processing Options",
}


def _strip_subcommand_token(argv, known, subcommands=("live_tui",)):
    """Drop a leading or embedded Click subcommand token (e.g. ``live_tui``) before flag stripping."""
    items = list(argv)
    out = []
    i = 0
    while i < len(items):
        arg = items[i]
        if arg == "--":
            out.extend(items[i:])
            break
        if arg in subcommands:
            i += 1
            continue
        if not arg.startswith("-") or arg == "-":
            out.extend(items[i:])
            break
        name = arg.split("=", 1)[0] if "=" in arg else arg
        if name in known:
            width = 1 if name != arg else 1 + known[name]
        elif not arg.startswith("--") and arg[:2] in known:
            width = 1
        else:
            width = 1
        out.extend(items[i : i + width])
        i += width
    return out


_VALID_CLI_MEDIATYPES = {"images": "Images", "videos": "Videos", "audios": "Audios"}


def scan_command(
    name,
    areas,
    post_ids=(),
    everything=False,
    raw_argv=None,
    mediatypes=(),
    *,
    site=None,
    profile=None,
    after=None,
    keep_creator_filters=False,
):
    """The command line of one short scan, or with ``everything`` of one from the first post on."""
    import ofscraper.commands.scraper.multi_profile as multi_profile
    from ofscraper.utils.args.parse.commands.live_tui import live_tui
    from ofscraper.utils.args.parse.commands.main import program

    if raw_argv is None:
        import ofscraper.sites as sites_mod
        import ofscraper.utils.profiles.data as profile_data

        if site is None:
            site = sites_mod.current_site()
        if profile is None:
            profile = profile_data.get_active_profile()

    own_names = set(_OWN)
    mt_list = []
    for m in mediatypes or ():
        canonical = _VALID_CLI_MEDIATYPES.get(str(m).strip().lower())
        if canonical and canonical not in mt_list:
            mt_list.append(canonical)
    if mt_list:
        own_names.add("mediatypes")
    if site:
        own_names.add("site")
    if profile:
        own_names.add("profile")
    all_params = (*program.params, *live_tui.params)
    known = {}
    own = set()
    for option in all_params:
        nargs = 0 if (getattr(option, "is_flag", False) or getattr(option, "count", False)) else (getattr(option, "nargs", 1) or 1)
        in_creator_group = getattr(getattr(option, "group", None), "title", None) in _CREATOR_GROUPS
        is_own = (
            option.name in own_names
            or own_names.intersection(getattr(option, "fills", ()))
            or (in_creator_group and (option.name == "usernames" or not keep_creator_filters))
        )
        for flag in (*option.opts, *option.secondary_opts):
            known[flag] = nargs
            if is_own:
                own.add(flag)
    prefix = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "ofscraper"]
    user_arg = ",".join(name) if isinstance(name, (list, tuple, set)) else str(name)
    command = [*prefix]
    if site:
        command += ["--site", str(site)]
    if profile:
        command += ["--profile", str(profile)]
    command += ["--usernames", user_arg, "--action", "download", "--posts", ",".join(sorted(areas))]
    if mt_list:
        command += ["--mediatype", ",".join(mt_list)]
    if post_ids:
        command += ["--post-id", ",".join(sorted(post_ids))]
    if everything:
        command += ["--after", "2000"]
    elif after:
        command += ["--after", str(after)]
    parent_argv = _strip_subcommand_token(sys.argv[1:] if raw_argv is None else raw_argv, known)
    return command + multi_profile._strip_parent_flags(parent_argv, known=known, strip=own)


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

    def __init__(self, c, creators: dict, scan=_run, *, areas=None, mediatypes=(), since=None):
        self.c = c
        self.creators = creators
        self.scan = scan
        self.areas = normalize_areas(areas)
        self.mediatypes = tuple(mediatypes or ())
        self.since = since  # Watch: nothing posted before this date is scanned for
        self.jobs = {}  # name -> {area: ids of its older posts}
        self.opened = set()  # creators whose posts all have to be scanned
        self.work = asyncio.Event()
        self.seen = {}  # (area, id) -> its openable media at the last scan
        self.tasks = {}

    def on_post(self, value):
        """The socket's handler for a new or changed post."""
        if TIMELINE in self.areas and self.creators:
            self._follow(TIMELINE, str(value), self._post(str(value)))

    def on_message(self, message):
        """The socket's handler for a new message."""
        if MESSAGES not in self.areas:
            return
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
            if uid not in self.creators:
                return  # removed in the meantime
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

    async def _newly_open(self, uid, name) -> set:
        """The newest posts with media that can be opened now and was locked at the last scan."""
        page = await self._read(of_env.getattr("NEWEST_POSTS_URL").format(uid)) or {}
        posts = {str(p["id"]): _openable(p) for p in page.get("list") or [] if isinstance(p, dict) and p.get("id")}
        if not any(posts.values()):
            return set()
        rows = await get_model_media_status(model_id=int(uid), username=name, read_only=True) or []
        locked = {(str(row["post_id"]), str(row["media_id"])) for row in rows if not row["unlocked"]}
        opened = set()
        for ident, media in posts.items():
            if any((ident, m) in locked for m in media) and self.seen.get((TIMELINE, ident)) != media:
                self.seen[TIMELINE, ident] = media
                opened.add(ident)
        return opened

    async def check_locked(self):
        """See once whether locked posts of the creators opened."""
        if TIMELINE not in self.areas:
            return
        for uid, name in list(self.creators.items()):
            try:
                opened = await self._newly_open(uid, name)
            except (OSError, *wrapper.DB_ERRORS) as e:
                log.debug(f"{name}: couldn't compare the newest posts with the database: {type(e).__name__}")
                continue
            if opened:
                log.info(f"{name}: {len(opened)} of the newest posts opened up")
                if len(opened) >= SCAN_ALL_FROM:
                    self.opened.add(name)
                self.add(name, TIMELINE, opened)

    async def checks(self, wanted):
        """Compare the newest posts at the start, when the creators change and every hour, until cancelled."""
        before = []
        label = _areas_label(self.areas)
        while True:
            now = list(self.creators.values())
            is_all = bool(getattr(wanted, "is_all", False))
            if now != before:
                if is_all and now:
                    log.info(f"Downloading {label} from all active creators ({len(now)}) as they arrive")
                elif now:
                    log.info(f"Downloading {label} from {', '.join(now)} as they arrive")
                else:
                    log.info(f"No longer downloading {label} as they arrive")
                before = now
            if is_all and len(now) > ALL_LOCKED_CHECK_LIMIT:
                log.debug(
                    f"Skipping bulk locked-post sweep for {len(now)} active creators; "
                    "relying on real-time socket events"
                )
            else:
                await self.check_locked()
            await wanted.wait_for_change(CHECK_EVERY)

    async def _scan_creator(self, name, areas: dict):
        # without the file, a scan would make one with the default settings and download with those
        while not config_file.keep_file():
            await asyncio.sleep(CONFIG_WAIT)
        log.info(f"{name}: something new, downloading it")
        older = set().union(*areas.values())
        mt_kw = {"mediatypes": self.mediatypes} if self.mediatypes else {}
        commands = [scan_command(name, areas, **mt_kw)]
        if self.since is not None:
            self.opened.discard(name)
            # the dated scan goes last: it's what makes the next ordinary run a full one, a scan by id undoes that
            commands = [scan_command(name, [TIMELINE], older, **mt_kw)] if older else []
            commands.append(scan_command(name, areas, after=self.since, **mt_kw))
        elif name in self.opened:
            self.opened.discard(name)
            commands = [scan_command(name, {*areas, *EVERY_AREA}, everything=True, **mt_kw)]
        elif older:
            commands.append(scan_command(name, [TIMELINE], older, **mt_kw))
        for command in commands:
            async with turns.scanning_async():
                code = await self.scan(command)
            if code != exit_status.OK:
                try:
                    why = exit_status.label(code)
                except ValueError:
                    why = f"exit {code}"
                log.warning(f"{name}: downloading what's new finished with status {code} ({why})")
                if self.since is None:
                    return

    async def scans(self):
        """Scan the creators that were added, one at a time, until cancelled."""
        while True:
            await self.work.wait()
            self.work.clear()
            while self.jobs:
                name = next(iter(self.jobs))
                areas = self.jobs.pop(name)
                if name not in self.creators.values():
                    self.opened.discard(name)
                    continue  # removed in the meantime
                try:
                    await self._scan_creator(name, areas)
                except OSError as e:
                    log.warning(f"{name}: couldn't start a scan for what's new: {e}")

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


NOT_FOUND = "{} wasn't found on OnlyFans, so nothing of theirs is downloaded as it arrives"


# minutes before Watch starts to use for initial ``--after``, absorbing small local/server clock skew
START_CLOCK_SKEW = 5


def start_time(minutes_ago: int = 0) -> str:
    """Now, or a little earlier, as ``--after`` takes it (UTC)."""
    return _now().shift(minutes=-minutes_ago).format("YYYY-MM-DD HH:mm:ss")


async def run(c, wanted, handlers: dict, *, areas=None, mediatypes=(), since=None):
    """Download what a ``WatchList``'s creators post and send until cancelled. Adds its handlers to the socket's."""
    arrivals = Arrivals(c, wanted.creators, areas=areas, mediatypes=mediatypes, since=since)
    if TIMELINE in arrivals.areas:
        handlers.setdefault(POST_EVENT, []).append(arrivals.on_post)
    if MESSAGES in arrivals.areas:
        handlers.setdefault(MESSAGE_EVENT, []).append(arrivals.on_message)
    try:
        await asyncio.gather(wanted.follow(c), arrivals.scans(), arrivals.checks(wanted))
    finally:
        await arrivals.close()
