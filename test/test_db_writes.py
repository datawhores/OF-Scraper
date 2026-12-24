"""Database writes for stories, products, others and messages (#203), and the
table rebuilds for posts, stories, media, labels and profiles (#224).

Each test builds a real SQLite database in a temporary folder with the app's
own create and migration code.
"""

import asyncio
import contextlib
import inspect
import sqlite3
from types import SimpleNamespace

import pytest

import ofscraper.classes.of.posts as posts_
import ofscraper.classes.placeholder as placeholder
import ofscraper.db.merge as merge
import ofscraper.db.operations as operations
import ofscraper.db.operations_.labels as labels
import ofscraper.db.operations_.media as media
import ofscraper.db.operations_.messages as messages
import ofscraper.db.operations_.others as others
import ofscraper.db.operations_.posts as posts
import ofscraper.db.operations_.profile as profile
import ofscraper.db.operations_.stories as stories
import ofscraper.db.utils.rebuild as rebuild
import ofscraper.utils.settings as settings
from ofscraper.db.operations_.messages import (
    get_deleted_messages_ids,
    mark_message_as_deleted,
)
from ofscraper.db.operations_.profile import write_models_table, write_profile_table
from ofscraper.db.transition import modify_tables
from test import db_scenario as scene

MODEL_ID = 12345
USERNAME = "dbmodel"

PRODUCT_COLS = ["post_id", "text", "price", "paid", "archived", "created_at", "title", "model_id"]
OTHER_COLS = ["post_id", "text", "price", "paid", "archived", "created_at", "model_id"]
MESSAGE_COLS = [
    "post_id", "text", "price", "paid", "archived", "created_at", "user_id", "model_id",
    "is_deleted",
]

PRODUCTS = [
    (501, "product one", 10, 1, 0, "2024-01-02T03:04:05+00:00", "first title", MODEL_ID),
    (502, "product two", 0, 0, 1, "2024-02-02T03:04:05+00:00", "second title", MODEL_ID),
]
OTHERS = [
    (601, "other one", 3, 1, 0, "2024-03-02T03:04:05+00:00", MODEL_ID),
    (602, "other two", 0, 0, 1, "2024-04-02T03:04:05+00:00", MODEL_ID),
]
MESSAGES = [
    (701, "kept message", 5, 1, 0, "2024-05-02T03:04:05+00:00", MODEL_ID, MODEL_ID, 0),
    (702, "deleted message", 0, 0, 0, "2024-06-02T03:04:05+00:00", MODEL_ID, MODEL_ID, 1),
]

POST_COLS = [
    "post_id", "text", "price", "paid", "archived", "pinned", "stream", "opened",
    "created_at", "model_id", "is_deleted",
]
STORY_COLS = ["post_id", "text", "price", "paid", "archived", "created_at", "model_id"]
MEDIA_COLS = [
    "media_id", "post_id", "link", "directory", "filename", "size", "api_type",
    "media_type", "preview", "linked", "downloaded", "created_at", "posted_at", "hash",
    "model_id", "duration", "unlocked",
]
LABEL_COLS = ["label_id", "name", "type", "post_id", "model_id"]
PROFILE_COLS = ["user_id", "username"]

POSTS = [
    (1001, "post one", 4, 1, 0, 1, 0, 1, "2024-01-03T03:04:05+00:00", MODEL_ID, 0),
    (1002, "post two", 0, 0, 1, 0, 1, 0, "2024-02-03T03:04:05+00:00", MODEL_ID, 1),
]
STORIES = [
    (1101, "story one", 0, 0, 0, "2024-03-03T03:04:05+00:00", MODEL_ID),
    (1102, "story two", 2, 1, 1, "2024-04-03T03:04:05+00:00", MODEL_ID),
]
MEDIAS = [
    (1201, 1001, "https://example.invalid/a.jpg", "/dl/a", "a.jpg", 123, "Posts",
     "Images", 0, 1, 1, "2024-01-03T03:04:05+00:00", "2024-01-03T03:04:06+00:00",
     "hash-a", MODEL_ID, None, 1),
    (1202, 1002, "https://example.invalid/b.mp4", None, None, None, "Archived",
     "Videos", 1, 0, 0, "2024-02-03T03:04:05+00:00", "2024-02-03T03:04:06+00:00",
     None, MODEL_ID, "12.5", 0),
]
LABELS = [
    (1301, "label one", "custom", 1001, MODEL_ID),
    (1302, "label two", "custom", 1002, MODEL_ID),
]
PROFILES = [(MODEL_ID, USERNAME), (MODEL_ID, "dbmodel_renamed")]

# table: module, columns, rows, the read the rebuild copies from, and a row the
# new table rejects (a duplicate key unless noted)
REBUILT_TABLES = {
    "posts": (posts, POST_COLS, POSTS, "get_all_posts_transition", POSTS[0]),
    "stories": (stories, STORY_COLS, STORIES, "get_all_stories_transition", STORIES[0]),
    # media rows sharing a key are merged before the insert, so break NOT NULL instead
    "medias": (
        media, MEDIA_COLS, MEDIAS, "get_all_medias_transition",
        (1203,) + (None,) + MEDIAS[0][2:],
    ),
    "labels": (labels, LABEL_COLS, LABELS, "get_all_labels_transition", LABELS[0]),
    "profiles": (profile, PROFILE_COLS, PROFILES, "get_all_profiles", PROFILES[0]),
}
REBUILDS = {
    "posts": lambda db: posts.rebuild_posts_table(db_path=db),
    "stories": lambda db: stories.rebuild_stories_table(db_path=db),
    "medias": lambda db: media.rebuild_media_table(db_path=db),
    "labels": lambda db: labels.rebuild_labels_table(db_path=db),
    "profiles": lambda db: profile.rebuild_profiles_table(db_path=db),
}


@pytest.fixture
def tmp_db(monkeypatch, tmp_path):
    db = tmp_path / "user_data.db"
    monkeypatch.setattr(
        placeholder.databasePlaceholder,
        "databasePathHelper",
        lambda self, model_id, model_username: db,
    )
    monkeypatch.setattr(operations, "create_backup", lambda *a, **k: None)
    return db


@pytest.fixture
def metadata_run(monkeypatch):
    real = settings.get_settings()

    class Stub(SimpleNamespace):
        def __getattr__(self, name):
            return getattr(real, name)

    stub = Stub(metadata="check")
    monkeypatch.setattr(settings, "get_settings", lambda: stub)
    return stub


def rows(db, table, cols):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return sorted(conn.execute(f"SELECT {','.join(cols)} FROM {table}").fetchall())


