"""--live-watch without --daemon stops cleanly on SIGTERM, which is what `docker stop` and systemd send."""

import os
import pathlib
import signal
import subprocess
import sys

import pytest

import ofscraper.main.open.load  # noqa: F401  (import order, see conftest)
import ofscraper.utils.live.runtime as runtime

REPO = pathlib.Path(__file__).resolve().parents[1]

# its own process: without a handler, the signal ends the one that gets it
WATCH = """
import asyncio, signal
import ofscraper.main.open.load
import ofscraper.utils.live.runtime as runtime
from ofscraper.utils.context.exit import SigtermInterrupt

async def record(watch, stop):
    # the main thread is still starting this one: a signal then can end in a RuntimeError from its lock
    await asyncio.sleep(0.5)
    signal.raise_signal(signal.SIGTERM)
    await stop.wait()
    print("RECORDING CLOSED", flush=True)

before = signal.getsignal(signal.SIGTERM)
try:
    runtime.run_blocking(watch=True, runner=record, menu=MENU)
except SigtermInterrupt:
    print("STOPPED", signal.getsignal(signal.SIGTERM) == before, flush=True)
"""


import pytest


@pytest.mark.slow
def test_sigterm_closes_the_recording_first(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(REPO), "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    for menu in ("False", "True"):  # from the menu it ends the program too
        done = subprocess.run([sys.executable, "-c", WATCH.replace("MENU", menu)], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        assert done.returncode == 0, done.stderr
        assert "RECORDING CLOSED" in done.stdout and "STOPPED True" in done.stdout


def test_the_signal_is_put_back_when_the_thread_cant_start(monkeypatch):
    class Refused:
        def __init__(self, *args):
            pass

        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(runtime, "tui_enabled", lambda: False)
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(RuntimeError):
        runtime.run_blocking(watch=True, thread_cls=Refused)
    assert signal.getsignal(signal.SIGTERM) == before
