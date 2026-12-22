"""A brand-new database gets no backup of itself (#312).

New tables are created in an older layout and then upgraded. The upgrade backs
the database up first, which is right for a database an older version left
behind, but a database created moments ago has nothing older to keep. The
same goes for the periodic backup taken when a model is scraped.

Each test builds a real SQLite database in a temporary folder.
"""

import asyncio
import shutil

import pytest

import ofscraper.classes.placeholder as placeholder
import ofscraper.db.merge as merge
import ofscraper.db.operations as operations
import ofscraper.db.transition as transition
import ofscraper.utils.cache.cache as cache
from ofscraper.db.difference import get_group_difference
from ofscraper.db.operations_.others import get_schema_changes

MODEL_ID = 31200
USERNAME = "newdbmodel"


@pytest.fixture
def model_db(monkeypatch, tmp_path):
    db = tmp_path / "data" / "user_data.db"
    db.parent.mkdir()
    monkeypatch.setattr(
        placeholder.databasePlaceholder,
        "databasePathHelper",
        lambda self, model_id, model_username: db,
    )
    # keep the periodic backup's timestamps and counters out of the real cache
    store = {}
    monkeypatch.setattr(cache, "get", lambda key, default=None: store.get(key, default))
    monkeypatch.setattr(cache, "set", lambda key, value, **k: store.update({key: value}))
    return db


@pytest.fixture
def scrape_db(model_db, monkeypatch):
    # the periodic backup is separate from the transition backup under test
    monkeypatch.setattr(operations, "create_backup", lambda *a, **k: None)
    return model_db


def backups(db):
    folder = db.parent / "backup"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def old_schema_backups(db):
    return [name for name in backups(db) if name.startswith("old_schema_")]


def call(func, *args, **kwargs):
    # inside a running loop the app's @run functions return a coroutine; calling
    # them outside one leaves an event loop open
    async def go():
        return await func(*args, **kwargs)

    return asyncio.run(go())


def merge_into(tmp_path, target):
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    return asyncio.run(merge.MergeDatabase()(source, target))


def older_layout(db):
    """A database as an older version left it: tables, but no schema flags."""
    call(operations.create_tables, db_path=db)
    assert get_group_difference(db_path=db)


def test_merge_into_a_new_folder_writes_no_backup(tmp_path):
    target = tmp_path / "target"
    target.mkdir()

    merge_into(tmp_path, target)

    db = target / "user_data.db"
    assert db.exists()
    assert not (target / "backup").exists()
    assert not get_group_difference(db_path=db)


def test_first_scrape_writes_no_old_schema_backup(scrape_db):
    call(operations.table_init_create, model_id=MODEL_ID, username=USERNAME)

    assert scrape_db.exists()
    assert old_schema_backups(scrape_db) == []
    assert not get_group_difference(db_path=scrape_db)


