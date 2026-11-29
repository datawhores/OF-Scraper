"""A setting a test sets with monkeypatch doesn't stay in of_env's cache for
the next test in the worker (see _restore_config_cache in conftest.py).

The check needs two tests run one after the other in the same process, so it
runs config_cache_isolation_steps.py in its own pytest, without xdist.
"""

import pathlib
import subprocess
import sys

import pytest

STEPS = pathlib.Path(__file__).with_name("config_cache_isolation_steps.py")


@pytest.mark.slow
def test_a_url_set_in_one_test_does_not_reach_the_next(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:xdist",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-q",
            str(STEPS),
        ],
        cwd=STEPS.parent.parent,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout
