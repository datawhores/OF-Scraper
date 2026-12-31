"""Database merge failures, source checks, and export."""

# ----------------------------------------------------------------------
# From test_db_merge_failures.py
# Merge DB's finishes and reports a database that fails to merge (#300).
#
# Each test builds real SQLite databases in a temporary folder with the app's
# own create, migration and write code, next to a source that isn't a database.
# ----------------------------------------------------------------------

import asyncio
import contextlib
import sqlite3

import pytest

import ofscraper.db.merge as merge
import ofscraper.db.operations as operations
import ofscraper.utils.merge as merge_menu
from ofscraper.db.operations_.posts import write_post_table_transition
from ofscraper.db.operations_.profile import write_models_table, write_profile_table
from ofscraper.db.transition import modify_tables

MODEL_ID = 12345
USERNAME = "dbmodel"
POST = {
    "post_id": 1001,
    "text": "post one",
    "price": 0,
    "paid": 0,
    "archived": 0,
    "pinned": 0,
    "stream": 0,
    "opened": 1,
    "created_at": "2024-01-03T03:04:05+00:00",
    "model_id": MODEL_ID,
    "is_deleted": 0,
}


async def make_db(db):
    db.parent.mkdir(parents=True, exist_ok=True)
    await operations.create_tables(db_path=db)
    await write_profile_table(model_id=MODEL_ID, username=USERNAME, db_path=db)
    await write_models_table(model_id=MODEL_ID, db_path=db)
    await modify_tables(db_path=db)
    await write_post_table_transition([POST], db_path=db)


def post_ids(db):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return [row[0] for row in conn.execute("SELECT post_id FROM posts")]


@pytest.mark.parametrize("target_kind", ["new", "existing", "file"])
def test_dotted_folder_is_the_confirmed_merge_target(tmp_path, monkeypatch, target_kind):
    from ofscraper.prompts.prompt_groups import merge as prompts

    source = tmp_path / "source"
    asyncio.run(make_db(source / "user_data.db"))
    folder = tmp_path / "archive.2026"
    target = folder / "user_data.db"
    parent = tmp_path / "user_data.db"
    parent.write_bytes(b"leave this file alone")
    if target_kind == "existing":
        folder.mkdir()
    choice = target if target_kind == "file" else folder
    shown = []

    def confirm(question):
        shown.append(question["instruction"])
        return {"continue": True}

    monkeypatch.setattr(prompts.promptClasses, "batchConverter", confirm)
    assert prompts.confirm_prompt_db(source, choice)
    assert shown[0].endswith(str(target))
    failures, _, _ = asyncio.run(merge.MergeDatabase()(source, choice))
    assert failures == []
    assert post_ids(target) == [POST["post_id"]]
    assert parent.read_bytes() == b"leave this file alone"


@pytest.fixture
def sources(tmp_path, monkeypatch):
    """A folder with a corrupt source first, then a good one, and the log."""
    old = tmp_path / "old"
    bad = old / "bad" / "user_data.db"
    good = old / "good" / "user_data.db"
    new_db = tmp_path / "new" / "user_data.db"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"this is not a sqlite database" * 100)
    asyncio.run(make_db(good))
    # the merge reads databases in folder-walk order; fix the order here
    monkeypatch.setattr(merge.paths_db, "get_all_db", lambda folder: [bad, good])
    logged = []
    monkeypatch.setattr(merge.log, "info", lambda msg, *a, **k: logged.append(msg))
    monkeypatch.setattr(merge.log, "traceback_", lambda *a, **k: None, raising=False)
    return old, bad, new_db, logged


def test_failed_source_is_reported_and_the_rest_merged(sources):
    old, bad, new_db, logged = sources

    failures, success, empty = asyncio.run(merge.MergeDatabase()(old, new_db))

    assert [path for path, _ in failures] == [bad]
    failure = failures[0][1]
    assert failure["path"] == str(bad)
    assert isinstance(failure["reason"], sqlite3.DatabaseError)
    assert [model for model, _ in success] == [MODEL_ID]
    assert empty == []
    assert post_ids(new_db) == [POST["post_id"]]
    # the last log line lists the failed database and why
    assert repr(str(bad)) in logged[-1]
    assert repr(failure["reason"]) in logged[-1]


