"""creator_options: folder and file names for one creator."""

import asyncio
import datetime
import json
import pathlib
from types import SimpleNamespace

import pytest

import ofscraper.classes.placeholder as placeholder
import ofscraper.utils.config.file as config_file
import ofscraper.utils.of_env.of_env as of_env
import ofscraper.utils.paths.common as common_paths
from ofscraper.classes.of.posts import Post

NAME, ID = "test_creator", 123
WHEN = datetime.datetime(2024, 5, 1)


@pytest.fixture
def config(monkeypatch, tmp_path):
    """The config in use, changed in place"""
    config = {
        "file_options": {
            "save_location": str(tmp_path / "downloads"),
            "dir_format": "{model_username}",
            "file_format": "{media_id}.{ext}",
        },
        "advanced_options": {"temp_dir": ""},
    }
    monkeypatch.setattr(config_file, "open_config", lambda *a, **k: json.loads(json.dumps(config)))
    monkeypatch.setattr(placeholder.sites, "current_site", lambda: placeholder.sites.DEFAULT_SITE)
    real = dict(placeholder.settings.get_settings())
    monkeypatch.setattr(
        placeholder.settings, "get_settings", lambda: SimpleNamespace(**{**real, "anon": True})
    )
    monkeypatch.setattr(placeholder.me, "parse_user", lambda *a, **k: ("me", "me"))
    monkeypatch.setattr(placeholder.manager, "Manager", SimpleNamespace(
        current_model_manager=SimpleNamespace(get_model=lambda username: None)))
    monkeypatch.setattr(placeholder.log, "trace", lambda *a, **k: None, raising=False)
    return config


def _media(name=NAME, model_id=ID):
    return Post({"id": 7, "postedAt": "2024-05-01T20:00:00Z", "text": "test", "media": [
        {"id": 101, "type": "photo", "canView": True,
         "files": {"full": {"url": "https://cdn.example.invalid/101.jpg"}}}
    ]}, model_id, name, "Timeline").all_media[0]


def _path(ele):
    async def build():
        return (await placeholder.Placeholders(ele, "jpg").init(create=False)).filepath

    return asyncio.run(build())


@pytest.mark.parametrize("key", [NAME, NAME.upper(), str(ID)])
def test_an_entry_names_only_that_creators_files(config, tmp_path, key):
    config["creator_options"] = {key: {
        "save_location": str(tmp_path / "own"), "dir_format": "{model_username}/{year}",
        "file_format": "{post_id}_{media_id}.{ext}",
    }}
    assert _path(_media()) == tmp_path / "own" / NAME / "2024" / "7_101.jpg"
    assert _path(_media("someone_else", 456)) == tmp_path / "downloads" / "someone_else" / "101.jpg"


def test_an_entry_wins_over_the_type_field_by_field(config, tmp_path):
    config["type_options"] = {"images": {"save_location": str(tmp_path / "images"), "file_format": "type.{ext}"}}
    config["creator_options"] = {NAME: {"file_format": "creator_{media_id}.{ext}", "dir_format": " "}}
    # the folder from the type, the name from the creator, the rest global
    assert _path(_media()) == tmp_path / "images" / NAME / "creator_101.jpg"


def test_an_entry_under_the_id_wins_over_the_username(config):
    config["creator_options"] = {
        NAME: {"dir_format": "by_name", "file_format": "name.{ext}"}, str(ID): {"dir_format": "by_id"},
    }
    assert placeholder.media_templates((), creator=(ID, NAME))[1:] == ("by_id", "name.{ext}")
    # after a rename, only the id still matches
    assert placeholder.media_templates((), creator=(ID, "new_name"))[1] == "by_id"


def test_a_missing_id_or_name_matches_nothing(config):
    config["creator_options"] = {"": {"dir_format": "x"}, "None": {"dir_format": "y"}}
    assert placeholder.creator_settings((None, "")) == {}


def test_a_recording_takes_only_the_save_location(config, tmp_path):
    config["live_options"] = {"save_location": str(tmp_path / "live")}
    config["creator_options"] = {NAME: {
        "save_location": str(tmp_path / "own"), "dir_format": "{post_id}", "file_format": "{media_id}.{ext}",
    }}

    def recording(name, model_id):
        return placeholder.live_recording_path(
            tmp_path, name, WHEN, site_name="OnlyFans", ext="mkv", model_id=model_id)

    stamp = "20240501_000000_live.mkv"
    assert recording(NAME, ID) == (
        tmp_path / "own" / "OnlyFans" / NAME / "Livestreams" / f"{NAME}_{stamp}")
    assert recording("other", 456) == (
        tmp_path / "live" / "OnlyFans" / "other" / "Livestreams" / f"other_{stamp}")


