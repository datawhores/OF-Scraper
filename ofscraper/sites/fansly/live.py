"""Record Fansly livestreams to MP4 with ffmpeg.

One recording follows one creator's stream until it ends:

1. Fetch the creator's channel right before starting, for a fresh
   ``stream.playbackUrl`` (its ``?token=`` lasts only seconds).
2. Read the master playlist and pick the highest-bandwidth variant.
3. Run ffmpeg as a stream copy into fragmented MP4 (stays playable even if
   the process is stopped) until it exits.
4. If the variant playlist now ends with ``#EXT-X-ENDLIST`` or the channel is
   no longer live, stop. Otherwise the recording dropped: wait (bounded
   backoff), fetch a fresh playback URL and continue into the next part
   (``..._live_part2.mp4``). After ``max_failures`` drops in a row without
   new data, stop.

A ``.json`` sidecar next to the video lists the stream id, title, start time,
channel id and the parts. Optional chat (off by default) is written to
``..._chat.jsonl`` by ``live_chat``. Nothing here posts to Fansly.
"""

import asyncio
import json
import logging
import os
import pathlib
import re
import threading  # noqa: F401  (accessed by tests as live.threading)
from urllib.parse import urljoin, urlparse

import ofscraper.utils.events as events
import ofscraper.utils.live.runtime as runtime
from ofscraper.sites.fansly import constants
from ofscraper.utils.live.runtime import (
    _RECORDING as _RECORDING,
)
from ofscraper.utils.live.runtime import (
    _RECORDING_LOCK as _RECORDING_LOCK,
)
from ofscraper.utils.live.runtime import (
    DEFAULT_INTERVAL as DEFAULT_INTERVAL,
)
from ofscraper.utils.live.runtime import (
    DEFAULT_JITTER as DEFAULT_JITTER,
)
from ofscraper.utils.live.runtime import (
    DEFAULT_MAX_CONCURRENT as DEFAULT_MAX_CONCURRENT,
)
from ofscraper.utils.live.runtime import (
    DEFAULT_MAX_FAILURES as DEFAULT_MAX_FAILURES,
)
from ofscraper.utils.live.runtime import (
    REFRESH_USERS_SECONDS as REFRESH_USERS_SECONDS,
)
from ofscraper.utils.live.runtime import (
    LiveThread as LiveThread,
)
from ofscraper.utils.live.runtime import (
    LiveWatcher as LiveWatcher,
)
from ofscraper.utils.live.runtime import (
    PollStateLogger as PollStateLogger,
)
from ofscraper.utils.live.runtime import (
    _either as _either,
)
from ofscraper.utils.live.runtime import (
    _float_env as _float_env,
)
from ofscraper.utils.live.runtime import (
    _int_env as _int_env,
)
from ofscraper.utils.live.runtime import (
    _resolve_live_jitter as _resolve_live_jitter,
)
from ofscraper.utils.live.runtime import (
    claim as claim,
)
from ofscraper.utils.live.runtime import (
    count_misses as count_misses,
)
from ofscraper.utils.live.runtime import (
    enabled as enabled,
)
from ofscraper.utils.live.runtime import (
    folder_name as folder_name,
)
from ofscraper.utils.live.runtime import (
    has_custom_user_filters as has_custom_user_filters,
)
from ofscraper.utils.live.runtime import (
    lookup_due as lookup_due,
)
from ofscraper.utils.live.runtime import (
    once_enabled as once_enabled,
)
from ofscraper.utils.live.runtime import (
    options as options,
)
from ofscraper.utils.live.runtime import (
    prune_misses as prune_misses,
)
from ofscraper.utils.live.runtime import (
    refresh_due as refresh_due,
)
from ofscraper.utils.live.runtime import (
    release as release,
)
from ofscraper.utils.live.runtime import (
    requested as requested,
)
from ofscraper.utils.live.runtime import (
    select_streams as select_streams,
)
from ofscraper.utils.live.runtime import (
    tui_enabled as tui_enabled,
)
from ofscraper.utils.live.runtime import (
    utc_start as utc_start,
)
from ofscraper.utils.live.runtime import (
    wants_all_usernames as wants_all_usernames,
)
from ofscraper.utils.live.runtime import (
    warn_streak as warn_streak,
)
from ofscraper.utils.live.runtime import (
    watch_enabled as watch_enabled,
)
from ofscraper.utils.username_match import matches_account, model_keys, username_keys

log = logging.getLogger("shared")

# the wait between Watch's scans: tests replace this, not asyncio
_sleep = asyncio.sleep
# minutes a scan goes back over the last one, for clocks that differ and posts that show up late
SCAN_OVERLAP = 10

# only these URL schemes are handed to ffmpeg (a playlist entry such as
# ``file:`` would otherwise make it read a local file)
FFMPEG_SCHEMES = ("https",)

_recording_lock = _RECORDING_LOCK
_recording = _RECORDING


class PlaylistError(Exception):
    pass


# ------------------------------------------------------------------ log masking

_STATIC_SECRET_QUERY_PARAMS = frozenset(
    {"Policy", "Signature", "Key-Pair-Id", "token", "vt"}
)


