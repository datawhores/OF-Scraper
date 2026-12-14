"""The shared console writes in full to a terminal left in non-blocking mode.

On Linux the app runs on uvloop. A prompt watches the terminal with
add_reader, which under uvloop (libuv) switches it to non-blocking mode and
leaves it there after the prompt closes. A terminal's stdin and stdout share
that mode, so the next large redraw that doesn't fit the terminal's buffer
raised BlockingIOError ("write could not complete without blocking") and
failed the download, then every menu action after it.
"""

import asyncio
import os
import sys
import threading
import time

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.console as console_

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX terminals")

ROW = "progress row " + "#" * 150


@pytest.fixture
def terminal():
    """A pseudo-terminal: the app's end, and a reader that falls behind for a
    moment before it catches up, as a busy terminal does."""
    import pty

    reader, app_end = pty.openpty()
    drained = []

    def drain():
        time.sleep(0.5)
        os.set_blocking(reader, False)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                chunk = os.read(reader, 65536)
            except BlockingIOError:
                time.sleep(0.005)
                continue
            except OSError:
                break  # the app's end was closed (Linux)
            if not chunk:
                break  # the app's end was closed (macOS and BSD)
            drained.append(len(chunk))

    thread = threading.Thread(target=drain, daemon=True)
    thread.start()
    file = os.fdopen(app_end, "w", encoding="utf-8", closefd=True)
    yield file, drained
    file.close()
    thread.join(timeout=20)
    os.close(reader)


def _all_read(drained):
    """Every row reached the terminal (the pty ends each line in two characters)."""
    deadline = time.monotonic() + 10
    while sum(drained) < 3000 * (len(ROW) + 2) and time.monotonic() < deadline:
        time.sleep(0.01)
    return sum(drained) >= 3000 * (len(ROW) + 2)


def _redraw(file):
    console = console_.SharedConsole(
        theme=console_.theme, file=file, force_terminal=True, width=200
    )
    console.quiet = False
    with console:
        for _ in range(3000):
            console.print(ROW)
    return console


def test_a_large_redraw_waits_for_a_non_blocking_terminal(terminal):
    file, drained = terminal
    os.set_blocking(file.fileno(), False)

    _redraw(file)

    file.flush()
    assert _all_read(drained)
    # the caller's mode is put back after each write
    assert os.get_blocking(file.fileno()) is False


def test_a_redraw_after_a_prompt_under_uvloop_is_written(terminal):
    uvloop = pytest.importorskip("uvloop")
    file, drained = terminal
    fd = file.fileno()
    loop = uvloop.new_event_loop()

    async def prompt():
        # what prompt_toolkit does while a question is open
        loop.add_reader(fd, lambda: None)
        await asyncio.sleep(0.01)
        loop.remove_reader(fd)

    try:
        loop.run_until_complete(prompt())
    finally:
        loop.close()
    assert os.get_blocking(fd) is False  # uvloop left it non-blocking

    _redraw(file)

    file.flush()
    assert _all_read(drained)


def test_one_writer_finishing_leaves_the_mode_to_another_still_writing(terminal):
    file, _ = terminal
    fd = file.fileno()
    os.set_blocking(fd, False)

    first = console_.blocking_writes(file)
    second = console_.blocking_writes(file)  # the other console, another thread
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert os.get_blocking(fd) is True  # the second is still writing
    second.__exit__(None, None, None)
    assert os.get_blocking(fd) is False


def test_a_file_that_is_not_a_terminal_is_written_as_is():
    import io

    stream = io.StringIO()
    console = console_.BlockingWriteConsole(file=stream, width=40)
    console.print("a row")
    assert stream.getvalue() == "a row\n"
    assert console_._writers == {}