def test_merge_into_an_older_database_backs_it_up_first(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    db = target / "user_data.db"
    older_layout(db)

    merge_into(tmp_path, target)

    assert backups(db) == ["old_schema_db_backup.db"]
    assert get_group_difference(db_path=(target / "backup" / "old_schema_db_backup.db"))
    assert not get_group_difference(db_path=db)


def test_scrape_of_an_older_database_backs_it_up_first(scrape_db):
    older_layout(scrape_db)

    call(operations.table_init_create, model_id=MODEL_ID, username=USERNAME)

    assert len(old_schema_backups(scrape_db)) == 1
    assert old_schema_backups(scrape_db)[0].startswith(f"old_schema_{MODEL_ID}_")
    assert not get_group_difference(db_path=scrape_db)


def test_current_database_is_left_alone(scrape_db):
    call(operations.create_tables, db_path=scrape_db)
    call(transition.modify_tables, db_path=scrape_db)
    shutil.rmtree(scrape_db.parent / "backup", ignore_errors=True)
    before = get_schema_changes(db_path=scrape_db)

    call(operations.table_init_create, model_id=MODEL_ID, username=USERNAME)

    assert backups(scrape_db) == []
    assert get_schema_changes(db_path=scrape_db) == before


@pytest.fixture
def failing_upgrade(monkeypatch):
    async def fail(**kwargs):
        raise RuntimeError("upgrade failed")

    monkeypatch.setattr(transition, "modify_tables_constraints_and_columns", fail)


def test_failed_upgrade_of_a_new_database_keeps_the_original_error(
    tmp_path, failing_upgrade
):
    db = tmp_path / "user_data.db"
    call(operations.create_tables, db_path=db)

    with pytest.raises(RuntimeError, match="upgrade failed"):
        call(transition.modify_tables, db_path=db, new_db=True)

    assert not (tmp_path / "backup").exists()


def test_failed_upgrade_of_an_older_database_restores_the_backup(
    tmp_path, failing_upgrade
):
    db = tmp_path / "user_data.db"
    older_layout(db)

    with pytest.raises(RuntimeError, match="upgrade failed"):
        call(transition.modify_tables, db_path=db)

    assert backups(db) == ["old_schema_db_backup.db"]
    # the column upgrades that ran before the failure were rolled back
    assert not get_schema_changes(db_path=db)


def test_periodic_rotation_without_cache(model_db, monkeypatch):
    import os

    from ofscraper.db.backup import create_backup

    older_layout(model_db)
    monkeypatch.setattr(cache, "get", lambda key, default=None: default)
    monkeypatch.setattr(cache, "set", lambda *args: None)
    create_backup(MODEL_ID, USERNAME, backup="old_schema_db_backup.db")

    for slot in [1, 2, 3, 4, 5, 1]:
        path = create_backup(MODEL_ID, USERNAME)
        assert path is not None
        assert path.name == f"user_data_copy_{slot}.db"
        assert create_backup(MODEL_ID, USERNAME) is None
        os.utime(path, (slot, slot))


def test_periodic_copy_of_an_old_database_counts_as_new(model_db, monkeypatch):
    """A copy keeps the time it was made, not the source database's."""
    import os

    from ofscraper.db.backup import create_backup

    older_layout(model_db)
    monkeypatch.setattr(cache, "get", lambda key, default=None: default)
    monkeypatch.setattr(cache, "set", lambda *args: None)
    create_backup(MODEL_ID, USERNAME, backup="old_schema_db_backup.db")
    # a creator whose database hasn't changed in a long time
    os.utime(model_db, (1000, 1000))

    path = create_backup(MODEL_ID, USERNAME)
    assert path is not None
    assert path.name == "user_data_copy_1.db"
    # the copy just made is recent, so no other copy is due
    assert create_backup(MODEL_ID, USERNAME) is None


def test_first_scrape_writes_no_periodic_backup(model_db):
    call(operations.table_init_create, model_id=MODEL_ID, username=USERNAME)

    assert model_db.exists()
    assert backups(model_db) == []


def test_existing_database_still_gets_the_periodic_backup(model_db):
    call(operations.create_tables, db_path=model_db)
    call(transition.modify_tables, db_path=model_db)
    shutil.rmtree(model_db.parent / "backup", ignore_errors=True)
    (model_db.parent / "backup").mkdir()

    call(operations.table_init_create, model_id=MODEL_ID, username=USERNAME)

    assert backups(model_db) == ["user_data_copy_1.db"]


def test_backup_and_restore_include_committed_wal_changes(model_db):
    import sqlite3
    from contextlib import closing

    from ofscraper.db import backup

    older_layout(model_db)
    with closing(sqlite3.connect(model_db)) as writer:
        assert writer.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        writer.execute("CREATE TABLE markers (n INTEGER)")
        writer.execute("INSERT INTO markers VALUES (1)")
        writer.commit()
        transition_copy = backup.create_backup_transition(MODEL_ID, USERNAME)
        periodic_copy = backup.create_backup(MODEL_ID, USERNAME, backup="periodic.db")
        for path in transition_copy, periodic_copy:
            with closing(sqlite3.connect(path)) as reader:
                assert reader.execute("SELECT n FROM markers").fetchall() == [(1,)]

        writer.execute("INSERT INTO markers VALUES (2)")
        writer.commit()
        backup.restore_backup_transition(transition_copy, MODEL_ID, USERNAME)
        assert writer.execute("SELECT n FROM markers").fetchall() == [(1,)]


def test_backup_failure_preserves_previous_copy(model_db):
    import sqlite3

    from ofscraper.db import backup

    older_layout(model_db)
    copy = backup.create_backup(MODEL_ID, USERNAME, backup="previous.db")
    original = copy.read_bytes()
    model_db.write_bytes(b"invalid database")

    with pytest.raises(sqlite3.DatabaseError):
        backup.create_backup(MODEL_ID, USERNAME, backup=copy.name)
    assert copy.read_bytes() == original
    assert backups(model_db) == [copy.name]


def test_backup_copies_wait_for_a_busy_database(model_db, monkeypatch):
    import sqlite3

    from ofscraper.db import backup

    older_layout(model_db)
    timeouts = []
    real = sqlite3.connect

    def connect(*args, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        return real(*args, **kwargs)

    monkeypatch.setattr(backup.sqlite3, "connect", connect)
    backup.create_backup(MODEL_ID, USERNAME, backup="busy.db")
    # both ends of the copy wait as long as other database work does
    wait = backup.of_env.getattr("DATABASE_TIMEOUT")
    assert timeouts[:2] == [wait, wait]


def test_a_damaged_database_keeps_its_last_periodic_backup_and_the_run_goes_on(model_db, caplog):
    import sqlite3
    from contextlib import closing

    from ofscraper.db import backup

    older_layout(model_db)
    copy = backup.create_backup(MODEL_ID, USERNAME)
    original = copy.read_bytes()
    with closing(sqlite3.connect(model_db)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = conn.execute("PRAGMA page_size").fetchone()[0]
        page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name='labels'").fetchone()[0]
    # one unreadable table; the others still work
    damaged = bytearray(model_db.read_bytes())
    damaged[(page - 1) * size : (page - 1) * size + 200] = b"\xff" * 200
    model_db.write_bytes(damaged)

    key = f"{USERNAME}_{MODEL_ID}_db_backup"
    cache.set(key, 1)
    with caplog.at_level("WARNING", logger="shared"):
        assert backup.create_backup(MODEL_ID, USERNAME) is None
    assert str(model_db) in caplog.text
    assert copy.read_bytes() == original
    assert backups(model_db) == [copy.name]
    # not counted as made: the next run tries again
    assert cache.get(key) == 1
    # the copy made before an upgrade must still be a good one
    with pytest.raises(sqlite3.DatabaseError):
        backup.create_backup(MODEL_ID, USERNAME, backup="old_schema.db")