def test_every_save_folder_is_known(config, tmp_path):
    """What the free-space limit, folder dates and rename_to_format go by"""
    config["type_options"] = {"videos": {"save_location": str(tmp_path / "videos")}}
    config["creator_options"] = {"a.b": {"save_location": str(tmp_path / "own")}, NAME: {"dir_format": "x"}}
    assert placeholder.media_roots() == [
        tmp_path / "downloads", tmp_path / "videos", tmp_path / "own",
    ]
    assert common_paths.get_save_locations()["creator_options.a.b.save_location"] == str(tmp_path / "own")


def test_the_free_space_check_uses_the_creators_disk(config, tmp_path):
    import ofscraper.utils.system.free as free

    config["creator_options"] = {str(ID): {"save_location": str(tmp_path / "own")}}
    keys = ("Timeline", "Posts", "Images")
    assert free.save_folder(keys, placeholder.creator_keys(_media())) == tmp_path / "own"
    assert free.save_folder(keys, placeholder.creator_keys(_media("someone_else", 456))) is None


def test_the_startup_checks_cover_an_entry(config):
    from ofscraper.commands.scraper.utils import prepare
    from ofscraper.utils.config import naming_check

    assert prepare.check_uniquename()
    config["creator_options"] = {NAME: {"file_format": "{nope}.{ext}", "dir_format": "E:/x"}}
    lines = naming_check.problems()
    assert any(line.startswith(f'creator_options.{NAME}.file_format "{{nope}}.{{ext}}" has an unknown') for line in lines)
    assert any(f"Set creator_options.{NAME}.save_location" in line for line in lines)
    assert not prepare.check_uniquename()


def test_the_check_table_opens_the_creators_folder(config, tmp_path):
    from ofscraper.classes.table.utils import open_folder

    config["creator_options"] = {str(ID): {"save_location": str(tmp_path / "own")}}
    ele = _media()
    row = {"username": NAME, "type_keys": placeholder.media_type_keys(ele),
           "creator_keys": placeholder.creator_keys(ele)}
    assert open_folder.row_target(row).path == pathlib.Path(tmp_path / "own" / NAME)


def test_the_saving_files_line_shows_the_creators_path(config, tmp_path):
    import ofscraper.commands.scraper.actions.download.download as download

    config["type_options"] = {"videos": {"dir_format": "videos"}}
    config["creator_options"] = {NAME: {"dir_format": "own/{model_username}"}}
    shown = download.save_path_str(NAME, ID)
    assert str(pathlib.Path("own", NAME)) in shown
    # the creator's folder wins over the type's, so the type changes nothing
    assert "type_options" not in shown
    assert "videos: as type_options sets" in download.save_path_str("other", 456)


def test_rewriting_the_config_keeps_entries_and_names_what_it_drops(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(common_paths, "get_config_path", lambda: path)
    monkeypatch.setattr(config_file, "_notes", [])
    monkeypatch.setattr(config_file, "log_notes", lambda: None)
    kept = {"a.b": {"dir_format": "x"}, "123": {"save_location": "E:/own"}}
    with of_env.builtin_defaults():
        config = config_file.schema.get_current_config_schema(config=False)
    config["creator_options"] = {**kept, "c.d": "x", "e": {"dir_format": 5, "dirformat": "y"}}
    config_file.auto_update_config(json.loads(json.dumps(config)))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["creator_options"] == {**kept, "e": {}}
    notes = [note for note in config_file._notes if "creator_options" in note]
    assert len(notes) == 3
    assert '"creator_options.c.d" should hold settings' in notes[0]
    assert '"creator_options.e.dir_format" should be text but holds a number' in notes[1]
    assert '"creator_options.e.dirformat" isn\'t read' in notes[2]


@pytest.mark.parametrize("section, name", [("creator_options", NAME), ("type_options", "images")])
def test_a_save_location_may_use_the_home_folder_and_placeholders(config, tmp_path, monkeypatch, section, name):
    """As file_options.save_location may: these were folders really called "~" and "{save_location}"."""
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(tmp_path / "home"))
    config[section] = {name: {"save_location": "~/own"}}
    assert _path(_media()) == tmp_path / "home" / "own" / NAME / "101.jpg"
    assert tmp_path / "home" / "own" in placeholder.media_roots()
    config[section] = {name: {"save_location": "{save_location}/own"}}
    assert _path(_media()) == tmp_path / "downloads" / "own" / NAME / "101.jpg"


def test_a_creators_recordings_may_use_the_home_folder_too(config, tmp_path, monkeypatch):
    for variable in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(variable, str(tmp_path / "home"))
    config["creator_options"] = {NAME: {"save_location": "~/own"}}
    path = placeholder.live_recording_path(None, NAME, WHEN, site_name="OnlyFans", ext="mkv", model_id=ID)
    assert path.is_relative_to(tmp_path / "home" / "own")