def test_success_counts_each_input_file_for_the_same_creator(tmp_path):
    folder = tmp_path / "source"
    first, second = [folder / name / "user_data.db" for name in ("first", "second")]
    for path in (first, second):
        asyncio.run(make_db(path))

    failed, merged, empty = asyncio.run(merge.MergeDatabase()(folder, tmp_path / "target"))
    assert failed == empty == []
    assert sorted((key, row["path"]) for key, row in merged) == [
        (MODEL_ID, str(first)),
        (MODEL_ID, str(second)),
    ]


def test_menu_merge_returns_the_summary_with_a_failure(sources):
    old, bad, new_db, _ = sources
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        completed, skipped, failed = merge_menu.merge_loop(old, new_db)
    finally:
        asyncio.set_event_loop(None)
        loop.close()

    assert [model for model, _ in completed] == [MODEL_ID]
    assert skipped == []
    assert [path for path, _ in failed] == [bad]


def _make_legacy_source_db(path):
    """Build a real pre-model_id / pre-skip_permanent / pre-duration / pre-site
    SQLite database with rows in posts, medias, messages, stories, and profiles."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "CREATE TABLE profiles ("
            " id INTEGER NOT NULL, user_id INTEGER NOT NULL,"
            " username VARCHAR NOT NULL, PRIMARY KEY (id), UNIQUE (username))"
        )
        conn.execute(
            "CREATE TABLE posts ("
            " id INTEGER NOT NULL, post_id INTEGER NOT NULL, text VARCHAR,"
            " price INTEGER, paid INTEGER, archived BOOLEAN,"
            " created_at TIMESTAMP, PRIMARY KEY (id), UNIQUE (post_id))"
        )
        conn.execute(
            "CREATE TABLE medias ("
            " id INTEGER NOT NULL, media_id INTEGER, post_id INTEGER NOT NULL,"
            " link VARCHAR, directory VARCHAR, filename VARCHAR, size INTEGER,"
            " api_type VARCHAR, media_type VARCHAR, preview INTEGER,"
            " linked BOOL, downloaded BOOL, created_at TIMESTAMP,"
            " PRIMARY KEY (id), UNIQUE (media_id, post_id))"
        )
        conn.execute(
            "CREATE TABLE messages ("
            " id INTEGER NOT NULL, post_id INTEGER NOT NULL, text VARCHAR,"
            " price INTEGER, paid BOOLEAN, archived BOOLEAN,"
            " created_at TIMESTAMP, user_id INTEGER,"
            " PRIMARY KEY (id), UNIQUE (post_id))"
        )
        conn.execute(
            "CREATE TABLE stories ("
            " id INTEGER NOT NULL, post_id INTEGER NOT NULL, text VARCHAR,"
            " price INTEGER, paid INTEGER, archived BOOLEAN,"
            " created_at TIMESTAMP, PRIMARY KEY (id), UNIQUE (post_id))"
        )
        conn.executemany(
            "INSERT INTO profiles (user_id, username) VALUES (?, ?)",
            [(MODEL_ID, "current_name"), (MODEL_ID, "legacy_name")],
        )
        conn.executemany(
            "INSERT INTO posts (post_id, text, price, paid, archived, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1001, "legacy post 1001", 0, 0, 0, "2023-01-01T00:00:00+00:00"),
                (1002, "legacy post 1002", 5, 1, 0, "2023-01-02T00:00:00+00:00"),
            ],
        )
        conn.executemany(
            "INSERT INTO medias (media_id, post_id, link, directory, filename, size,"
            " api_type, media_type, preview, linked, downloaded, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    2001, 1001, "https://example.invalid/2001.jpg", "/legacy",
                    "legacy_2001.jpg", 1024, "Timeline", "Images", 0, None, 1,
                    "2023-01-01T00:00:00+00:00",
                ),
                (
                    2002, 1001, "https://example.invalid/2002.jpg", "/legacy",
                    "legacy_2002.jpg", 2048, "Timeline", "Images", 0, None, 1,
                    "2023-01-01T00:00:00+00:00",
                ),
                (
                    2003, 1002, "https://example.invalid/2003.mp4", "/legacy",
                    "legacy_2003.mp4", 8192, "Timeline", "Videos", 0, None, 1,
                    "2023-01-02T00:00:00+00:00",
                ),
            ],
        )
        conn.executemany(
            "INSERT INTO messages (post_id, text, price, paid, archived, created_at, user_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (3001, "legacy msg 3001", 0, 0, 0, "2023-02-01T00:00:00+00:00", 99),
                (3002, "legacy msg 3002", 10, 1, 0, "2023-02-02T00:00:00+00:00", 99),
            ],
        )
        conn.executemany(
            "INSERT INTO stories (post_id, text, price, paid, archived, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                (4001, "legacy story 4001", 0, 0, 0, "2023-03-01T00:00:00+00:00"),
                (4002, "legacy story 4002", 0, 0, 0, "2023-03-02T00:00:00+00:00"),
            ],
        )
        conn.commit()


def test_merge_legacy_schema_db_into_current_target_preserves_all_tables_and_conflicts(
    tmp_path,
):
    """Merging a real legacy-schema SQLite DB (missing model_id, skip_permanent,
    duration, unlocked, hash, group_id, highlight_id, seen timestamps, and site
    flag) into a populated current-schema target DB upgrades and merges rows
    from posts, medias, messages, stories, and profiles with conflict resolution."""
    source_root = tmp_path / "source"
    legacy_db = source_root / "legacy" / "user_data.db"
    target_db = tmp_path / "target" / "user_data.db"

    _make_legacy_source_db(legacy_db)

    async def init_target():
        target_db.parent.mkdir(parents=True, exist_ok=True)
        await operations.create_tables(db_path=target_db)
        await modify_tables(db_path=target_db, new_db=True)
        await write_models_table(model_id=MODEL_ID, db_path=target_db)

    asyncio.run(init_target())
    with contextlib.closing(sqlite3.connect(target_db)) as conn:
        conn.execute(
            "INSERT INTO profiles (user_id, username, first_seen_at, last_seen_at)"
            " VALUES (?, ?, ?, ?)",
            (
                MODEL_ID,
                "current_name",
                "2024-06-01T00:00:00+00:00",
                "2024-06-10T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO posts (post_id, text, price, paid, archived, pinned, stream,"
            " opened, created_at, model_id, is_deleted, purchase_type, mentions)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                1001, "target post 1001", 0, 0, 0, 1, 0, 1,
                "2024-01-01T00:00:00+00:00", MODEL_ID, 0, "tip", "@someone",
            ),
        )
        conn.executemany(
            "INSERT INTO medias (media_id, post_id, link, directory, filename, size,"
            " api_type, media_type, preview, linked, downloaded, created_at, posted_at,"
            " duration, unlocked, hash, model_id, skip_permanent)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    2001, 1001, "https://example.invalid/2001.jpg", "/target",
                    "target_2001.jpg", 4096, "Timeline", "Images", 0, None, 1,
                    "2024-01-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00",
                    "0:00:00:15", 1, "targethash", MODEL_ID, None,
                ),
                (
                    2002, 1001, "https://example.invalid/2002.jpg", None,
                    None, None, "Timeline", "Images", 0, None, 0,
                    "2024-01-01T00:00:00+00:00", "2024-01-01T00:00:00+00:00",
                    "0:00:00:20", 1, None, MODEL_ID, None,
                ),
            ],
        )
        conn.execute(
            "INSERT INTO messages (post_id, text, price, paid, archived, created_at,"
            " user_id, model_id, is_deleted, group_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                3001, "target msg 3001", 0, 0, 0, "2024-02-01T00:00:00+00:00",
                99, MODEL_ID, 0, "grp-1",
            ),
        )
        conn.execute(
            "INSERT INTO stories (post_id, text, price, paid, archived, created_at,"
            " model_id, highlight_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (4001, "target story 4001", 0, 0, 0, "2024-03-01T00:00:00+00:00", MODEL_ID, 77),
        )
        conn.commit()

    failures, success, empty = asyncio.run(merge.MergeDatabase()(source_root, target_db))

    assert failures == []
    assert empty == []
    assert [model_id for model_id, _ in success] == [MODEL_ID]

    with contextlib.closing(sqlite3.connect(target_db)) as conn:
        conn.row_factory = sqlite3.Row

        posts_by_id = {row["post_id"]: dict(row) for row in conn.execute("SELECT * FROM posts")}
        assert set(posts_by_id) == {1001, 1002}
        assert posts_by_id[1001]["text"] == "target post 1001"
        assert posts_by_id[1001]["purchase_type"] == "tip"
        assert posts_by_id[1001]["mentions"] == "@someone"
        assert posts_by_id[1002]["text"] == "legacy post 1002"
        assert posts_by_id[1002]["model_id"] == MODEL_ID
        assert posts_by_id[1002]["is_deleted"] == 0

        medias_by_id = {
            row["media_id"]: dict(row) for row in conn.execute("SELECT * FROM medias")
        }
        assert set(medias_by_id) == {2001, 2002, 2003}
        # target's already-downloaded copy wins on conflict
        assert medias_by_id[2001]["filename"] == "target_2001.jpg"
        assert medias_by_id[2001]["directory"] == "/target"
        assert medias_by_id[2001]["size"] == 4096
        assert medias_by_id[2001]["hash"] == "targethash"
        # target's undownloaded row is promoted using legacy's downloaded record
        assert medias_by_id[2002]["downloaded"] == 1
        assert medias_by_id[2002]["filename"] == "legacy_2002.jpg"
        assert medias_by_id[2002]["directory"] == "/legacy"
        assert medias_by_id[2002]["size"] == 2048
        # legacy-only media row survives with model_id populated and missing cols NULL
        assert medias_by_id[2003]["model_id"] == MODEL_ID
        assert medias_by_id[2003]["downloaded"] == 1
        assert medias_by_id[2003]["filename"] == "legacy_2003.mp4"
        assert medias_by_id[2003]["duration"] is None
        assert medias_by_id[2003]["skip_permanent"] is None
        assert medias_by_id[2003]["unlocked"] is None

        messages_by_id = {
            row["post_id"]: dict(row) for row in conn.execute("SELECT * FROM messages")
        }
        assert set(messages_by_id) == {3001, 3002}
        assert messages_by_id[3001]["text"] == "target msg 3001"
        assert messages_by_id[3001]["group_id"] == "grp-1"
        assert messages_by_id[3002]["text"] == "legacy msg 3002"
        assert messages_by_id[3002]["model_id"] == MODEL_ID
        assert messages_by_id[3002]["group_id"] is None

        stories_by_id = {
            row["post_id"]: dict(row) for row in conn.execute("SELECT * FROM stories")
        }
        assert set(stories_by_id) == {4001, 4002}
        assert stories_by_id[4001]["text"] == "target story 4001"
        assert stories_by_id[4001]["highlight_id"] == 77
        assert stories_by_id[4002]["text"] == "legacy story 4002"
        assert stories_by_id[4002]["model_id"] == MODEL_ID
        assert stories_by_id[4002]["highlight_id"] is None

        profiles_by_name = {
            row["username"]: dict(row) for row in conn.execute("SELECT * FROM profiles")
        }
        assert set(profiles_by_name) == {"current_name", "legacy_name"}
        assert profiles_by_name["current_name"]["first_seen_at"] == "2024-06-01T00:00:00+00:00"
        assert profiles_by_name["current_name"]["last_seen_at"] == "2024-06-10T00:00:00+00:00"
        assert profiles_by_name["legacy_name"]["user_id"] == MODEL_ID
        assert profiles_by_name["legacy_name"]["first_seen_at"] is None
        assert profiles_by_name["legacy_name"]["last_seen_at"] is None

        assert [row[0] for row in conn.execute("SELECT model_id FROM models")] == [MODEL_ID]

# ----------------------------------------------------------------------
# From test_db_merge_source.py
# Merge DB's checks the source folder before touching the target (#310).
#
# A missing source, or a source that is a file, must fail with an error naming
# the path, and leave nothing behind in the target folder: no new database, no
# backup folder, no parent folders.
# ----------------------------------------------------------------------

import asyncio

import pytest

import ofscraper.db.merge as merge


def make_source(tmp_path, kind):
    source = tmp_path / "source"
    if kind == "file":
        source.write_text("not a folder")
    return source


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_bad_source_creates_no_target_folder(tmp_path, kind):
    source = make_source(tmp_path, kind)
    target = tmp_path / "target" / "nested"

    with pytest.raises(FileNotFoundError) as error:
        asyncio.run(merge.MergeDatabase()(source, target / "user_data.db"))

    assert str(source) in str(error.value)
    assert not (tmp_path / "target").exists()


@pytest.mark.parametrize("kind", ["missing", "file"])
def test_bad_source_leaves_existing_target_folder_empty(tmp_path, kind):
    source = make_source(tmp_path, kind)
    target = tmp_path / "target"
    target.mkdir()

    with pytest.raises(FileNotFoundError) as error:
        asyncio.run(merge.MergeDatabase()(source, target))

    assert str(source) in str(error.value)
    assert list(target.iterdir()) == []

# ----------------------------------------------------------------------
# From test_db_export.py
# ----------------------------------------------------------------------

import csv
from types import SimpleNamespace

import ofscraper.commands.db as db_command

ROWS = {
    1: [{"media_id": 10, "model_id": 1}, {"media_id": 11, "model_id": 1}],
    2: [{"media_id": 20, "model_id": 2}],
    3: [],
}


class FakeDBManager(db_command.DBManager):
    """The real manager, minus reading a database and printing the table."""

    def get_wanted_media(self):
        self.media = [
            {**row, "posted_at": "2024-01-02", "created_at": "2024-01-01", "size": 100}
            for row in ROWS[self.model_id]
        ]

    def print_dictionary_table(self):
        pass


def test_export_keeps_every_creators_rows(monkeypatch, tmp_path):
    models = [SimpleNamespace(name=f"creator{i}", id=i) for i in (1, 2, 3)]
    model_manager = SimpleNamespace(all_subs=models, sync_models=lambda **kwargs: None)
    monkeypatch.setattr(
        db_command.manager, "Manager", SimpleNamespace(current_model_manager=model_manager)
    )
    monkeypatch.setattr(db_command.actions, "select_areas", lambda: None)
    monkeypatch.setattr(db_command, "DBManager", FakeDBManager)
    monkeypatch.setattr(db_command.time, "sleep", lambda seconds: None)
    export = tmp_path / "out"
    monkeypatch.setattr(db_command.settings, "get_settings", lambda: SimpleNamespace(export=export))

    db_command.db()

    with open(export.with_suffix(".csv"), encoding="utf-8", newline="") as f:
        written = [(int(r["model_id"]), int(r["media_id"]), r["size_human"]) for r in csv.DictReader(f)]
    # before the fix each creator rewrote the file, so only the last one's
    # (here empty) export survived
    assert written == [(1, 10, "100 bytes"), (1, 11, "100 bytes"), (2, 20, "100 bytes")]


def test_export_is_utf8_whatever_the_locale(monkeypatch, tmp_path):
    # Python 3.11 to 3.14 on Windows default open() to the ANSI code page;
    # stand that in for any OS so the test means the same everywhere
    def cp1252_open(*args, **kwargs):
        kwargs.setdefault("encoding", "cp1252")
        return open(*args, **kwargs)

    monkeypatch.setattr(db_command, "open", cp1252_open, raising=False)
    export = tmp_path / "out"
    monkeypatch.setattr(db_command.settings, "get_settings", lambda: SimpleNamespace(export=export))
    text = "café \U0001f600 中文 Łódź"  # emoji, CJK, Polish: not in cp1252

    db_command.write_csv([{"media_id": 1, "text": text}])

    with open(export.with_suffix(".csv"), encoding="utf-8", newline="") as f:
        assert list(csv.DictReader(f)) == [{"media_id": "1", "text": text}]
