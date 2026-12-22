r"""

 _______  _______         _______  _______  _______  _______  _______  _______  _______
(  ___  )(  ____ \       (  ____ \(  ____ \(  ____ )(  ___  )(  ____ )(  ____ \(  ____ )
| (   ) || (    \/       | (    \/| (    \/| (    )|| (   ) || (    )|| (    \/| (    )|
| |   | || (__     _____ | (_____ | |      | (____)|| (___) || (____)|| (__    | (____)|
| |   | ||  __)   (_____)(_____  )| |      |     __)|  ___  ||  _____)|  __)   |     __)
| |   | || (                   ) || |      | (\ (   | (   ) || (      | (      | (\ (
| (___) || )             /\____) || (____/\| ) \ \__| )   ( || )      | (____/\| ) \ \__
(_______)|/              \_______)(_______/|/   \__/|/     \||/       (_______/|/   \__/

"""

import contextlib
import logging
import os
import pathlib
import sqlite3
import tempfile

import arrow

import ofscraper.classes.placeholder as placeholder
import ofscraper.db.operations_.wrapper as wrapper
import ofscraper.utils.cache.cache as cache
import ofscraper.utils.of_env.of_env as of_env
from ofscraper.db.difference import get_group_difference

log = logging.getLogger("shared")


def restore_backup_transition(backup, model_id, username, db_path=None, **kwargs):
    database = db_path or placeholder.databasePlaceholder().databasePathHelper(
        model_id, username
    )
    _copy_database(backup, database)
    log.debug(f"restored {database} from {backup}")


def create_backup_transition(model_id=None, username=None, db_path=None, **kwargs):

    if (
        len(get_group_difference(model_id=model_id, username=username, db_path=db_path))
        > 0
    ):
        log.info("creating a backup before transition")
        backup_name = (
            f"old_schema_{model_id}_{arrow.now().float_timestamp}_db_backup.db"
            if model_id
            else "old_schema_db_backup.db"
        )
        new_backup_path = create_backup(
            model_id, username, backup=backup_name, db_path=db_path
        )
        log.info(f"transition backup created at {new_backup_path}")
        return new_backup_path


def _copy_database(source, destination):
    """Copy committed pages through SQLite so an open WAL is included."""
    uri = wrapper._read_only_uri(pathlib.Path(source).resolve())
    # wait for a busy database as other database work does
    wait = of_env.getattr("DATABASE_TIMEOUT")
    with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=wait)) as reader:
        with contextlib.closing(sqlite3.connect(destination, timeout=wait)) as writer:
            reader.backup(writer)


def _snapshot(database, destination):
    """Keep the previous backup until the replacement passes SQLite's checks."""
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        staged = pathlib.Path(staging) / "snapshot.db"
        _copy_database(database, staged)
        with contextlib.closing(sqlite3.connect(staged)) as conn:
            # The backup must be readable as a single file.
            conn.execute("PRAGMA journal_mode=DELETE")
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("SQLite backup failed its integrity check")
        staged.replace(destination)


def _periodic_snapshot(database, destination):
    """A routine copy. One that can't be made doesn't stop the run: the
    earlier backup stays, and the next run tries again."""
    try:
        _snapshot(database, destination)
    except sqlite3.Error as E:
        log.warning(
            f"Couldn't back up {database}, so its earlier backup (if any) is kept: {E}"
        )
        return False
    return True


def media_labelled_in_backups(database_path, label):
    """(media_id, model_id) of the rows saved as downloaded with media type
    `label` in the automatic backups (`user_data_copy_N.db`, `old_schema_*`)
    beside the database. The backups are only read; one that can't be read is
    skipped."""
    folder = pathlib.Path(database_path).parent / "backup"
    found = set()
    if not folder.is_dir():
        return found
    backups = sorted(
        {*folder.glob("user_data_copy_*.db"), *folder.glob("old_schema_*.db")}
    )
    for path in backups:
        # immutable: no lock, no -wal or -shm file left beside the backup.
        # The address is made as for any read-only database: Path.as_uri()
        # gives one SQLite can't open for a network path
        uri = f"{wrapper._read_only_uri(path.resolve())}&immutable=1"
        try:
            with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
                columns = {
                    row[1] for row in conn.execute("PRAGMA table_info('medias')")
                }
                if not {"media_id", "model_id", "media_type", "downloaded"} <= columns:
                    continue
                found.update(
                    conn.execute(
                        "SELECT DISTINCT media_id, model_id FROM medias"
                        " WHERE media_type = ? AND downloaded = 1"
                        " AND media_id IS NOT NULL",
                        [label],
                    ).fetchall()
                )
        except sqlite3.Error as E:
            log.debug(f"skipped backup {path}: {E}")
    return found


def create_backup(model_id, username, backup=None, db_path=None, **kwargs):
    database_path = db_path or placeholder.databasePlaceholder().databasePathHelper(
        model_id, username
    )
    database_copy = None
    now = arrow.now().float_timestamp
    last = cache.get(f"{username}_{model_id}_db_backup", default=None)
    if last is None and not backup:
        last, _ = placeholder.databasePlaceholder.latest_backup(database_path)
    if backup:
        database_copy = database_path.parent / "backup" / f"{backup}"
        database_copy.parent.mkdir(parents=True, exist_ok=True)
        _snapshot(database_path, database_copy)
    elif now - last > of_env.getattr("DBINTERVAL") and database_path.exists():
        database_copy = placeholder.databasePlaceholder().databasePathCopyHelper(
            model_id, username
        )
        database_copy.parent.mkdir(parents=True, exist_ok=True)
        if not _periodic_snapshot(database_path, database_copy):
            return None
        cache.set(f"{username}_{model_id}_db_backup", now)
    elif (
        not pathlib.Path(database_path.parent / "backup").exists()
        or len(list(pathlib.Path(database_path.parent / "backup").iterdir())) == 0
    ):
        database_copy = placeholder.databasePlaceholder().databasePathCopyHelper(
            model_id, username
        )
        database_copy.parent.mkdir(parents=True, exist_ok=True)
        if not _periodic_snapshot(database_path, database_copy):
            return None
        cache.set(f"{username}_{model_id}_db_backup", now)

    if database_copy is not None:
        # copy_path keeps the source's time, and latest_backup reads the
        # schedule and rotation slot from the copies' times
        os.utime(database_copy, None)
    return database_copy
