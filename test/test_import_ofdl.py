"""import_ofdl: OF-DL's download history into the scraper's databases.

The tables below are the ones OF-DL makes, with made-up creators and ids.
"""

import json
import sqlite3
from contextlib import closing

import pytest

import ofscraper.commands.import_ofdl as tool

ALICE, BOB = 101, 202
TEXT = "id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL, text VARCHAR, price INTEGER, paid INTEGER, archived BOOLEAN, created_at TIMESTAMP"
OFDL = f"""
CREATE TABLE medias (id INTEGER PRIMARY KEY, media_id INTEGER, post_id INTEGER NOT NULL, link VARCHAR,
    directory VARCHAR, filename VARCHAR, size INTEGER, api_type VARCHAR, media_type VARCHAR, preview INTEGER,
    linked VARCHAR, downloaded INTEGER, created_at TIMESTAMP, record_created_at TIMESTAMP, UNIQUE (media_id));
CREATE TABLE posts ({TEXT}, record_created_at TIMESTAMP, UNIQUE (post_id));
CREATE TABLE messages ({TEXT}, user_id INTEGER, record_created_at TIMESTAMP, UNIQUE (post_id));
CREATE TABLE stories ({TEXT}, record_created_at TIMESTAMP, UNIQUE (post_id));
CREATE TABLE others ({TEXT}, record_created_at TIMESTAMP, UNIQUE (post_id));
CREATE TABLE products ({TEXT}, title VARCHAR, UNIQUE (post_id));
CREATE TABLE profiles (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, username VARCHAR NOT NULL);
"""


class Ofdl:
    """An OF-DL folder and the scraper's data folder beside it"""

    def __init__(self, tmp_path):
        self.root, self.data = tmp_path / "ofdl", tmp_path / ".data"
        self.data.mkdir()
        self.count = 0

    def users(self, **ids):
        path = self.root / "__user_data__" / "users.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, user_id INTEGER, username VARCHAR)")
            conn.executemany("INSERT INTO users (user_id, username) VALUES (?, ?)", [(i, n) for n, i in ids.items()])

    def db(self, name):
        path = self.root / "__user_data__" / "sites" / "OnlyFans" / name / "Metadata" / "user_data.db"
        if not path.exists():
            path.parent.mkdir(parents=True)
            with closing(sqlite3.connect(path)) as conn:
                conn.executescript(OFDL)
        return path

    def execute(self, path, query, *params):
        with closing(sqlite3.connect(path)) as conn, conn:
            return conn.execute(query, params).fetchall()

    def media(self, name, media_id, post_id=7, on_disk=True, size=5, area="Posts", filename=None, content=b"media"):
        relative = f"__user_data__/sites/OnlyFans/{name}/Posts/Free/Images"
        filename = filename or f"{media_id}.jpg"
        path = self.root / relative / filename
        if on_disk:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        self.execute(
            self.db(name),
            "INSERT INTO medias (media_id, post_id, link, directory, filename, size, api_type, media_type, preview,"
            " linked, downloaded, created_at) VALUES (?,?,?,?,?,?,?,'Images',0,NULL,1,'2023-05-06 07:08:09')",
            media_id, post_id, "https://cdn.example.invalid/x.jpg", relative, filename, size, area,
        )
        return path

    def text(self, name, table, post_id, text="hello"):
        self.execute(
            self.db(name), f"INSERT INTO {table} (post_id, text, price, paid, archived, created_at)"
            " VALUES (?,?,0,1,0,'2023-05-06 07:08:09')", post_id, text)

    def run(self, apply=True, **options):
        return tool.run(self.root, self.data, apply, **options)

    def ours(self, model_id=ALICE):
        return self.data / str(model_id) / "user_data.db"

    def rows(self, query, model_id=ALICE):
        return self.execute(self.ours(model_id), query)

    def snapshot(self):
        """Every file but the ones SQLite keeps beside an open database"""
        return {str(p): p.read_bytes() for base in (self.root, self.data) for p in base.rglob("*")
                if p.is_file() and not p.name.endswith(("-shm", "-wal"))}


@pytest.fixture
def ofdl(tmp_path):
    return Ofdl(tmp_path)


