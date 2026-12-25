"""Shows livestreams in VLC while they're recorded (``--live-view``, or Watch in the live screen for one of them).

The recorders say when a file begins and what's said in the chat (``ofscraper.utils.events``). The file is read as
it grows and given to VLC through its stdin, so VLC waits for more instead of stopping at the end of what's there.
Each player has its own threads and only reads the file: a paused or closed VLC never holds up the recording.

Comments are read every few seconds, so they come late. With the chat on, VLC is therefore opened a little after the
recording began, with that much to play at once, and each comment is shown when the picture gets to its time.

Watch can come long after the recording began. VLC can't skip ahead in what comes through stdin, so what's recorded
is then read with PyAV and given to it from a recent key picture on.
"""

import collections
import datetime
import logging
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import ofscraper.utils.events as events

log = logging.getLogger("shared")

CHAT_LINES = 3
WAIT = 0.25  # seconds between looks for more to play
BEHIND = 12  # seconds the picture is behind with the chat on: a little more than comments are late
READY = 1  # seconds VLC takes to show the first picture
JOIN = 3  # seconds behind the newest picture that Watch begins, at least
ENDED = ("remuxing", "ended", "stopped", "failed")
USUAL_PLACES = (
    "C:/Program Files/VideoLAN/VLC/vlc.exe",
    "C:/Program Files (x86)/VideoLAN/VLC/vlc.exe",
    "/Applications/VLC.app/Contents/MacOS/VLC",
)

_players = {}  # (site, username): the player of the file being recorded
_behind = 0
_every = False  # whether each stream is shown (--live-view), or only those Watch was chosen for
_vlc = None


def find_vlc() -> str | None:
    return shutil.which("vlc") or next((place for place in USUAL_PLACES if pathlib.Path(place).is_file()), None)


def start(chat=False):
    """Show every stream recorded from now on, with what's said when ``chat`` is on. Doing it again changes nothing."""
    global _behind, _every, _vlc
    _vlc = find_vlc()
    _every = bool(_vlc)
    if not _vlc:
        log.warning("--live-view needs VLC, which wasn't found. Livestreams are recorded without showing them.")
        return
    _behind = BEHIND if chat else 0
    events.subscribe("live_stream", _on_stream)
    if chat:
        events.subscribe("live_chat", _on_chat)


def watch(site, username, path, chat=False) -> bool:
    """Show one stream, from about now on, with what's said when ``chat`` is on. False if it's on screen already."""
    global _vlc
    key, path = (site, username), pathlib.Path(path)
    player = _players.get(key)
    if player and player.path == path and not player.closed.is_set():
        return False
    _vlc = _vlc or find_vlc()
    if not _vlc:
        raise FileNotFoundError("VLC wasn't found. Install it to watch livestreams.")
    events.subscribe("live_stream", _on_stream)
    if chat:
        events.subscribe("live_chat", _on_chat)
    if player:
        player.over.set()
    _players[key] = Player(_vlc, path, username, BEHIND if chat else 0, join=True)
    _players[key].start()
    return True


def _on_stream(site=None, username=None, status=None, part_path=None, **_):
    key = (site, username)
    player = _players.get(key)
    path = pathlib.Path(part_path) if part_path else None
    if player and player.closed.is_set() and not _every:
        opens = False  # it was closed: Watch opens it again
    else:
        opens = player.path != path if player else _every
    if status == "recording" and path and opens:
        if player:
            player.over.set()
        _players[key] = Player(_vlc, path, username, player.behind if player else _behind)
        _players[key].start()
    elif status in ENDED and player:
        _players.pop(key).over.set()


def _on_chat(site=None, username=None, sender=None, content=None, received_at=None, **_):
    if player := _players.get((site, username)):
        player.say(sender, content, _seconds(received_at))


def _seconds(when) -> float:
    try:
        return datetime.datetime.fromisoformat(when).timestamp()
    except (TypeError, ValueError):
        return time.time()


def overlay(lines) -> str:
    """The chat as VLC's text overlay takes it: one line, which it wraps. A % would be read as a code, and one it
    doesn't know makes VLC hang."""
    return " • ".join(" ".join(line.split()) for line in lines).replace("%", "\uff05") or " "


