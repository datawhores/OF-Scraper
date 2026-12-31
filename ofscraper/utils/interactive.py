import contextlib
import sys
import threading


class NoConsoleError(Exception):
    """A prompt was needed, but there's no interactive console to show it on."""


# how many blocks of app code are running while a TUI screen owns the terminal
_tui_blocks = 0
_tui_lock = threading.Lock()


@contextlib.contextmanager
def tui_owns_terminal():
    """No prompt is asked inside this block: a TUI screen owns the terminal.

    A prompt there would read the keys the screen is waiting for, so it is
    refused like one with no console, and the caller's no-console path runs.
    """
    global _tui_blocks
    with _tui_lock:
        _tui_blocks += 1
    try:
        yield
    finally:
        with _tui_lock:
            _tui_blocks -= 1


def tui_active() -> bool:
    """Whether a TUI screen currently owns the terminal."""
    return bool(_tui_blocks)


def is_interactive():
    """
    Whether someone can answer a prompt: stdin is a terminal, and on Windows
    stdout is too. Never while a TUI screen owns the terminal.

    Not when the run is scheduled or another program started it. On Windows,
    prompt_toolkit also needs a console on stdout (it raised
    NoConsoleScreenBufferError when output was redirected). On Linux and macOS
    it falls back to plain text, so `| tee` and `> file` still work.
    """
    if _tui_blocks:
        return False
    streams = (sys.stdin, sys.stdout) if sys.platform == "win32" else (sys.stdin,)
    for stream in streams:
        try:
            if stream is None or not stream.isatty():
                return False
        except (AttributeError, ValueError):  # no isatty, or a closed stream
            return False
    return True


def require_console(question):
    """Raise NoConsoleError, naming the question, when no one can answer it."""
    if not is_interactive():
        raise NoConsoleError(
            f"The run needs an answer to {question!r}, but there's no interactive "
            "console to ask it on. Run it in a terminal, or pass the options that "
            "answer it on the command line."
        )