def mask_url_secrets(url):
    """Hide a playback or variant URL's query values (tokens) in the logs.

    Failed requests log their URL, and the tokens in these query strings
    grant access to the stream for a short while. Masks by query parameter
    name rather than rotating value so _USER_ADDED_PATTERNS stays bounded
    across long --live-watch / --daemon sessions.
    """
    if not url:
        return
    import ofscraper.utils.logs.utils.sensitive as sensitive

    query = urlparse(url).query
    if not query:
        return
    for piece in query.split("&"):
        name, sep, value = piece.partition("=")
        if not sep or not name or len(value) < 8:
            continue
        if name in _STATIC_SECRET_QUERY_PARAMS:
            continue
        sensitive.add_sensitive_pattern(
            rf"([?&])({re.escape(name)})=[^&\"'\s]+", r"\g<1>\g<2>={hidden}"
        )


_QUERY_IN_TEXT = re.compile(r"(\w+://[^\s?'\"]+)\?[^\s'\"]*")
# the login in a link (http://user:password@host), as an OFSC_PROXY has it;
# it ends at the last "@" before the host, so a raw "@" in the password is kept in
_LOGIN_IN_TEXT = re.compile(r"([a-zA-Z][\w+.-]*://)[^\s/'\"]+@")


def strip_queries(text: str) -> str:
    """Drop query strings, and logins such as a proxy's, from URLs in free
    text such as ffmpeg's errors."""
    text = _LOGIN_IN_TEXT.sub(r"\1{hidden}@", text or "")
    return _QUERY_IN_TEXT.sub(r"\1?{hidden}", text)


# ------------------------------------------------------------------ playlists

def is_media_playlist(text: str) -> bool:
    return "#EXTINF" in text or "#EXT-X-TARGETDURATION" in text


def has_endlist(text: str) -> bool:
    return "#EXT-X-ENDLIST" in (text or "")


def parse_master(text: str, base_url: str) -> list:
    """Variants of a master playlist: bandwidth, width, height and absolute URI."""
    out = []
    lines = [line.strip() for line in (text or "").splitlines()]
    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        attrs = line.split(":", 1)[1]
        bw = re.search(r"(?:^|,)BANDWIDTH=(\d+)", attrs)
        res = re.search(r"RESOLUTION=(\d+)x(\d+)", attrs)
        uri = next((u for u in lines[i + 1:] if u and not u.startswith("#")), None)
        if not uri:
            continue
        out.append(
            {
                "bandwidth": int(bw.group(1)) if bw else 0,
                "width": int(res.group(1)) if res else 0,
                "height": int(res.group(2)) if res else 0,
                "uri": urljoin(base_url, uri),
            }
        )
    return out


def pick_variant(variants: list):
    """Highest bandwidth; on a tie the larger picture."""
    if not variants:
        return None
    return max(variants, key=lambda v: (v["bandwidth"], v["width"] * v["height"]))


# ------------------------------------------------------------------ paths and sidecar

def recording_base(save_location, username, started_at, *, model_id=None) -> pathlib.Path:
    """``{save_location}/Fansly/{username}/Livestreams/{username}_{YYYYMMDD_HHMMSS}_live``"""
    import ofscraper.classes.placeholder as placeholder

    path = placeholder.live_recording_path(
        save_location, folder_name(username), utc_start(started_at),
        site_name="Fansly", ext="mp4", model_id=model_id, reserve_suffix=_CHAT_SUFFIX,
    )
    return path.with_suffix("")


_CHAT_SUFFIX = "_chat.jsonl"


def part_path(base: pathlib.Path, n: int, *, started_at=None) -> pathlib.Path:
    import ofscraper.classes.placeholder as placeholder

    suffix = ".mp4" if n == 1 else f"_part{n}.mp4"
    if len(suffix) > len(_CHAT_SUFFIX):
        base = placeholder.fit_with_suffix(base, suffix, started_at)
    return base.with_name(f"{base.name}{suffix}")


def next_part_number(base: pathlib.Path, *, started_at=None) -> int:
    n = 1
    while part_path(base, n, started_at=started_at).exists():
        n += 1
    return n


def reserve_part(base: pathlib.Path, *, started_at=None) -> pathlib.Path:
    """Create the next free part file exclusively and return it.

    Only a file this recorder created is ever handed to ffmpeg, counted as a
    part or deleted, even when another process records the same stream.
    """
    base.parent.mkdir(parents=True, exist_ok=True)
    n = next_part_number(base, started_at=started_at)
    while True:
        path = part_path(base, n, started_at=started_at)
        try:
            with open(path, "x"):
                return path
        except FileExistsError:
            n += 1


def sidecar_path(base: pathlib.Path) -> pathlib.Path:
    return base.with_name(f"{base.name}.json")


def chat_path(base: pathlib.Path) -> pathlib.Path:
    return base.with_name(f"{base.name}{_CHAT_SUFFIX}")


# ------------------------------------------------------------------ ffmpeg