class Player(threading.Thread):
    """One VLC window, playing ``path`` until ``over`` is set and all of it was given: from its start, or from a
    recent key picture on when ``join`` is set."""

    def __init__(self, vlc, path, username, behind=0, join=False):
        super().__init__(daemon=True, name=f"live-view-{username}")
        self.vlc, self.path, self.username, self.behind = vlc, path, username, behind
        self.join_late = join
        self.over = threading.Event()
        self.closed = threading.Event()
        self.given = 0  # bytes VLC took
        self.began = time.time()
        self.late = None  # seconds the picture is behind, once there is one
        self.said = []  # (when, line), those not shown yet
        self.shown = []

    def say(self, sender, content, when):
        if self.closed.is_set():
            return
        self.said.append((when, f"{sender}: {content}"))

    def command(self, chat) -> list:
        return [self.vlc, "--no-one-instance", "--play-and-exit", "--no-video-title-show",
                f"--meta-title={self.username} (live)",
                "--sub-source=marq", f"--marq-file={chat}", "--marq-refresh=500", "--marq-position=9", "-"]

    def run(self):
        try:
            with tempfile.TemporaryDirectory(prefix="ofscraper-", ignore_cleanup_errors=True) as folder:
                chat = pathlib.Path(folder) / "chat.txt"
                chat.write_text(overlay([]), encoding="utf-8")
                if self.behind:
                    threading.Thread(target=self._show_chat, args=(chat,), daemon=True).start()
                if not self.join_late:
                    self.over.wait(self.behind)
                self._play(chat)
        except OSError as e:
            log.warning(f"{self.username}: couldn't show the livestream in VLC: {e.strerror or type(e).__name__}")
        finally:
            self.closed.set()

    def _play(self, chat):
        vlc = subprocess.Popen(self.command(chat), bufsize=0, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=sys.platform != "win32")
        try:
            with vlc.stdin:
                (self._feed_from_now if self.join_late else self._feed)(vlc)
        except OSError:
            pass  # VLC was closed
        vlc.wait()

    def _feed(self, vlc):
        while vlc.poll() is None:
            over = self.over.is_set()  # before reading, so nothing written until then is missed
            data = self._read()
            if data:
                if self.late is None:
                    self.late = time.time() - self.began + READY
                self.given += vlc.stdin.write(data)  # it may take only part of it
            elif over:
                return
            else:
                self.over.wait(WAIT)

    def _feed_from_now(self, vlc):
        import av

        growing = _Growing(self, vlc)
        try:
            with av.open(growing) as recording, \
                    av.open(_Whole(vlc.stdin), "w", format="matroska",
                            options={"cluster_time_limit": "500", "flush_packets": "1"}) as shown:
                tracks = {s.index: shown.add_stream_from_template(s)
                          for s in (*recording.streams.video[:1], *recording.streams.audio[:1])}
                growing.waited = False  # opening it reads ahead, in a short recording up to the end
                begins = None  # seconds into the recording that VLC's first picture is
                for packet, at in self._from_now(recording, growing):
                    if begins is None:
                        begins = at
                    early = round(begins / packet.time_base)
                    packet.pts -= early
                    packet.dts -= early
                    packet.stream = tracks[packet.stream.index]
                    shown.mux_one(packet)
        except av.FFmpegError as e:
            log.debug(f"{self.username}: VLC was given no more: {type(e).__name__}")

    def _from_now(self, recording, growing):
        """The recording's packets and their times, from the newest key picture that's far enough behind."""
        pictures = recording.streams.video
        parts = collections.deque()  # what may be the beginning, one part per key picture

        def begin():
            begins, newest = parts[0][0][1], parts[-1][-1][1]
            self.late = newest - begins + READY
            held = [one for part in parts for one in part if one[1] >= begins]
            parts.clear()
            return held

        begun = False
        for packet in recording.demux(*pictures[:1], *recording.streams.audio[:1]):
            if packet.dts is None or packet.pts is None:
                continue
            at = float(packet.dts * packet.time_base)
            if begun:
                yield packet, at
                continue
            if packet.is_keyframe and (not pictures or packet.stream.type == "video"):
                parts.append([])
            if parts:
                parts[-1].append((packet, at))
            while len(parts) > 1 and parts[1][0][1] <= at - (self.behind or JOIN):
                parts.popleft()
            if parts and growing.waited:
                begun = True
                yield from begin()
        if parts:  # it ended before more came
            yield from begin()

    def _read(self, most=1 << 16) -> bytes:
        """What comes next. The file isn't kept open: Windows couldn't delete it once it's converted to MP4."""
        try:
            with open(self.path, "rb") as file:
                file.seek(self.given)
                return file.read(most)
        except FileNotFoundError:
            return b""

    def _show_chat(self, chat):
        while not self.closed.wait(WAIT):
            now = time.time() - self.late if self.late is not None else 0
            due = sorted(said for said in list(self.said) if said[0] <= now)
            if not due:
                continue
            for said in due:
                self.said.remove(said)
            self.shown = [*self.shown, *(line for _, line in due)][-CHAT_LINES:]
            try:
                chat.write_text(overlay(self.shown), encoding="utf-8")
            except OSError as e:
                log.debug(f"couldn't show a chat line: {type(e).__name__}")


class _Growing:
    """A player's recording as PyAV reads it: the end isn't the end while more is being recorded."""

    def __init__(self, player, vlc):
        self.player, self.vlc = player, vlc
        self.waited = False  # whether all there was has been read

    def read(self, most) -> bytes:
        while self.vlc.poll() is None:
            over = self.player.over.is_set()  # before reading, so nothing written until then is missed
            data = self.player._read(most)
            if data:
                self.player.given += len(data)
                return data
            self.waited = True
            if over:
                break
            self.player.over.wait(WAIT)
        return b""


class _Whole:
    """A pipe that takes all it's given: one write to the pipe itself may take only part of it."""

    def __init__(self, pipe):
        self.pipe = pipe

    def write(self, data) -> int:
        left = memoryview(data)
        while left:
            left = left[self.pipe.write(left):]
        return len(data)
