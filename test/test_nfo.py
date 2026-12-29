"""--nfo writes an .nfo file next to each downloaded video, from the
creator's database, so Jellyfin, Kodi and Emby show the post's caption, date
and creator (cloakedkeys/OF-Scraper-Community#962).

Each test builds a real SQLite database with the app's own create and
migration code.
"""

import asyncio
import contextlib
import pathlib
import sqlite3
import xml.etree.ElementTree as ET

import pytest

import ofscraper.__main__  # noqa: F401  (import order: avoids a circular import)
import ofscraper.commands.scraper.actions.download.utils.nfo as nfo
import ofscraper.db.operations as operations
import ofscraper.utils.dry_run as dry_run
import ofscraper.utils.settings as settings
from ofscraper.db.transition import modify_tables

ONE = 111
DATE = "2024-01-03T03:04:05+00:00"


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "user_data.db"

    async def make():
        await operations.create_tables(db_path=path)
        await modify_tables(db_path=path, new_db=True)

    asyncio.run(make())
    return path


def add_post(db, post_id, text, table="posts", date=DATE):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute(
            f"INSERT INTO {table} (post_id, text, created_at, model_id) VALUES (?, ?, ?, ?)",
            (post_id, text, date, ONE),
        )
        conn.commit()


def add_media(db, media_id, post_id, file, media_type="Videos", downloaded=True):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT INTO medias (media_id, post_id, model_id, directory, filename,"
            " media_type, downloaded, api_type, posted_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'Timeline', ?)",
            (
                media_id,
                post_id,
                ONE,
                str(file.parent),
                file.name,
                media_type,
                downloaded,
                DATE,
            ),
        )
        conn.commit()


def saved(tmp_path, name):
    path = tmp_path / "a_creator" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"x")
    return path


def read(path):
    root = ET.parse(path.with_suffix(".nfo")).getroot()
    return root.tag, {child.tag: child.text for child in root}


def write(db):
    return nfo.write_nfo("a_creator", ONE, db_path=db)


def test_a_downloaded_video_gets_its_caption_date_and_creator(db, tmp_path):
    video = saved(tmp_path, "clip.mp4")
    add_post(db, 10, "Q&amp;A: <b>what?</b><br>Tom &amp; Jerry &lt;3")
    add_media(db, 1, 10, video)

    assert write(db) == 1
    assert read(video) == (
        "movie",
        {
            "title": "Q&A: what? Tom & Jerry <3",
            "plot": "Q&A: what?\nTom & Jerry <3",
            "premiered": "2024-01-03",
            "studio": "a_creator",
            "tag": "a_creator",
        },
    )


def test_a_message_video_gets_the_message_text(db, tmp_path):
    video = saved(tmp_path, "msg.mp4")
    add_post(db, 20, "from a message", table="messages")
    add_media(db, 2, 20, video)

    write(db)
    assert read(video)[1]["plot"] == "from a message"


def test_a_long_caption_is_cut_for_the_title_only(db, tmp_path):
    video = saved(tmp_path, "long.mp4")
    add_post(db, 10, "word " * 40)
    add_media(db, 1, 10, video)

    write(db)
    fields = read(video)[1]
    assert len(fields["title"]) <= nfo.MAX_TITLE
    assert fields["plot"] == ("word " * 40).strip()


def test_a_video_without_a_caption_is_titled_by_its_file_name(db, tmp_path):
    video = saved(tmp_path, "2024-01-03 clip.mp4")
    add_post(db, 10, "")
    add_media(db, 1, 10, video)

    write(db)
    fields = read(video)[1]
    assert fields["title"] == "2024-01-03 clip"
    assert "plot" not in fields


def test_only_downloaded_videos_still_on_disk_get_one(db, tmp_path):
    add_post(db, 10, "caption")
    photo = saved(tmp_path, "photo.jpg")
    add_media(db, 1, 10, photo, media_type="Images")
    pending = saved(tmp_path, "pending.mp4")
    add_media(db, 2, 10, pending, downloaded=False)
    add_media(db, 3, 10, tmp_path / "a_creator" / "deleted.mp4")

    assert write(db) == 0
    assert list((tmp_path / "a_creator").glob("*.nfo")) == []


def test_an_nfo_already_there_is_kept(db, tmp_path):
    video = saved(tmp_path, "clip.mp4")
    video.with_suffix(".nfo").write_text("edited in my media app", encoding="utf-8")
    add_post(db, 10, "caption")
    add_media(db, 1, 10, video)

    assert write(db) == 0
    assert (
        video.with_suffix(".nfo").read_text(encoding="utf-8")
        == "edited in my media app"
    )


