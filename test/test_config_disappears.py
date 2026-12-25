"""config.json disappearing while the program runs is made again, and not with the default settings."""

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

import ofscraper.commands.scraper.multi_profile as multi_profile
import ofscraper.main.open.load  # noqa: F401
import ofscraper.utils.config.data as data
import ofscraper.utils.config.file as config_file
import ofscraper.utils.paths.common as common_paths
from ofscraper.sites.onlyfans import download_new, watch_list


@pytest.fixture
def path(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(common_paths, "get_config_path", lambda: path)
    return path


def write(path, name):
    path.write_text(json.dumps({"live_options": {"dir_format": name, "download_new": [name]}}), encoding="utf-8")


def test_it_is_made_again_as_it_was(path, monkeypatch, caplog):
    write(path, "mine")
    text = path.read_bytes()
    assert data.get_live_dirformat() == "mine"
    path.unlink()
    assert data.get_live_dirformat() == "mine"
    assert not path.exists()  # an editor may be about to write it
    monkeypatch.setattr(config_file, "MAKE_AGAIN_AFTER", 0)
    assert data.get_live_dirformat() == "mine"
    assert path.read_bytes() == text
    assert caplog.text.count("config.json was missing") == 1


def test_one_that_came_back_is_left_alone(path, monkeypatch):
    write(path, "mine")
    data.get_live_dirformat()
    path.unlink()
    data.get_live_dirformat()
    write(path, "new")
    monkeypatch.setattr(config_file, "MAKE_AGAIN_AFTER", 0)
    assert data.get_live_dirformat() == "new"
    # also when it comes back just before it would be made again
    path.unlink()
    make = os.open

    def saved_first(*args, **kwargs):
        monkeypatch.setattr(config_file.os, "open", make)
        write(path, "newer")
        return make(*args, **kwargs)

    monkeypatch.setattr(config_file.os, "open", saved_first)
    assert config_file.keep_file()
    assert data.get_live_dirformat() == "newer"


def test_without_its_folder_the_last_settings_stay_in_use(monkeypatch, tmp_path, caplog):
    path = tmp_path / "drive" / "config.json"
    path.parent.mkdir()
    monkeypatch.setattr(common_paths, "get_config_path", lambda: path)
    monkeypatch.setattr(config_file, "MAKE_AGAIN_AFTER", 0)
    write(path, "mine")
    data.get_live_dirformat()
    path.unlink()
    path.parent.rmdir()
    assert [data.get_live_dirformat() for _ in range(2)] == ["mine", "mine"]
    assert not path.parent.exists()
    assert caplog.text.count("couldn't be made again") == 1


def test_the_watcher_makes_it_again_with_the_newest_lists(path, monkeypatch):
    write(path, "first")
    wanted = watch_list.WatchList([], data.get_live_download_new, "{} wasn't found")
    assert wanted.names() == ["first"]
    write(path, "second")
    assert wanted.names() == ["second"]
    path.unlink()
    monkeypatch.setattr(config_file, "MAKE_AGAIN_AFTER", 0)
    assert wanted.names() == ["second"]
    assert "second" in path.read_text(encoding="utf-8")
    assert wanted.names() == ["second"]


def test_a_daemon_makes_it_again_before_the_next_profile(path, monkeypatch):
    monkeypatch.setattr(config_file, "MAKE_AGAIN_AFTER", 0.1)
    monkeypatch.setattr(multi_profile, "_write_daemon_status", lambda *a, **k: None)
    write(path, "mine")
    there = []

    def popen(*args, **kwargs):
        there.append(path.exists())
        path.unlink()
        return SimpleNamespace(wait=lambda timeout: 0)

    multi_profile.run_profiles_pass(["a", "b"], raw_argv=[], popen=popen)
    assert there == [True, True]


def test_a_first_start_still_makes_the_file(path):
    config_file.open_config()
    assert path.exists()


def test_new_posts_are_downloaded_once_the_file_is_back(path, monkeypatch):
    monkeypatch.setattr(download_new, "CONFIG_WAIT", 0.01)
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


def test_half_a_file_is_not_left_behind(path, monkeypatch, caplog):
    write(path, "mine")
    text = path.read_bytes()
    data.get_live_dirformat()
    path.unlink()
    data.get_live_dirformat()
    monkeypatch.setattr(config_file, "MAKE_AGAIN_AFTER", 0)
    real = os.fdopen

    def full_disk(fd, *args, **kwargs):
        stream = real(fd, *args, **kwargs)
        write_all = stream.write

        def half(text):
            write_all(text[: len(text) // 2])
            raise OSError(28, "No space left on device")

        stream.write = half
        return stream

    monkeypatch.setattr(config_file.os, "fdopen", full_disk)
    assert not config_file.keep_file()
    assert not path.exists()
    assert "couldn't be made again" in caplog.text
    monkeypatch.setattr(config_file.os, "fdopen", real)
    assert config_file.keep_file()
    assert path.read_bytes() == text
