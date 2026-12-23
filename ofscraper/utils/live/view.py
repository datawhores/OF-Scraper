"""Shows livestreams in VLC while they're recorded (``--live-view``).

The recorders say when a file begins and what's said in the chat (``ofscraper.utils.events``). The file is read as
it grows and given to VLC through its stdin, so VLC waits for more instead of stopping at the end of what's there.
Each player has its own thread and only reads the file: a paused or closed VLC never holds up the recording.
"""

import logging
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading

import ofscraper.utils.events as events

log = logging.getLogger("shared")

CHAT_LINES = 3
WAIT = 0.25  # seconds between looks for more to play
ENDED = ("remuxing", "ended", "stopped", "failed")
USUAL_PLACES = (
    "C:/Program Files/VideoLAN/VLC/vlc.exe",
    "C:/Program Files (x86)/VideoLAN/VLC/vlc.exe",
    "/Applications/VLC.app/Contents/MacOS/VLC",
)

_players = {}  # (site, username): the player of the file being recorded


def find_vlc() -> str | None:
    return shutil.which("vlc") or next((place for place in USUAL_PLACES if pathlib.Path(place).is_file()), None)


def start():
    """Show every stream recorded from now on. Doing it again changes nothing."""
    if not find_vlc():
        log.warning("--live-view needs VLC, which wasn't found. Livestreams are recorded without showing them.")
        return
    events.subscribe("live_stream", _on_stream)
    events.subscribe("live_chat", _on_chat)


def _on_stream(site=None, username=None, status=None, part_path=None, **_):
    key = (site, username)
    player = _players.get(key)
    if status == "recording" and part_path and (player is None or player.path != part_path):
        if player:
            player.over.set()
        _players[key] = Player(find_vlc(), part_path, username)
        _players[key].start()
    elif status in ENDED and player:
        _players.pop(key).over.set()


def _on_chat(site=None, username=None, sender=None, content=None, **_):
    if player := _players.get((site, username)):
        player.say(sender, content)


def overlay(lines) -> str:
    """The chat as VLC's text overlay takes it: one line, which it wraps. A % would be read as a code, and one it
    doesn't know makes VLC hang."""
    return " • ".join(" ".join(line.split()) for line in lines).replace("%", "\uff05") or " "


class Player(threading.Thread):
    """One VLC window, playing ``path`` from its start until ``over`` is set and all of it was given."""

    def __init__(self, vlc, path, username):
        super().__init__(daemon=True, name=f"live-view-{username}")
        self.vlc, self.path, self.username = vlc, path, username
        self.over = threading.Event()
        self.lines = []
        self.chat = None

    def say(self, sender, content):
        self.lines = [*self.lines, f"{sender}: {content}"][-CHAT_LINES:]
        self._write_chat()

    def _write_chat(self):
        if self.chat:
            try:
                self.chat.write_text(overlay(self.lines), encoding="utf-8")
            except OSError as e:
                log.debug(f"couldn't show a chat line: {type(e).__name__}")

    def command(self) -> list:
        return [self.vlc, "--no-one-instance", "--play-and-exit", "--no-video-title-show",
                f"--meta-title={self.username} (live)",
                "--sub-source=marq", f"--marq-file={self.chat}", "--marq-refresh=1000", "--marq-position=9", "-"]

    def run(self):
        try:
            with tempfile.TemporaryDirectory(prefix="ofscraper-", ignore_cleanup_errors=True) as folder:
                self.chat = pathlib.Path(folder) / "chat.txt"
                self._write_chat()
                vlc = subprocess.Popen(self.command(), bufsize=0, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=sys.platform != "win32")
                try:
                    with vlc.stdin:
                        self._feed(vlc)
                except OSError:
                    pass  # VLC was closed
                vlc.wait()
        except OSError as e:
            log.warning(f"{self.username}: couldn't show the livestream in VLC: {e.strerror or type(e).__name__}")

    def _feed(self, vlc):
        at = 0
        while vlc.poll() is None:
            over = self.over.is_set()  # before reading, so nothing written until then is missed
            data = self._read(at)
            if data:
                at += vlc.stdin.write(data)  # it may take only part of it
            elif over:
                return
            else:
                self.over.wait(WAIT)

    def _read(self, at) -> bytes:
        """What comes next. The file isn't kept open: Windows couldn't delete it once it's converted to MP4."""
        try:
            with open(self.path, "rb") as file:
                file.seek(at)
                return file.read(1 << 18)
        except FileNotFoundError:
            return b""
