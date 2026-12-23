"""--live-watch without --daemon stops cleanly on SIGTERM, which is what `docker stop` and systemd send."""

import os
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]

# its own process: without a handler, the signal ends the one that gets it
WATCH = """
import asyncio, signal
import ofscraper.main.open.load
import ofscraper.utils.live.runtime as runtime
from ofscraper.utils.context.exit import SigtermInterrupt

async def record(watch, stop):
    signal.raise_signal(signal.SIGTERM)
    await stop.wait()
    print("RECORDING CLOSED", flush=True)

before = signal.getsignal(signal.SIGTERM)
try:
    runtime.run_blocking(watch=True, runner=record, menu=MENU)
except SigtermInterrupt:
    print("STOPPED", signal.getsignal(signal.SIGTERM) == before, flush=True)
"""


def test_sigterm_closes_the_recording_first(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(REPO), "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    for menu in ("False", "True"):  # from the menu it ends the program too
        done = subprocess.run([sys.executable, "-c", WATCH.replace("MENU", menu)], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        assert done.returncode == 0, done.stderr
        assert "RECORDING CLOSED" in done.stdout and "STOPPED True" in done.stdout
