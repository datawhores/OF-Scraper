import contextlib
import os
import sys
import threading

from rich.console import Console
from rich.theme import Theme

from ofscraper.utils.args.accessors.output import low_output


def replace_unencodable_output(streams=None):
    """
    Model names and post text can contain emoji. On a stdout/stderr that is not
    UTF-8 (e.g. cp1252 on Windows when output is redirected, or in the bundled
    exe), printing them raised UnicodeEncodeError and aborted the run. Print a
    replacement character instead.
    """
    for stream in streams or (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding in {"utf8", "utf16", "utf32"}:
            continue
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass  # not a TextIOWrapper (e.g. replaced by a test runner)


replace_unencodable_output()

theme = Theme(
    {
        "logging.level.error": "green",
        "logging.level.warning": "green",
        "logging.level.debug": "yellow",
        "logging.level.info": "white",
        "logging.level.traceback": "red",
    }
)

# fd -> [writers, the mode before the first of them]: both consoles write to
# the same terminal from different threads, so the mode is put back only
# when the last writer is done, never under one still writing
_writers = {}
_writers_lock = threading.Lock()


@contextlib.contextmanager
def blocking_writes(file):
    """Make `file` blocking while it's written to, then put its mode back.

    On Linux the app runs on uvloop, and a prompt's add_reader on the
    terminal leaves it in non-blocking mode after the prompt closes (libuv
    switches the descriptor and doesn't switch it back). A terminal's stdin
    and stdout share that mode, so a redraw too large for the terminal's
    buffer raised BlockingIOError. prompt_toolkit guards its own writes the
    same way.
    """
    if sys.platform == "win32":
        yield
        return
    try:
        fd = file.fileno()
        with _writers_lock:
            if fd in _writers:
                _writers[fd][0] += 1
            else:
                blocking = os.get_blocking(fd)
                if not blocking:
                    os.set_blocking(fd, True)
                _writers[fd] = [1, blocking]
    except (AttributeError, OSError, ValueError):
        # not a real file (a test's StringIO), or already closed
        yield
        return
    try:
        yield
    finally:
        with _writers_lock:
            entry = _writers[fd]
            entry[0] -= 1
            if not entry[0]:
                del _writers[fd]
                if not entry[1]:
                    with contextlib.suppress(OSError):
                        os.set_blocking(fd, False)


class BlockingWriteConsole(Console):
    """A Console whose writes wait for a terminal left in non-blocking mode."""

    def _write_buffer(self):
        with blocking_writes(self.file):
            super()._write_buffer()


class SharedConsole(BlockingWriteConsole):
    """
    The shared console is quiet when the output options ask for low output.
    Those options come from the command line, which must not be parsed when
    the package is imported (a program importing ofscraper has its own
    arguments), so they're read when the console is used, not when it's made.
    Assigning ``quiet`` overrides the options from then on.
    """

    _quiet_override = None

    @property
    def quiet(self):
        if self._quiet_override is not None:
            return self._quiet_override
        return low_output() is True

    @quiet.setter
    def quiet(self, value):
        self._quiet_override = value


shared_console = None

other_console = None


def get_console():
    if not low_output():
        return get_shared_console()
    return get_other_console()


def get_shared_console():
    global shared_console
    if not shared_console:
        shared_console = SharedConsole(theme=theme, quiet=None, markup=True)

    return shared_console


def get_other_console():
    global other_console
    if not other_console:
        other_console = BlockingWriteConsole(theme=theme, markup=True)
    return other_console


def update_shared(console_):
    global shared_console
    shared_console = console_
