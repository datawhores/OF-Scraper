"""config.json disappearing while the program runs doesn't put the default settings in its place."""

import asyncio
import json

import pytest

import ofscraper.main.open.load  # noqa: F401
import ofscraper.utils.config.data as data
import ofscraper.utils.config.file as config_file
import ofscraper.utils.paths.common as common_paths
from ofscraper.sites.onlyfans import download_new


@pytest.fixture
def path(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(common_paths, "get_config_path", lambda: path)
    return path


def test_the_last_settings_stay_in_use_until_the_file_is_back(path, caplog):
    path.write_text(json.dumps({"live_options": {"dir_format": "mine"}}), encoding="utf-8")
    assert data.get_live_dirformat() == "mine"
    path.unlink()
    for _ in range(2):
        assert data.get_live_dirformat() == "mine"
    assert not path.exists()
    assert caplog.text.count("config.json is missing") == 1
    path.write_text(json.dumps({"live_options": {"dir_format": "new"}}), encoding="utf-8")
    assert data.get_live_dirformat() == "new"


def test_a_first_start_still_makes_the_file(path):
    config_file.open_config()
    assert path.exists()


def test_new_posts_are_downloaded_once_the_file_is_back(path, monkeypatch, caplog):
    monkeypatch.setattr(download_new, "CONFIG_WAIT", 0.01, raising=False)
    monkeypatch.setattr(download_new, "scan_command", lambda *a, **k: "scan")
    made = []

    async def scan(command):
        made.append(command)
        return 0

    async def go():
        arrivals = download_new.Arrivals(None, {"101": "wanted"}, scan)
        arrivals.add("wanted", download_new.TIMELINE)
        worker = asyncio.create_task(arrivals.scans())
        await asyncio.sleep(0.1)
        assert made == []
        path.write_text("{}", encoding="utf-8")
        async with asyncio.timeout(10):
            while not made:
                await asyncio.sleep(0.01)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(go())
    assert caplog.text.count("config.json is missing") == 1