DOWNLOADS = "SELECT media_id, post_id, downloaded, directory, filename, size FROM medias ORDER BY media_id, post_id"


def test_a_new_creators_history_is_brought_in(ofdl):
    ofdl.users(alice=ALICE)
    path = ofdl.media("alice", 1)
    ofdl.media("alice", 2, area="Messages", post_id=8)
    ofdl.text("alice", "posts", 7)
    ofdl.text("alice", "messages", 8)
    ofdl.text("alice", "stories", 9)

    entry = ofdl.run()["creators"][0]

    assert (entry["model_id"], entry["new_database"], entry["media_added"], entry["marked_downloaded"]) == (
        ALICE, True, 2, 2)
    assert ofdl.rows(DOWNLOADS)[0] == (1, 7, 1, str(path.parent), "1.jpg", 5)
    date = "2023-05-06T07:08:09+00:00"
    assert ofdl.rows("SELECT api_type, created_at, posted_at, model_id FROM medias ORDER BY media_id") == [
        ("Timeline", date, date, ALICE), ("Messages", date, date, ALICE)]
    for table, post_id in (("posts", 7), ("messages", 8), ("stories", 9)):
        assert ofdl.rows(f"SELECT post_id, text, created_at, model_id FROM {table}") == [(post_id, "hello", date, ALICE)]
    assert ofdl.rows("SELECT user_id, username FROM profiles") == [(ALICE, "alice")]
    assert ofdl.rows("SELECT model_id FROM models") == [(ALICE,)]
    assert [p.name for p in ofdl.ours().parent.iterdir()] == ["user_data.db"]


def test_the_scraper_takes_the_history_as_its_own(ofdl):
    from ofscraper.db.operations_.media import get_media_ids_downloaded_model_sync

    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1)
    ofdl.media("alice", 2, on_disk=False)
    ofdl.run()
    assert get_media_ids_downloaded_model_sync(model_id=ALICE, db_path=ofdl.ours()) == {1}


def test_a_preview_changes_nothing(ofdl):
    ofdl.users(alice=ALICE, bob=BOB)
    ofdl.media("alice", 1)
    ofdl.run()
    ofdl.media("alice", 2)
    ofdl.media("bob", 3)
    before = ofdl.snapshot()

    report = ofdl.run(apply=False)

    assert [(c["new_database"], c["marked_downloaded"]) for c in report["creators"]] == [(False, 1), (True, 1)]
    assert ofdl.snapshot() == before
    assert not ofdl.ours(BOB).parent.exists()


@pytest.mark.parametrize("options, why", [
    ({"on_disk": False}, "not on disk"),
    ({"content": b"half"}, "another size on disk"),
    ({"size": None}, "no size recorded"),
])
def test_only_a_file_on_disk_with_its_size_counts(ofdl, options, why):
    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1, **options)
    entry = ofdl.run()["creators"][0]
    assert (entry["media_added"], entry["marked_downloaded"], entry["not_marked"]) == (1, 0, {why: 1})
    assert ofdl.rows(DOWNLOADS) == [(1, 7, 0, None, None, None)]


def test_one_file_recorded_for_two_media_counts_for_neither(ofdl):
    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1, filename="same.jpg")
    ofdl.media("alice", 2, filename="same.jpg")
    entry = ofdl.run()["creators"][0]
    assert (entry["marked_downloaded"], entry["not_marked"]) == (0, {"recorded for more than one media": 2})


def _existing(ofdl):
    """alice's database in the scraper: media 1 downloaded, 2 not, post 7 saved"""
    ofdl.users(alice=ALICE)
    ofdl.db("alice")
    ofdl.run()
    ofdl.execute(ofdl.ours(), "INSERT INTO medias (media_id, post_id, directory, filename, size, downloaded, hash,"
                 " model_id) VALUES (1, 7, 'ours', 'a.jpg', 9, 1, 'h', ?), (2, 7, NULL, NULL, NULL, 0, NULL, ?)", ALICE, ALICE)
    ofdl.execute(ofdl.ours(), "INSERT INTO posts (post_id, text, model_id) VALUES (7, 'ours', ?)", ALICE)