def insert(db, table, cols, data):
    marks = ",".join("?" for _ in cols)
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.executemany(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({marks})", data)
        conn.commit()


def without_model_id(cols, data):
    # rows written before the model_id column existed have it empty
    at = cols.index("model_id")
    return [row[:at] + (None,) + row[at + 1 :] for row in data]


async def new_database(db):
    """A database as an old version left it: tables and rows, no schema flags yet."""
    await operations.create_tables(db_path=db)
    await write_profile_table(model_id=MODEL_ID, username=USERNAME, db_path=db)
    await write_models_table(model_id=MODEL_ID, db_path=db)


def story(text):
    item = {
        "id": 801,
        "text": text,
        "price": 0,
        "createdAt": "2024-07-01T10:00:00+00:00",
        "media": [],
    }
    return posts_.Post(item, MODEL_ID, USERNAME, "Stories")


def message(text):
    item = {
        "id": 901,
        "text": text,
        "price": 0,
        "createdAt": "2024-08-01T10:00:00+00:00",
        "fromUser": {"id": MODEL_ID},
        "media": [],
    }
    return posts_.Post(item, MODEL_ID, USERNAME, "Messages")


def test_metadata_run_updates_an_existing_story(tmp_db, metadata_run):
    async def run():
        await operations.table_init_create(model_id=MODEL_ID, username=USERNAME)
        await operations.make_stories_table_changes(
            [story("old text")], model_id=MODEL_ID, username=USERNAME
        )
        await operations.make_stories_table_changes(
            [story("new text")], model_id=MODEL_ID, username=USERNAME
        )

    asyncio.run(run())
    assert rows(tmp_db, "stories", ["post_id", "text"]) == [(801, "new text")]


def test_metadata_run_updates_messages_passed_as_an_iterator(tmp_db, metadata_run):
    async def run():
        await operations.table_init_create(model_id=MODEL_ID, username=USERNAME)
        await operations.make_changes_to_content_tables(
            [message("old text")], model_id=MODEL_ID, username=USERNAME
        )
        await operations.make_changes_to_content_tables(
            [message("new text")], model_id=MODEL_ID, username=USERNAME
        )

    asyncio.run(run())
    assert rows(tmp_db, "messages", ["post_id", "text"]) == [(901, "new text")]


def test_message_seen_again_is_no_longer_flagged_deleted(tmp_db, metadata_run):
    async def run():
        await operations.table_init_create(model_id=MODEL_ID, username=USERNAME)
        await operations.make_messages_table_changes(
            [message("text")], model_id=MODEL_ID, username=USERNAME
        )
        await mark_message_as_deleted([901], model_id=MODEL_ID, username=USERNAME)
        assert await get_deleted_messages_ids(model_id=MODEL_ID, username=USERNAME) == {901}
        await operations.make_messages_table_changes(
            [message("text")], model_id=MODEL_ID, username=USERNAME
        )
        return await get_deleted_messages_ids(model_id=MODEL_ID, username=USERNAME)

    assert asyncio.run(run()) == set()
    assert rows(tmp_db, "messages", ["post_id", "is_deleted"]) == [(901, 0)]


def test_message_seen_again_on_a_normal_run_is_no_longer_flagged_deleted(
    tmp_db, monkeypatch
):
    # the same as above without --metadata (#323)
    real = settings.get_settings()

    class Stub(SimpleNamespace):
        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(settings, "get_settings", lambda: Stub(metadata=None))

    async def run():
        await operations.table_init_create(model_id=MODEL_ID, username=USERNAME)
        await operations.make_messages_table_changes(
            [message("text")], model_id=MODEL_ID, username=USERNAME
        )
        await mark_message_as_deleted([901], model_id=MODEL_ID, username=USERNAME)
        # the messages scan, which got the message from the API again
        await operations.make_messages_table_changes(
            [message("text")], model_id=MODEL_ID, username=USERNAME, from_api=True
        )
        return await get_deleted_messages_ids(model_id=MODEL_ID, username=USERNAME)

    assert asyncio.run(run()) == set()
    assert rows(tmp_db, "messages", ["post_id", "is_deleted"]) == [(901, 0)]


# the insert a scan makes for what it read as missing (#657)
NEW_ROW_WRITES = {
    "posts": lambda who: posts.write_post_table([scene.post(1)], **who),
    "messages": lambda who: messages.write_messages_table([scene.message(1)], **who),
    "stories": lambda who: stories.write_stories_table([scene.story(1)], **who),
    "labels": lambda who: labels.write_labels_table(
        SimpleNamespace(label_id=7, name="label", type="custom"), [scene.post(1)], **who
    ),
    "medias": lambda who: media.write_media_table_via_api_batch(
        [scene.item(1, 1)], **who
    ),
}


@pytest.mark.parametrize("table", list(NEW_ROW_WRITES))
def test_a_row_another_run_saved_first_is_not_an_error(tmp_db, table):
    # two runs both read the row as missing; the second insert finds it there
    who = dict(model_id=MODEL_ID, username=USERNAME)

    async def run():
        await operations.table_init_create(**who)
        for _ in range(2):
            written = NEW_ROW_WRITES[table](who)
            if inspect.isawaitable(written):
                await written

    asyncio.run(run())
    assert rows(tmp_db, table, ["post_id"]) == [(1,)]


@pytest.mark.parametrize("where", ["read", "swap"])
def test_upgrade_keeps_write_lock_through_schema_flag(tmp_path, monkeypatch, where):
    db = tmp_path / "user_data.db"
    async def upgrade(new=False):
        if new:
            await new_database(db)
        await modify_tables(db_path=db, new_db=new)

    asyncio.run(upgrade(new=True))
    with contextlib.closing(sqlite3.connect(db)) as setup, setup:
        setup.execute("DELETE FROM schema_flags WHERE flag_name='media_bool_changes'")
        setup.execute("INSERT INTO medias(media_id, post_id, model_id) VALUES (1, 10, 11)")

    insert_sql = "INSERT INTO medias(media_id, post_id, model_id) VALUES (2, 20, 11)"
    name = "get_all_medias_transition" if where == "read" else "replace_media_table"
    original = getattr(media, name)
    attempts = []

    async def try_another_writer(*args, **kwargs):
        result = await original(*args, **kwargs)
        with contextlib.closing(sqlite3.connect(db, timeout=0)) as writer, writer:
            try:
                writer.execute(insert_sql)
            except sqlite3.OperationalError as error:
                assert error.sqlite_errorcode == sqlite3.SQLITE_BUSY
                attempts.append("blocked")
            else:
                attempts.append("committed")
        return result

    monkeypatch.setattr(media, name, try_another_writer)
    asyncio.run(upgrade())
    assert attempts == ["blocked"]
    with contextlib.closing(sqlite3.connect(db, timeout=0)) as writer, writer:
        writer.execute(insert_sql)
    assert rows(db, "medias", ["media_id"]) == [(1,), (2,)]
    assert "media_bool_changes" in others.get_schema_changes(db_path=db)


def test_an_inner_rollback_fails_the_whole_upgrade(tmp_path):
    import ofscraper.db.operations_.wrapper as wrapper

    db = tmp_path / "user_data.db"
    asyncio.run(new_database(db))

    @wrapper.operation_wrapper_async
    def add_then_undo(conn=None, **kwargs):
        with contextlib.closing(conn.cursor()) as cur:
            cur.execute("INSERT INTO medias(media_id, post_id, model_id) VALUES (1, 10, 11)")
        # a step that catches its own error and rolls back
        conn.rollback()

    @wrapper.operation_wrapper_async
    def add(conn=None, **kwargs):
        conn.execute("INSERT INTO medias(media_id, post_id, model_id) VALUES (2, 20, 11)")

    async def steps():
        await add_then_undo(db_path=db)
        await add(db_path=db)

    with pytest.raises(RuntimeError, match="rolled back"):
        asyncio.run(wrapper.atomic_upgrade(steps, None, None, db))
    # nothing after the rollback was committed on its own
    assert rows(db, "medias", ["media_id"]) == []


def test_waiting_on_the_database_worker_inside_an_upgrade_fails_fast(tmp_path):
    import ofscraper.db.operations_.wrapper as wrapper

    db = tmp_path / "user_data.db"
    asyncio.run(new_database(db))

    async def steps():
        # work sent straight to the one database thread, which is busy
        # running this upgrade: it would wait forever
        await asyncio.get_running_loop().run_in_executor(wrapper._DB_POOL, lambda: None)

    async def bounded():
        await asyncio.wait_for(wrapper.atomic_upgrade(steps, None, None, db), 10)

    with pytest.raises(RuntimeError, match="database worker"):
        asyncio.run(bounded())


def test_model_id_rebuild_keeps_every_row_and_column(tmp_path):
    db = tmp_path / "user_data.db"

    async def run():
        await new_database(db)
        insert(db, "products", PRODUCT_COLS, without_model_id(PRODUCT_COLS, PRODUCTS))
        insert(db, "others", OTHER_COLS, without_model_id(OTHER_COLS, OTHERS))
        insert(db, "messages", MESSAGE_COLS, without_model_id(MESSAGE_COLS, MESSAGES))
        await modify_tables(db_path=db)

    asyncio.run(run())
    assert rows(db, "products", PRODUCT_COLS) == PRODUCTS
    assert rows(db, "others", OTHER_COLS) == OTHERS
    assert rows(db, "messages", MESSAGE_COLS) == MESSAGES


def test_failed_rebuild_leaves_the_old_table_untouched(tmp_path, monkeypatch):
    db = tmp_path / "user_data.db"

    async def duplicate_rows(**kwargs):
        # two rows with the same (post_id, model_id) break the new table's unique key
        return [dict(zip(OTHER_COLS, OTHERS[0]))] * 2

    async def run():
        await new_database(db)
        insert(db, "others", OTHER_COLS, OTHERS)
        monkeypatch.setattr(others, "get_all_others_transition", duplicate_rows)
        with pytest.raises(sqlite3.IntegrityError):
            await others.rebuild_others_table(db_path=db)

    asyncio.run(run())
    assert rows(db, "others", OTHER_COLS) == OTHERS


def tables(db):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return sorted(
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        )


def test_failed_rebuild_on_a_plain_connection_leaves_no_trace(tmp_path):
    db = tmp_path / "user_data.db"
    asyncio.run(new_database(db))
    insert(db, "others", OTHER_COLS, OTHERS)
    before = tables(db)
    duplicate = [OTHERS[0], OTHERS[0]]
    with contextlib.closing(sqlite3.connect(db)) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            rebuild.replace_table(
                conn, "others", others.otherCreate, others.othersInsert, duplicate
            )
    assert tables(db) == before
    assert rows(db, "others", OTHER_COLS) == OTHERS


def test_failed_download_update_rolls_back_the_api_fields(tmp_path):
    db = tmp_path / "user_data.db"
    who = dict(model_id=MODEL_ID, db_path=db)
    asyncio.run(new_database(db))
    item = scene.item(18, 11, preview=1, linked=0)
    media.write_media_table_via_api_batch([item], **who)
    cols = ["api_type", "media_type", "preview", "linked", "downloaded"]
    assert rows(db, "medias", cols) == [("Timeline", "Images", 1, 0, None)]
    item.responsetype = "archived"
    media.update_media_table_via_api_batch([item], **who)
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER stop_write BEFORE UPDATE OF downloaded ON medias "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
    item.responsetype = "pinned"
    with pytest.raises(sqlite3.IntegrityError, match="test failure"):
        asyncio.run(media.mark_media_as_downloaded(item, downloaded=True, **who))
    assert rows(db, "medias", cols) == [("Archived", "Images", 1, 0, None)]


def test_rebuild_keeps_views_on_the_table_working(tmp_path):
    db = tmp_path / "user_data.db"

    async def run():
        await new_database(db)
        insert(db, "others", OTHER_COLS, without_model_id(OTHER_COLS, OTHERS))
        with contextlib.closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE VIEW others_view AS SELECT post_id FROM others")
            conn.commit()
        await others.rebuild_others_table(db_path=db)

    asyncio.run(run())
    assert rows(db, "others", OTHER_COLS) == OTHERS
    assert rows(db, "others_view", ["post_id"]) == [(601,), (602,)]
    assert "others_rebuild_new" not in tables(db)


def columns(db, table):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return [r[1] for r in conn.execute(f"PRAGMA table_info('{table}')")]


def seed(db, table):
    _, cols, data, _, _ = REBUILT_TABLES[table]
    if table == "profiles":
        # new_database already wrote the first profile
        insert(db, table, cols, data[1:])
    else:
        insert(db, table, cols, without_model_id(cols, data))


def test_migration_rebuilds_keep_every_row_and_column(tmp_path):
    db = tmp_path / "user_data.db"

    async def run():
        await new_database(db)
        for table in REBUILT_TABLES:
            seed(db, table)
        before = {table: columns(db, table) for table in REBUILT_TABLES}
        await modify_tables(db_path=db)
        return before

    before = asyncio.run(run())
    for table, (_, cols, data, _, _) in REBUILT_TABLES.items():
        assert rows(db, table, cols) == sorted(data), table
        assert columns(db, table) == before[table], table
    assert not [name for name in tables(db) if name.endswith("_rebuild_new")]


@pytest.mark.parametrize("table", list(REBUILT_TABLES))
def test_failed_rebuild_keeps_the_old_table_and_rows(tmp_path, monkeypatch, table):
    db = tmp_path / "user_data.db"
    module, cols, data, read, bad = REBUILT_TABLES[table]

    async def good_then_bad_rows(**kwargs):
        # the first row copies, the second makes the insert fail partway
        return [dict(zip(cols, data[0])), dict(zip(cols, bad))]

    async def run():
        await new_database(db)
        await modify_tables(db_path=db)
        seed(db, table)
        monkeypatch.setattr(module, read, good_then_bad_rows)
        with pytest.raises(sqlite3.IntegrityError):
            await REBUILDS[table](db)

    asyncio.run(run())
    assert table in tables(db)
    expected = sorted(data) if table == "profiles" else without_model_id(cols, data)
    assert rows(db, table, cols) == sorted(expected)
    assert f"{table}_rebuild_new" not in tables(db)


def test_merge_copies_products_others_and_messages(tmp_path, monkeypatch):
    old_db = tmp_path / "old" / "creator" / "user_data.db"
    new_db = tmp_path / "new" / "user_data.db"
    old_db.parent.mkdir(parents=True)

    def fail(e):
        raise e if isinstance(e, BaseException) else AssertionError(e)

    monkeypatch.setattr(merge.log, "traceback_", fail, raising=False)

    async def run():
        await new_database(old_db)
        await modify_tables(db_path=old_db)
        insert(old_db, "products", PRODUCT_COLS, PRODUCTS)
        insert(old_db, "others", OTHER_COLS, OTHERS)
        insert(old_db, "messages", MESSAGE_COLS, MESSAGES)
        return await merge.MergeDatabase()(tmp_path / "old", new_db)

    failures, success, empty = asyncio.run(run())
    assert failures == []
    assert [model for model, _ in success] == [MODEL_ID]
    assert rows(new_db, "products", PRODUCT_COLS) == PRODUCTS
    assert rows(new_db, "others", OTHER_COLS) == OTHERS
    assert rows(new_db, "messages", MESSAGE_COLS) == MESSAGES


# every table merge.COPIED_TABLES copies, with its columns and rows
COPIED = {
    "labels": (LABEL_COLS, LABELS),
    "posts": (POST_COLS, POSTS),
    "products": (PRODUCT_COLS, PRODUCTS),
    "others": (OTHER_COLS, OTHERS),
    "stories": (STORY_COLS, STORIES),
    "livestreams": (
        ["stream_id", "text", "price", "paid", "created_at", "finished_at",
         "duration", "views_count", "model_id"],
        [(70, "one", 10, 1, "2026-01-01", "2026-01-02", 60, 5, MODEL_ID),
         (71, "", 0, 1, "2026-01-03", None, None, None, MODEL_ID)],
    ),
    "livestream_tips": (
        ["stream_id", "tip_id", "amount", "created_at", "model_id"],
        [(70, "5", 4.99, "2026-01-01", MODEL_ID), (70, "6", 20.0, "2026-01-01", MODEL_ID)],
    ),
    "livestream_viewers": (
        ["stream_id", "created_at", "viewers", "model_id"],
        [(70, "2026-01-01", 30, MODEL_ID), (70, "2026-01-02", 31, MODEL_ID)],
    ),
    "livestream_goals": (
        ["stream_id", "created_at", "text", "goal", "progress", "model_id"],
        [(70, "2026-01-01", "camera", 500.0, 0.0, MODEL_ID), (70, "2026-01-02", "camera", 500.0, 310.5, MODEL_ID)],
    ),
    "messages": (MESSAGE_COLS, MESSAGES),
}


def test_merge_again_copies_only_the_rows_the_target_lacks(tmp_path, monkeypatch):
    assert set(COPIED) == set(merge.COPIED_TABLES)
    old_db = tmp_path / "old" / "creator" / "user_data.db"
    new_db = tmp_path / "new" / "user_data.db"
    old_db.parent.mkdir(parents=True)

    def fail(e):
        raise e if isinstance(e, BaseException) else AssertionError(e)

    monkeypatch.setattr(merge.log, "traceback_", fail, raising=False)

    async def run():
        await new_database(old_db)
        await modify_tables(db_path=old_db)
        for table, (cols, data) in COPIED.items():
            # the target gets the first row from the first merge
            insert(old_db, table, cols, data[:1])
        first = await merge.MergeDatabase()(tmp_path / "old", new_db)
        for table, (cols, data) in COPIED.items():
            insert(old_db, table, cols, data[1:])
        # a new merge reads what the target has: only the second rows are new,
        # and copying a first row again would break the table's unique key
        second = await merge.MergeDatabase()(tmp_path / "old", new_db)
        return first, second

    for failures, success, _ in asyncio.run(run()):
        assert failures == []
        assert [model for model, _ in success] == [MODEL_ID]
    for table, (cols, data) in COPIED.items():
        assert rows(new_db, table, cols) == sorted(data), table