def ffmpeg_command(ffmpeg: str, url: str, out: pathlib.Path, user_agent: str = "") -> list:
    headers = f"Origin: {constants.ORIGIN}\r\nReferer: {constants.REFERER}\r\n"
    # -y: ``out`` is the empty file reserve_part() created for this recording
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if user_agent:
        cmd += ["-user_agent", user_agent]
    cmd += [
        "-headers", headers,
        "-live_start_index", "0",
        "-i", url,
        "-map", "0:v?", "-map", "0:a?",
        "-c", "copy",
        # HLS transport streams carry ADTS AAC, which MP4 can't hold as is
        "-bsf:a", "aac_adtstoasc",
        "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
        "-f", "mp4",
        str(out),
    ]
    return cmd


def ffmpeg_can_use(proxy: str) -> bool:
    """Whether ffmpeg sends its requests through this proxy. It only takes a
    lower-case http:// address with a host, and connects directly otherwise."""
    if not proxy.startswith("http://"):
        return False
    try:
        return bool(urlparse(proxy).hostname)
    except ValueError:
        return False


def ffmpeg_env(proxy: str) -> dict:
    """ffmpeg's environment with OFSC_PROXY as its proxy.

    ffmpeg reads ``http_proxy`` for every playlist reload and segment request,
    https ones included. It goes in the environment rather than -http_proxy so
    the proxy's login isn't in the command line, which other users can read.
    ``no_proxy`` is dropped: OFSC_PROXY is for every request. A proxy ffmpeg
    would ignore is refused rather than connecting directly.
    """
    if not ffmpeg_can_use(proxy):
        raise ValueError("ffmpeg can only use an http:// proxy")
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("no_proxy", "http_proxy")}
    env["http_proxy"] = proxy
    return env