def test_what_the_scraper_has_is_kept(ofdl):
    _existing(ofdl)
    ofdl.media("alice", 1, on_disk=False)
    path = ofdl.media("alice", 2)
    ofdl.text("alice", "posts", 7, "theirs")

    entry = ofdl.run()["creators"][0]

    assert ofdl.rows(DOWNLOADS) == [(1, 7, 1, "ours", "a.jpg", 9), (2, 7, 1, str(path.parent), "2.jpg", 5)]
    assert ofdl.rows("SELECT text FROM posts") == [("ours",)]
    assert (entry["media_added"], entry["marked_downloaded"], entry["posts_added"]) == (0, 1, 0)
    # the database as it was is in the backup
    old = ofdl.execute(entry["backup"], "SELECT media_id, downloaded FROM medias ORDER BY 1")
    assert old == [(1, 1), (2, 0)]


def test_a_downloaded_media_in_another_post_keeps_the_scrapers_file(ofdl):
    _existing(ofdl)
    ofdl.media("alice", 1, post_id=8)
    entry = ofdl.run()["creators"][0]
    assert (entry["media_added"], entry["already_downloaded"], entry["marked_downloaded"]) == (1, 1, 0)
    assert ofdl.rows(DOWNLOADS)[:2] == [(1, 7, 1, "ours", "a.jpg", 9), (1, 8, 1, "ours", "a.jpg", 9)]


def test_running_it_again_changes_nothing(ofdl):
    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1)
    ofdl.text("alice", "posts", 7)
    ofdl.run()
    before = ofdl.snapshot()
    entry = ofdl.run()["creators"][0]
    assert not tool._changes(entry) and "backup" not in entry
    assert ofdl.snapshot() == before


def test_a_failure_leaves_the_database_as_it_was(ofdl, monkeypatch):
    _existing(ofdl)
    ofdl.media("alice", 2)
    ofdl.media("alice", 3)
    before = ofdl.ours().read_bytes()
    real, calls = tool.import_rows, []

    def fail_the_second(*args):
        report = real(*args)
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("disk full")
        return report

    monkeypatch.setattr(tool, "import_rows", fail_the_second)
    report = ofdl.run()
    assert report["creators"] == [] and report["skipped"][0]["why"] == "disk full"
    assert ofdl.ours().read_bytes() == before


def test_a_new_database_that_fails_leaves_nothing(ofdl, monkeypatch):
    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1)

    def fail(*args):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(tool, "import_rows", fail)
    assert ofdl.run()["skipped"][0]["why"] == "disk full"
    assert list(ofdl.data.iterdir()) == []


def test_creators_are_matched_by_id_not_name(ofdl):
    _existing(ofdl)
    # alice renamed since, and someone else took the name
    ofdl.execute(ofdl.ours(), "UPDATE profiles SET username = 'alice_new'")
    ofdl.media("alice", 5)
    assert ofdl.run()["creators"][0]["model_id"] == ALICE
    assert (5,) in ofdl.rows("SELECT media_id FROM medias")
    assert ofdl.rows("SELECT username FROM profiles") == [("alice_new",)]


def test_an_unknown_id_is_asked_for(ofdl):
    ofdl.media("alice", 1)
    report = ofdl.run()
    assert report["creators"] == [] and "--id alice ID" in report["skipped"][0]["why"]
    assert ofdl.run(given={"alice": ALICE})["creators"][0]["marked_downloaded"] == 1


def test_ids_that_disagree_are_not_guessed_between(ofdl):
    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1)
    ofdl.execute(ofdl.db("alice"), "INSERT INTO profiles (user_id, username) VALUES (?, 'alice')", BOB)
    assert "more than one account id" in ofdl.run()["skipped"][0]["why"]


def test_two_names_of_one_account_go_into_one_database(ofdl):
    ofdl.users(alice=ALICE, alice_old=ALICE)
    ofdl.media("alice", 1)
    ofdl.media("alice_old", 2)
    entry = ofdl.run()["creators"][0]
    assert entry["usernames"] == ["alice", "alice_old"] and entry["marked_downloaded"] == 2


