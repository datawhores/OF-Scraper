"""These modules import on their own, in a fresh interpreter.

Each one was part of an import cycle that only worked when something else
had been imported first: Media and Post through naming_script, the commands
through managers/manager, BareSession through utils/logs/logs and the shared
console through utils/config/file.
"""

import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "module",
    [
        "ofscraper.classes.of.media",
        "ofscraper.classes.of.posts",
        "ofscraper.scripts.naming_script",
        "ofscraper.managers.manager",
        "ofscraper.utils.console",
        "ofscraper.utils.logs.logs",
        "ofscraper.utils.live.updater",
        "ofscraper.db.operations_.wrapper",
        "ofscraper.commands.scraper.actions.download.managers.downloadmanager",
    ],
)
def test_module_imports_cold(module):
    code = f"import sys; sys.path.insert(0, {str(ROOT)!r}); import {module}"
    result = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=ROOT
    )
    assert result.returncode == 0, result.stderr[-2000:]