def test_a_dry_run_writes_nothing(db, tmp_path, monkeypatch):
    monkeypatch.setattr(dry_run, "active", lambda: True)
    video = saved(tmp_path, "clip.mp4")
    add_post(db, 10, "caption")
    add_media(db, 1, 10, video)

    assert write(db) == 0
    assert not video.with_suffix(".nfo").exists()


def test_a_database_that_cant_be_read_does_not_stop_the_run(tmp_path):
    assert (
        nfo.write_nfo("a_creator", ONE, db_path=tmp_path / "missing" / "user_data.db")
        == 0
    )


# left out, None: download_options.nfo decides
@pytest.mark.parametrize(
    "argv, expected, setting", [([], None, False), (["--nfo"], True, True), (["--no-nfo"], False, False)]
)
def test_the_nfo_option_sets_the_setting(argv, expected, setting, monkeypatch):
    import ofscraper.utils.args.parse.arguments.post_content as post_content
    import cloup as click

    @click.command()
    @post_content.nfo_option
    def command(nfo):
        return nfo

    assert command.main(argv, standalone_mode=False) is expected
    args = settings.get_args(copy=True)
    args.nfo = expected
    monkeypatch.setattr(settings, "get_args", lambda copy=False: args)
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda: args)
    assert settings.merged_settings().nfo is setting


# ---------------------------------------------------------------- after a creator's downloads