def test_a_fansly_database_with_the_same_id_is_not_used(ofdl):
    _existing(ofdl)
    ofdl.execute(ofdl.ours(), "INSERT INTO schema_flags (flag_name, flag_value) VALUES ('site', 'fansly')")
    ofdl.media("alice", 5)
    report = ofdl.run(apply=False)
    assert "isn't an OnlyFans creator's with this id" in report["skipped"][0]["why"]
    ofdl.run()
    assert (5,) not in ofdl.rows("SELECT media_id FROM medias")


def test_a_data_folder_not_laid_out_by_id_gets_no_new_database(ofdl):
    _existing(ofdl)
    ofdl.ours().parent.rename(ofdl.data / "alice")
    ofdl.users(bob=BOB)
    ofdl.media("alice", 5)
    ofdl.media("bob", 6)
    report = ofdl.run()
    assert report["creators"][0]["database"] == str(ofdl.data / "alice" / "user_data.db")
    assert "isn't laid out by id" in report["skipped"][0]["why"]


def test_moved_files_are_found_with_a_path_map(ofdl, tmp_path):
    ofdl.users(alice=ALICE)
    path = ofdl.media("alice", 1)
    ofdl.execute(ofdl.db("alice"), "UPDATE medias SET directory = 'Z:/old/pics'")
    assert ofdl.run(apply=False)["creators"][0]["marked_downloaded"] == 0
    entry = ofdl.run(mappings=[("Z:/old/pics", str(path.parent))])["creators"][0]
    assert entry["marked_downloaded"] == 1
    assert ofdl.rows("SELECT directory FROM medias") == [(str(path.parent),)]


@pytest.mark.parametrize("given", ["", "__user_data__", "__user_data__/sites/OnlyFans"])
def test_the_folder_can_be_given_from_inside(ofdl, given):
    ofdl.media("alice", 1)
    report = tool.run(ofdl.root / given, ofdl.data, given={"alice": ALICE})
    assert report["creators"][0]["marked_downloaded"] == 1


def test_rename_to_format_moves_the_files_into_the_scrapers_folders(ofdl, tmp_path):
    from ofscraper.commands import rename_to_format

    ofdl.users(alice=ALICE)
    old = ofdl.media("alice", 1)
    ofdl.text("alice", "posts", 7)
    ofdl.run()
    config = tmp_path / "config" / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"file_options": {
        "save_location": str(tmp_path / "media"), "dir_format": "{model_username}/{responsetype}",
        "file_format": "{media_id}.{ext}",
    }}), encoding="utf-8")
    rename_to_format.main([str(ofdl.ours()), "--config", str(config), "--apply"])
    new = tmp_path / "media" / "alice" / "Posts" / "1.jpg"
    assert new.read_bytes() == b"media" and not old.exists()
    assert ofdl.rows(DOWNLOADS) == [(1, 7, 1, str(new.parent), "1.jpg", 5)]


def test_the_command_reports_as_json(ofdl, capsys, monkeypatch):
    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1)
    assert tool.main([str(ofdl.root), "--data-dir", str(ofdl.data)]) == 0
    assert json.loads(capsys.readouterr().out)["applied"] is False
    assert tool.main([str(ofdl.data), "--data-dir", str(ofdl.data)]) == 1
    assert "No OF-DL databases" in capsys.readouterr().err


def test_one_creators_folder_is_enough(ofdl):
    """users.db, which has their id, is in the folder OF-DL ran in."""
    ofdl.users(alice=ALICE)
    ofdl.media("alice", 1)
    ofdl.media("bob", 2)
    folder = ofdl.db("alice").parent.parent
    report = tool.run(folder, ofdl.data)
    assert [c["usernames"] for c in report["creators"]] == [["alice"]] and report["skipped"] == []


def test_a_damaged_users_db_doesnt_stop_the_import(ofdl):
    ofdl.users(alice=ALICE)
    users = next(ofdl.root.rglob("users.db"))
    users.write_bytes(b"not a database, and longer than a header would be " * 40)
    ofdl.media("alice", 1)
    assert ofdl.run(given={"alice": ALICE})["creators"][0]["marked_downloaded"] == 1