async def run_ffmpeg(cmd: list, stop: asyncio.Event = None, proxy: str = None) -> int:
    """Run ffmpeg until it exits; on ``stop`` it is asked to finish cleanly."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        env=ffmpeg_env(proxy) if proxy else None,
    )
    waiter = asyncio.ensure_future(proc.communicate())
    stopper = asyncio.ensure_future(stop.wait()) if stop else None
    try:
        done, _ = await asyncio.wait(
            [waiter] + ([stopper] if stopper else []), return_when=asyncio.FIRST_COMPLETED
        )
        if waiter not in done:
            try:
                if proc.stdin and not getattr(proc.stdin, "is_closing", lambda: False)():
                    proc.stdin.write(b"q\n")
                    await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError):
                pass  # ffmpeg exited while the stop request was being sent
            try:
                await asyncio.wait_for(asyncio.shield(waiter), timeout=15)
            except asyncio.TimeoutError:
                proc.kill()
                await waiter
        _, err = waiter.result()
        if proc.returncode and err:
            log.debug(f"ffmpeg live: {strip_queries(err.decode(errors='replace'))[-500:]}")
        return proc.returncode
    finally:
        if stopper:
            stopper.cancel()
            await asyncio.gather(stopper, return_exceptions=True)
        if proc.returncode is None:
            proc.kill()
        if waiter.cancelled():
            await proc.wait()
        else:
            await waiter


# ------------------------------------------------------------------ one recording

class LiveRecorder:
    """Record one creator's live stream into numbered parts plus a sidecar.

    ``fetch_channel()`` returns a parsed channel (``live``, ``playbackUrl``,
    ``stream``...), ``fetch_text(url)`` returns a playlist's text or raises,
    ``ffmpeg_runner(cmd, stop)`` runs ffmpeg. All three are injectable so the
    recorder can be tested without Fansly.
    """

    def __init__(self, stream: dict, save_location, fetch_channel, fetch_text,
                 ffmpeg="ffmpeg", user_agent="", ffmpeg_runner=None,
                 max_failures=DEFAULT_MAX_FAILURES, backoff=(2, 30), chat=None,
                 schemes=FFMPEG_SCHEMES, proxy=None):
        self.stream = dict(stream)
        self.username = stream["username"]
        self.save_location = save_location
        self.fetch_channel = fetch_channel
        self.fetch_text = fetch_text
        self.ffmpeg = ffmpeg
        self.user_agent = user_agent
        self.proxy = proxy
        self.ffmpeg_runner = ffmpeg_runner or run_ffmpeg
        self.max_failures = max_failures
        self.backoff = backoff
        self.chat = chat
        self.schemes = tuple(schemes)
        self.parts = []
        # parts and chat file listed by an earlier run of the same stream
        self.earlier = {"parts": [], "chat": None}
        self.base = None
        self.started_at = None
        self.end_reason = None
        self.sidecar = {}

    def _backoff_delay(self, failures: int) -> float:
        first, cap = self.backoff
        return min(first * (2 ** max(failures - 1, 0)), cap)

    async def _resolve_variant(self, playback_url: str) -> str:
        text = await self.fetch_text(playback_url)
        if is_media_playlist(text):
            return playback_url
        variant = pick_variant(parse_master(text, playback_url))
        if not variant:
            raise PlaylistError("the master playlist lists no variants")
        return variant["uri"]

    def _read_earlier_sidecar(self):
        """A restart while the same stream is live continues its recording:
        keep the parts the earlier run listed."""
        path = sidecar_path(self.base)
        if not path.exists():
            return
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.debug(f"{self.username}: could not read the earlier sidecar: {e}")
            return
        if not isinstance(old, dict):
            return
        parts = old.get("parts")
        if isinstance(parts, list):
            self.earlier["parts"] = [p for p in parts if isinstance(p, str)]
        if isinstance(old.get("chat"), str):
            self.earlier["chat"] = old["chat"]

    def _write_sidecar(self):
        stream = self.stream
        parts = list(self.earlier["parts"])
        parts += [p.name for p in self.parts if p.name not in parts]
        self.sidecar = {
            "site": "fansly",
            "accountId": stream.get("accountId"),
            "username": self.username,
            "streamId": stream.get("streamId"),
            "channelId": stream.get("channelId"),
            "title": stream.get("title"),
            "startedAt": utc_start(stream.get("startedAt")).isoformat(),
            "parts": parts,
            "chat": chat_path(self.base).name if self.chat else self.earlier["chat"],
            "endReason": self.end_reason,
        }
        path = sidecar_path(self.base)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.sidecar, indent=2, ensure_ascii=False), encoding="utf-8")

    def _update_stream(self, channel: dict):
        s = channel.get("stream") or {}
        for key, value in (("streamId", s.get("id")), ("channelId", channel.get("id") or s.get("channelId")),
                           ("title", s.get("title")), ("startedAt", s.get("startedAt"))):
            if value and not self.stream.get(key):
                self.stream[key] = value

    async def run(self, stop: asyncio.Event = None) -> dict:
        stop = stop or asyncio.Event()
        failures = 0
        chat_task = None
        account_id = self.stream.get("accountId")
        events.emit_sync(
            "live_stream",
            site="fansly",
            account_id=account_id,
            username=self.username,
            status="joining",
            title=self.stream.get("title"),
            started_at=self.stream.get("startedAt"),
            reason="Checking stream channel...",
        )
        try:
            while not stop.is_set():
                try:
                    channel = await self.fetch_channel()
                except Exception as e:
                    log.debug(f"{self.username}: channel fetch failed: {e}")
                    channel = None
                if channel is not None and not channel.get("live"):
                    self.end_reason = self.end_reason or "not live"
                    break
                if channel is not None:
                    self._update_stream(channel)
                    mask_url_secrets(channel.get("playbackUrl"))
                if self.base is None:
                    self.started_at = utc_start(self.stream.get("startedAt"))
                    self.base = recording_base(self.save_location, self.username,
                                               self.started_at,
                                               model_id=self.stream.get("accountId"))
                    self.base.parent.mkdir(parents=True, exist_ok=True)
                    self._read_earlier_sidecar()
                # chat starts with the first channel that came back, so a
                # failed first fetch only delays it to the next refresh
                if self.chat and channel and chat_task is None:
                    chat_task = asyncio.ensure_future(
                        self.chat.run(channel, chat_path(self.base), stop))
                ended, produced = await self._record_part(channel, stop)
                if ended:
                    self.end_reason = "stream ended"
                    break
                failures = 0 if produced else failures + 1
                if failures >= self.max_failures:
                    self.end_reason = f"stopped after {failures} failed attempts"
                    log.info(f"{self.username}: livestream recording {self.end_reason}")
                    break
                delay = self._backoff_delay(failures or 1)
                events.emit_sync(
                    "live_stream",
                    site="fansly",
                    account_id=account_id,
                    username=self.username,
                    status="retrying",
                    title=self.stream.get("title"),
                    reason=f"Stream dropped; retry in {delay:.0f}s ({failures}/{self.max_failures})",
                )
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
            if stop.is_set() and not self.end_reason:
                self.end_reason = "stopped"
        finally:
            if stop.is_set() and not self.end_reason:
                self.end_reason = "stopped"
            if chat_task:
                chat_task.cancel()
                await asyncio.gather(chat_task, return_exceptions=True)
            if self.base is not None:
                self._write_sidecar()
            has_parts = bool(self.parts or self.earlier["parts"])
            if stop.is_set() or self.end_reason == "stopped":
                final_status = "stopped"
            elif not has_parts and failures >= self.max_failures:
                final_status = "failed"
            else:
                final_status = "ended"
            events.emit_sync(
                "live_stream",
                site="fansly",
                account_id=account_id,
                username=self.username,
                status=final_status,
                part_path=self.parts[-1] if self.parts else None,
                part_num=len(self.earlier["parts"]) + len(self.parts),
                reason=self.end_reason or "ended",
            )
        return self.sidecar

    async def _record_part(self, channel, stop):
        """Record one part. Returns (stream ended, new data written)."""
        if channel is None or not channel.get("playbackUrl"):
            return False, False
        try:
            variant = await self._resolve_variant(channel["playbackUrl"])
        except Exception as e:
            log.debug(f"{self.username}: playlist failed: {e}")
            return False, False
        mask_url_secrets(variant)
        scheme = urlparse(variant).scheme.lower()
        if scheme not in self.schemes:
            log.info(f"{self.username}: skipping a variant URL with scheme {scheme or 'none'!r}")
            return False, False
        out = reserve_part(self.base, started_at=self.started_at)
        log.info(f"{self.username}: recording livestream to {out.name}")
        events.emit_sync(
            "live_stream",
            site="fansly",
            account_id=self.stream.get("accountId"),
            username=self.username,
            status="recording",
            title=self.stream.get("title"),
            started_at=self.stream.get("startedAt"),
            part_path=out,
            part_num=len(self.earlier["parts"]) + len(self.parts) + 1,
            reason=out.name,
        )
        try:
            await self.ffmpeg_runner(
                ffmpeg_command(self.ffmpeg, variant, out, self.user_agent), stop,
                **({"proxy": self.proxy} if self.proxy else {}))
        finally:
            # decided from the file, so a part ffmpeg wrote is kept and listed
            # even when the runner raised or was cancelled afterwards; an
            # empty reserved file (ffmpeg wrote nothing) is removed
            produced = out.exists() and out.stat().st_size > 0
            if produced:
                self.parts.append(out)
                self._write_sidecar()
            else:
                out.unlink(missing_ok=True)
        if stop.is_set():
            return False, produced
        try:
            ended = has_endlist(await self.fetch_text(variant))
        except Exception as e:
            log.debug(f"{self.username}: playlist re-check failed: {e}")
            ended = False
        return ended, produced


# ------------------------------------------------------------------ app glue

def run_blocking(watch: bool, runner=None, menu=False, login_check=None):
    """Record in the foreground; Ctrl+C stops the recordings cleanly first."""
    return runtime.run_blocking(watch, runner=runner, menu=menu, login_check=login_check, thread_cls=LiveThread)


def start_watch_thread(runner=None) -> LiveThread:
    """Daemon mode: watch for livestreams beside the scheduled scrapes."""
    return runtime.start_watch_thread(runner=runner, thread_cls=LiveThread)


# A space distinguishes the watchlist lookup from a creator's username.
_FOLLOWING = "followed creators"


def _filter_models(models):
    import ofscraper.managers.manager as manager
    from ofscraper.managers.model import ModelManager

    model_manager = getattr(manager.Manager, "model_manager", None) or ModelManager()
    return model_manager.filter_models(models)


class _LiveTargets:
    """Resolve creators and track lookup retries for one Fansly watch session."""

    def __init__(self, client, opts, watch):
        self.client = client
        self.opts = opts
        self.log_poll_state = PollStateLogger("Fansly", watch)
        self.announced_no_targets = False
        self.streaks = {}
        self.poll = 0
        self.refresh_state = {}
        self.misses = {}
        self.backed_off = set()
        self.tried = set()
        self._clear_accounts()

    def _clear_accounts(self):
        # Refresh accounts without losing the retry schedule for missing names.
        self.resolved = {}
        self.unfollowed = {}
        self.allowed = {}
        self.following_ids = None
        self.following_targets = None
        # the creators Fansly lists choose (ids to keep, ids to leave out), kept once read, as -u
        # names are. Until they can be read a check fails, so nobody on a --black-list is recorded
        self.list_ids = None

    def _begin_poll(self, watcher):
        self.poll += 1
        self.tried.clear()
        if self.opts["refresh_users"] and refresh_due(self.refresh_state):
            self._clear_accounts()
        take_readded = getattr(watcher, "take_readded", None)
        for name in take_readded() if take_readded else ():
            self.misses.pop(name, None)

    def _emit_lookup_backoffs(self, active):
        prune_misses(self.misses, active, keep=(_FOLLOWING,))
        runtime.emit_lookup_backoffs(
            "fansly", [(self.misses, self.poll)], self.backed_off, skip=(_FOLLOWING,)
        )

    async def _following_ids(self):
        if self.following_ids is None:
            import ofscraper.utils.me as me_util
            from ofscraper.sites.fansly import api

            try:
                ids = await api.following_ids(self.client, me_util.get_id())
                self.following_ids = {str(fid) for fid in ids}
            except Exception as e:
                log.debug(f"Fansly: could not fetch following list for live fallback: {e}")
        return self.following_ids

    async def _following_targets(self):
        """The watchlist shows all followed accounts, including offline ones."""
        from ofscraper.classes.of.models import Model
        from ofscraper.sites.fansly import scrape

        if self.following_targets is not None:
            return self.following_targets
        if not lookup_due(self.misses, _FOLLOWING, self.poll):
            return []
        followed = await self._following_ids()
        if followed is None:
            count_misses(self.misses, [_FOLLOWING], [_FOLLOWING])
            return []
        try:
            rows = await scrape.get_models_by_id(sorted(followed), c=self.client) if followed else []
            models = [Model(row) for row in rows]
            if self.opts["has_filters"] and models:
                models = _filter_models(models)
            self.following_targets = [
                {"accountId": str(m.id), "username": m.name} for m in models
            ]
        except Exception as e:
            log.debug(f"Fansly: could not fetch following targets for live monitoring: {e}")
            count_misses(self.misses, [_FOLLOWING], [_FOLLOWING])
            return []
        count_misses(self.misses, [_FOLLOWING], [])
        return self.following_targets

    async def _models(self, names):
        from ofscraper.classes.of.models import Model
        from ofscraper.sites.fansly import scrape

        return [Model(row) for row in await scrape.get_models(names, c=self.client)]

    async def _resolve_names(self, names):
        # A missing name is tried at most once per poll. A filtered account
        # was found, so cache the empty result until the next refresh.
        unresolved = [
            name for name in names
            if name and str(name).lower() not in self.resolved
            and str(name).lower() not in self.tried
            and lookup_due(self.misses, str(name).lower(), self.poll)
        ]
        if not unresolved:
            return
        keys = [str(name).lower() for name in unresolved]
        self.tried.update(keys)
        models = await self._models(unresolved)
        returned = {key for model in models for key in model_keys(model)}
        if self.opts["has_filters"] and models:
            models = _filter_models(models)
        by_key = {}
        for model in models:
            target = {"accountId": str(model.id), "username": model.name}
            aliases = model.model.get("looked_up_as")
            if aliases:
                target["looked_up_as"] = list(aliases)
            for key in model_keys(model):
                by_key.setdefault(key, []).append(target)
        for key in keys:
            if key in returned:
                self.resolved[key] = by_key.get(key, [])
        count_misses(self.misses, keys, [k for k in keys if k not in returned])

    async def _resolve(self, names, skip, *, unfollowed_only=False):
        await self._resolve_names(names)
        keys = [str(name).lower() for name in names if name]
        if unfollowed_only:
            pending = [k for k in keys if k in self.resolved and k not in self.unfollowed]
            followed = await self._following_ids() if pending else None
            # If the list request failed, check all these accounts this poll.
            if followed is not None:
                for key in pending:
                    self.unfollowed[key] = [
                        target for target in self.resolved[key]
                        if target["accountId"] not in followed
                    ]

        selected = {}
        for key in keys:
            targets = self.resolved.get(key, [])
            if unfollowed_only:
                targets = self.unfollowed.get(key, targets)
            for target in targets:
                selected.setdefault(target["accountId"], target)
        return [
            t for t in selected.values()
            if t["accountId"] not in self.list_ids[1]
            and not matches_account(t["username"], t["accountId"], skip)
        ]

    async def _streams_for_targets(self, targets):
        from ofscraper.sites.fansly import live_api

        if not targets:
            return []
        sem = asyncio.Semaphore(self.opts["check_concurrency"])

        async def check_one(target):
            async with sem:
                channel = await live_api.get_channel(self.client, target["accountId"])
            if not channel.get("live"):
                return None
            stream = channel.get("stream") or {}
            return {
                **target,
                "streamId": stream.get("id"),
                "channelId": channel.get("id") or stream.get("channelId"),
                "title": stream.get("title"),
                "startedAt": stream.get("startedAt"),
                "status": channel.get("status"),
            }

        results = await asyncio.gather(
            *(check_one(t) for t in targets), return_exceptions=True
        )
        # Keep other creators' streams when one channel check fails.
        failed = [
            (t, r) for t, r in zip(targets, results, strict=True)
            if isinstance(r, Exception)
        ]
        for target, error in failed:
            log.debug(f"Fansly: live check for {target['username']} failed: {error}")
        warn_streak(self.streaks, "checks", failed and (
            f"Fansly: live check failed for {len(failed)} creator(s): {failed[0][1]}"
        ))
        return [r for r in results if isinstance(r, dict)]

    async def _filter_online(self, streams):
        if not self.opts["has_filters"]:
            return streams
        unchecked = [s for s in streams if str(s["accountId"]) not in self.allowed]
        if unchecked:
            models = await self._models([s["username"] for s in unchecked])
            allowed = {str(m.id) for m in _filter_models(models)}
            returned = {str(m.id) for m in models}
            for stream in unchecked:
                account = str(stream["accountId"])
                if account in returned:
                    self.allowed[account] = account in allowed
        return [s for s in streams if self.allowed.get(str(s["accountId"]), False)]

    async def _check_extra(self, missing, skip, selected):
        """Check explicit names missing from the followed streams list."""
        monitored = []
        try:
            monitored = await self._resolve(missing, skip)
            # individual mode checks every named creator, followed or not
            targets = monitored if self.opts["username_search"] == "individual" else (
                await self._resolve(missing, skip, unfollowed_only=True)
            )
            extra = await self._streams_for_targets(targets)
            seen_ids = {str(s["accountId"]) for s in selected}
            for item in extra:
                if str(item["accountId"]) not in seen_ids:
                    seen_ids.add(str(item["accountId"]))
                    selected.append(item)
            warn_streak(self.streaks, "fallback")
        except Exception as e:
            warn_streak(self.streaks, "fallback", f"Fansly: checking extra creators failed: {e}")
        return monitored

    async def _read_lists(self):
        from ofscraper.sites.fansly import scrape

        if self.list_ids is None:
            try:
                self.list_ids = await scrape.list_scope(self.client)
            except Exception as e:
                raise RuntimeError(f"couldn't read the lists --user-list and --black-list name: {e}") from e

    def _in_lists(self, account_id, followed):
        """Whether the lists let this creator be recorded. A --user-list list narrows
        the followed creators; -u names are recorded anyway."""
        keep, leave_out = self.list_ids
        return str(account_id) not in leave_out and (
            keep is None or not followed or str(account_id) in keep
        )

    async def _select(self, following, names, active, excluded):
        from ofscraper.sites.fansly import live_api

        if not following and not names:
            runtime.emit_targets("fansly")
            self._emit_lookup_backoffs(())
            return []

        await self._read_lists()
        skip = username_keys(excluded)
        mode = self.opts["username_search"]
        if not following and mode == "individual":
            targets = await self._resolve(names, skip)
            if not targets and not self.announced_no_targets:
                log.warning("No matching creators found to check for livestreams.")
                self.announced_no_targets = True
            online = await self._streams_for_targets(targets)
            selected = select_streams(online, active, excluded)
            runtime.emit_targets("fansly", targets, excluded=excluded)
            self._emit_lookup_backoffs(set(names) - skip)
            return selected

        online = await live_api.get_online_streams(self.client)
        selected = select_streams(online, active, excluded)
        missing, monitored = [], []
        if names and mode != "list":
            matched = username_keys(
                [s.get("username") for s in selected] + [s.get("accountId") for s in selected]
            )
            missing = [
                name for name in names
                if name and str(name).lower() not in matched and str(name).lower() not in skip
            ]
            if missing:
                monitored = await self._check_extra(missing, skip, selected)
        selected = select_streams(await self._filter_online(selected), active, excluded)
        # a name can be an old one, so those looked up are known by their id
        named = username_keys(names) | {str(t["accountId"]) for t in monitored}
        selected = [
            s for s in selected
            if self._in_lists(s["accountId"], not matches_account(s.get("username"), s["accountId"], named))
        ]
        watchlist = await self._following_targets() if following and self.opts["tui"] else []
        watchlist = [t for t in watchlist if self._in_lists(t["accountId"], True)]
        runtime.emit_targets("fansly", watchlist, monitored, selected, excluded=excluded)
        self._emit_lookup_backoffs(missing)
        return selected

    async def fetch_online(self, watcher):
        self._begin_poll(watcher)
        scope = runtime.LiveWatcher.effective_scope(watcher, self.opts)
        try:
            selected = await self._select(*scope)
            warn_streak(self.streaks, "poll")
            self.log_poll_state(selected)
            return selected
        except Exception as e:
            warn_streak(self.streaks, "poll", f"Fansly livestream check failed: {e}")
            log.debug("The failed livestream check:", exc_info=True)
            raise


async def run(watch: bool = False, stop: asyncio.Event = None):
    """Record the selected creators who are live: once, or watching until stopped."""
    import ofscraper.sites as sites

    if not sites.is_fansly():
        from ofscraper.sites.onlyfans import live as onlyfans_live

        return await onlyfans_live.run(watch, stop)

    import ofscraper.managers.manager as manager
    import ofscraper.utils.of_env.of_env as of_env
    import ofscraper.utils.paths.common as common_paths
    import ofscraper.utils.system.ffmpeg as ffmpeg_finder
    from ofscraper.managers.model import ModelManager
    from ofscraper.managers.sessionmanager.sessionmanager import HEADERS
    from ofscraper.sites.fansly import auth as fansly_auth
    from ofscraper.sites.fansly import live_api, live_chat, live_socket

    opts = options()
    # --user-list / --black-list are Fansly lists, read once below (list_scope), not model filters
    opts["has_filters"] = ModelManager.has_active_filters(lists=False)
    auth = fansly_auth.read_auth()
    save_location = common_paths.get_save_location()
    ffmpeg = ffmpeg_finder.get_ffmpeg()
    proxy = of_env.getattr("PROXY") or None
    watch_areas = runtime.resolve_watch_areas(opts)
    watch_live = (not watch) or ("live" in watch_areas)
    dl_areas = tuple(a for a in ("posts", "messages") if a in watch_areas)

    # new posts and messages don't need ffmpeg to connect
    if watch_live and proxy and not ffmpeg_can_use(proxy):
        # ffmpeg would connect directly, so nothing is recorded
        log.error(
            "Not recording Fansly livestreams: OFSC_PROXY is set, but ffmpeg "
            "can only use an http:// proxy (http://host:port or "
            "http://user:password@host:port) and would connect without it. "
            "Set OFSC_PROXY to an http:// proxy, or unset it to record "
            "without a proxy."
        )
        return

    if watch:
        if watch_live:
            slots = "1 slot" if opts["max_concurrent"] == 1 else f"{opts['max_concurrent']} slots"
            log.info(f"Watching Fansly livestreams ({opts['interval']}s, {slots})")
        else:
            log.info(f"Watching Fansly for new {' and '.join(dl_areas) or 'content'}...")
    else:
        log.info("Checking for active Fansly livestreams...")

    # playlists get one attempt each: a 403 means "fetch a fresh URL", not "retry"
    async with manager.Manager.session.aget_ofsession() as c, \
            manager.Manager.session.aget_ofsession(retries=1) as playlists:
        targets = _LiveTargets(c, opts, watch)

        async def fetch_online():
            return await targets.fetch_online(watcher)

        async def fetch_text(url):
            # CDN playlist: session routing gives it browser headers only
            async with playlists.requests_async(url=url, actions=[HEADERS], exceptions=[]) as r:
                if r.status_code == 404:
                    raise PlaylistError("playlist not found")
                return await r.text_()

        async def record(stream, stop_event):
            async def fetch_channel():
                return await live_api.get_channel(c, stream["accountId"])

            chat = None
            if getattr(watcher, "chat_enabled", opts["chat"]):
                chat = live_chat.ChatRecorder(
                    live_chat.aiohttp_connect(auth.get("user_agent"), proxy),
                    auth.get("authorization_token"),
                    username=stream["username"],
                )
            await LiveRecorder(
                stream, save_location, fetch_channel, fetch_text, max_failures=opts["max_failures"],
                ffmpeg=ffmpeg, user_agent=auth.get("user_agent") or "", chat=chat,
                proxy=proxy,
            ).run(stop_event)

        raw_u = opts["usernames"]
        init_names = [raw_u] if isinstance(raw_u, str) else list(raw_u or [])
        watcher = LiveWatcher(
            fetch_online, record,
            max_concurrent=opts["max_concurrent"],
            interval=opts["interval"],
            jitter=opts["jitter"],
            once=not watch,
            site="fansly",
            chat_enabled=opts["chat"],
            include_following=wants_all_usernames(raw_u),
            extra_usernames=init_names,
            excluded_usernames=opts["excluded"],
        )
        import ofscraper.utils.config.data as config_data

        dl_targets = opts.get("download_new") or []
        ignore_saved = opts["watch_only_named"]

        async def _fansly_poll_new():
            """Periodically scan Fansly posts/messages posted after Watch started."""
            import ofscraper.main.close.exit_status as exit_status
            import ofscraper.utils.config.file as config_file
            import ofscraper.utils.live.turns as turns
            from ofscraper.sites.onlyfans import download_new as dl_new

            area_map = {"posts": "timeline", "messages": "messages"}
            scan_areas = [area_map[a] for a in dl_areas if a in area_map]
            interval_secs = max(60.0, float(opts.get("watch_interval") or 30) * 60.0)
            mt_list = opts.get("mediatypes") or ()
            if not scan_areas:
                return
            started_at = since = dl_new.start_time(dl_new.START_CLOCK_SKEW)
            scanned = None
            saved_dl = []

            def wanted():
                """Who to scan, or None for nobody yet: a creator can be added to config.json later."""
                nonlocal saved_dl
                if not ignore_saved:
                    try:
                        saved_dl = config_data.get_live_download_new(config=config_file.read_file())
                    except (OSError, ValueError) as e:
                        # as halfway through an edit: its last list stays
                        log.debug(
                            f"config.json couldn't be read, so the creators stay as they are: {type(e).__name__}"
                        )
                combined_dl = list(dict.fromkeys([*dl_targets, *saved_dl]))
                if combined_dl:
                    return combined_dl
                return list(init_names) if opts.get("watch_areas") else None

            said = False

            def say():
                nonlocal said
                if not said:
                    said = True
                    log.info(
                        f"Watching Fansly for new {' and '.join(dl_areas)} posted after {started_at} UTC "
                        f"(checking every {int(interval_secs // 60)}m)..."
                    )

            if wanted() is not None:
                say()
            while True:
                await _sleep(interval_secs)
                while not config_file.keep_file():
                    await asyncio.sleep(dl_new.CONFIG_WAIT)
                source_targets = wanted()
                if source_targets is None:
                    continue
                say()
                want_all = (
                    not source_targets
                    or any(str(n).strip().lower() in {"all", "*"} for n in source_targets)
                )
                batch_target = "ALL" if want_all else source_targets
                if batch_target != scanned:
                    # someone was added, who hasn't been scanned since Watch started
                    since, scanned = started_at, batch_target
                scan_from = max(started_at, dl_new.start_time(SCAN_OVERLAP))
                cmd = dl_new.scan_command(
                    batch_target,
                    scan_areas,
                    mediatypes=mt_list,
                    after=since,
                    keep_creator_filters=want_all,
                )
                try:
                    async with turns.scanning_async():
                        code = await dl_new._run(cmd)
                    if code == exit_status.OK:
                        since = scan_from
                    else:
                        try:
                            why = exit_status.label(code)
                        except ValueError:
                            why = f"exit {code}"
                        log.warning(f"Fansly watch scan finished with status {code} ({why})")
                except OSError as e:
                    log.warning(f"Fansly watch scan failed: {e}")

        events_task = None
        poll_new_task = None
        if watch and watch_live and auth.get("authorization_token"):
            # Fansly's own live events make the watcher check at once; the timed checks carry on
            events_task = asyncio.create_task(live_socket.listen(
                live_chat.aiohttp_connect(auth.get("user_agent"), proxy, url=live_socket.WS_URL),
                auth.get("authorization_token"),
                watcher.request_poll,
            ))
            events_task.add_done_callback(runtime.log_task_crash("Fansly", "live event"))
        # also without any creators yet: the list in config.json can get some later
        if watch and dl_areas and (opts.get("watch_areas") or dl_targets or not ignore_saved):
            poll_new_task = asyncio.create_task(_fansly_poll_new())
            poll_new_task.add_done_callback(runtime.log_task_crash("Fansly", "download-new"))
        try:
            if watch_live:
                await watcher.run(stop)
            else:
                events.emit_sync("live_poll", site="fansly", state="idle", count=0)
                stop_ev = stop or asyncio.Event()
                await stop_ev.wait()
        finally:
            for task in (events_task, poll_new_task):
                if task is not None:
                    task.cancel()
            pending = [t for t in (events_task, poll_new_task) if t is not None]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
