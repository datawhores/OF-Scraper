"""Shows livestreams in VLC while they're recorded (``--live-view``).

The recorders say when a file begins and what's said in the chat (``ofscraper.utils.events``). The file is read as
it grows and given to VLC through its stdin, so VLC waits for more instead of stopping at the end of what's there.
Each player has its own threads and only reads the file: a paused or closed VLC never holds up the recording.

Comments are read every few seconds, so they come late. With the chat on, VLC is therefore opened a little after the
recording began, with that much to play at once, and each comment is shown when the picture gets to its time.
"""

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
ENDED = ("remuxing", "ended", "stopped", "failed")
USUAL_PLACES = (
    "C:/Program Files/VideoLAN/VLC/vlc.exe",
    "C:/Program Files (x86)/VideoLAN/VLC/vlc.exe",
    "/Applications/VLC.app/Contents/MacOS/VLC",
)

_players = {}  # (site, username): the player of the file being recorded
_behind = 0
_vlc = None


def find_vlc() -> str | None:
    return shutil.which("vlc") or next((place for place in USUAL_PLACES if pathlib.Path(place).is_file()), None)


def start(chat=False):
    """Show every stream recorded from now on, with what's said when ``chat`` is on. Doing it again changes nothing."""
    global _behind, _vlc
    _vlc = find_vlc()
    if not _vlc:
        log.warning("--live-view needs VLC, which wasn't found. Livestreams are recorded without showing them.")
        return
    _behind = BEHIND if chat else 0
    events.subscribe("live_stream", _on_stream)
    if chat:
        events.subscribe("live_chat", _on_chat)


def _on_stream(site=None, username=None, status=None, part_path=None, **_):
    key = (site, username)
    player = _players.get(key)
    if status == "recording" and part_path and (player is None or player.path != part_path):
        if player:
            player.over.set()
        _players[key] = Player(_vlc, part_path, username, _behind)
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
    """One VLC window, playing ``path`` from its start until ``over`` is set and all of it was given."""

    def __init__(self, vlc, path, username, behind=0):
        super().__init__(daemon=True, name=f"live-view-{username}")
        self.vlc, self.path, self.username, self.behind = vlc, path, username, behind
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
                self._feed(vlc)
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

    def _read(self) -> bytes:
        """What comes next. The file isn't kept open: Windows couldn't delete it once it's converted to MP4."""
        try:
            with open(self.path, "rb") as file:
                file.seek(self.given)
                return file.read(1 << 16)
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