@pytest.fixture
def after_downloads(monkeypatch):
    """download_process with nothing to download; returns the write_nfo calls"""
    import ofscraper.commands.scraper.actions.download.download as download
    from ofscraper.commands.scraper.actions.download import stop

    calls = []
    monkeypatch.setattr(nfo, "write_nfo", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(download, "remove_downloads_with_hashes", lambda *a: [])
    monkeypatch.setattr(dry_run, "active", lambda: False)
    monkeypatch.setattr(stop.requested, "is_set", lambda: False)

    async def nothing_to_download(username, model_id, medialist, posts):
        return (0, 0, 0, 0, 0)

    monkeypatch.setattr(download, "process_dicts", nothing_to_download)

    def run(on):
        merged = settings.merged_settings()
        merged.nfo = on
        monkeypatch.setattr(settings, "get_settings", lambda: merged)

        async def go():
            return await download.download_process("a_creator", ONE, [], [])

        asyncio.run(go())
        return calls

    return run


def test_with_nfo_a_creators_downloads_end_with_the_nfo_files(after_downloads):
    assert after_downloads(True) == [("a_creator", ONE)]


def test_without_nfo_none_are_written(after_downloads):
    assert after_downloads(False) == []


# ---------------------------------------------------------------- review fixes


def test_control_characters_are_left_out_so_the_file_parses(db, tmp_path):
    video = saved(tmp_path, "clip.mp4")
    add_post(db, 10, "line\x0bbreak &#11;and\x01 more")
    add_media(db, 1, 10, video)

    write(db)
    assert read(video)[1]["plot"] == "linebreak and more"


def test_a_date_that_cant_be_read_leaves_out_premiered_only(db, tmp_path):
    video = saved(tmp_path, "clip.mp4")
    add_post(db, 10, "caption", date="not a date")
    add_media(db, 1, 10, video)
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE medias SET posted_at = 'not a date'")
        conn.commit()

    assert write(db) == 1
    fields = read(video)[1]
    assert fields["plot"] == "caption" and "premiered" not in fields


def test_one_file_that_fails_does_not_stop_the_others(db, tmp_path, monkeypatch):
    first, second = saved(tmp_path, "a.mp4"), saved(tmp_path, "b.mp4")
    add_post(db, 10, "caption")
    add_media(db, 1, 10, first)
    add_media(db, 2, 10, second)
    real = nfo._write

    def fail_first(path, *a):
        if path.name == "a.mp4":
            raise RuntimeError("boom")
        return real(path, *a)

    monkeypatch.setattr(nfo, "_write", fail_first)
    assert write(db) == 1
    assert second.with_suffix(".nfo").exists()


def test_a_write_that_fails_leaves_no_file_behind(db, tmp_path, monkeypatch):
    video = saved(tmp_path, "clip.mp4")
    add_post(db, 10, "caption")
    add_media(db, 1, 10, video)

    def disk_full(self, file, *a, **k):
        pathlib.Path(file).write_text("<?xml")  # cut off part way
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(nfo.ET.ElementTree, "write", disk_full)
    assert write(db) == 0
    assert list(video.parent.iterdir()) == [video]


def test_paragraphs_keep_a_line_break_between_them(db, tmp_path):
    video = saved(tmp_path, "clip.mp4")
    add_post(db, 10, "<p>First</p><p>Second</p><div>Third</div>")
    add_media(db, 1, 10, video)

    write(db)
    assert read(video)[1]["plot"] == "First\nSecond\nThird"


def test_a_fansly_caption_is_plain_text(db, tmp_path, monkeypatch):
    import ofscraper.sites as sites

    monkeypatch.setattr(sites, "is_fansly", lambda: True)
    video = saved(tmp_path, "clip.mp4")
    add_post(db, 10, "<3 you > Tom &amp; Jerry")
    add_media(db, 1, 10, video)

    write(db)
    assert read(video)[1]["plot"] == "<3 you > Tom &amp; Jerry"


def test_a_stopped_run_writes_none(after_downloads, monkeypatch):
    from ofscraper.commands.scraper.actions.download import stop

    monkeypatch.setattr(stop.requested, "is_set", lambda: True)
    assert after_downloads(True) == []


def test_manual_takes_nfo(monkeypatch):
    import sys

    import ofscraper.utils.args.main as args_main

    monkeypatch.setattr(sys, "argv", ["ofscraper", "manual", "-u", "1", "--nfo"])
    # parsed only: saved, they'd be every later test's arguments
    monkeypatch.setattr(args_main.write_args, "setArgs", lambda args: None)
    assert args_main.parse_args().nfo is True


# download_options.nfo: the same as --nfo on every run


def _merged_nfo(monkeypatch, argv, config_value):
    from ofscraper.utils.args.main import AutoDotDict
    from ofscraper.utils.args.parse.commands.main import program

    params, _ = program.main(args=argv, standalone_mode=False, prog_name="OF-Scraper")
    args = AutoDotDict(params)
    args.command = "OF-Scraper"
    monkeypatch.setattr(settings.read_args, "retriveArgs", lambda *a, **k: args)
    monkeypatch.setattr(settings.config_data, "get_nfo", lambda *a, **k: config_value)
    return settings.merged_settings().nfo


@pytest.mark.parametrize(
    "argv, config_value, expected",
    [
        ([], False, False),
        ([], True, True),
        # a config.json edited by hand may hold the text
        ([], "true", True),
        ([], "false", False),
        (["--nfo"], False, True),
        (["--nfo"], True, True),
        # --no-nfo turns it off for one run, whatever config.json says
        (["--no-nfo"], True, False),
        (["--no-nfo"], "true", False),
    ],
)
def test_download_options_nfo_turns_it_on_for_every_run(
    monkeypatch, argv, config_value, expected
):
    assert _merged_nfo(monkeypatch, argv, config_value) is expected


def test_nfo_is_off_by_default():
    import ofscraper.utils.config.data as config_data
    import ofscraper.utils.of_env.of_env as of_env

    with of_env.builtin_defaults():
        assert config_data.get_nfo(config={}) is False


def test_ofsc_nfo_turns_it_on_without_a_config_entry(monkeypatch):
    import ofscraper.utils.config.data as config_data
    import ofscraper.utils.of_env.of_env as of_env

    with of_env.builtin_defaults():
        real_getattr = of_env.getattr
        monkeypatch.setattr(
            of_env,
            "getattr",
            lambda key, *a, **k: True if key == "NFO" else real_getattr(key, *a, **k),
        )
        assert config_data.get_nfo(config={}) is True


@pytest.mark.parametrize(
    "config, expected",
    [
        ({"download_options": {"nfo": True}}, True),
        # the config menu saves its answers flat
        ({"nfo": True}, True),
        ({"download_options": {"nfo": False}}, False),
    ],
)
def test_the_setting_is_read_from_config_json(config, expected):
    import ofscraper.utils.config.data as config_data

    assert config_data.get_nfo(config=config) is expected


def test_the_config_menu_offers_it(monkeypatch):
    import ofscraper.prompts.prompt_groups.config as config_prompts

    asked = []
    monkeypatch.setattr(config_prompts.size_prompt, "ask_size", lambda *_a, **_k: 0)
    monkeypatch.setattr(config_prompts, "_video_seconds", lambda *_a, **_k: 0)

    def fake_batch(*questions, **_kwargs):
        asked.extend(questions)
        return {q["name"]: q["default"] for q in questions}

    monkeypatch.setattr(config_prompts.promptClasses, "batchConverter", fake_batch)
    monkeypatch.setattr(config_prompts, "_apply_config_updates", lambda updates: updates)

    updates = config_prompts.download_config()
    nfo_prompt = next((q for q in asked if q.get("name") == "nfo"), None)
    assert nfo_prompt is not None
    assert "nfo" in updates
