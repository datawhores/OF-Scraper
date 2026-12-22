"""Copy OF-DL's download history into the scraper's databases, so that what
OF-DL downloaded isn't downloaded again; preview unless --apply.

FOLDER is OF-DL's own folder: the one that holds __user_data__. Its files are
only read (see IMPORTING_OFDL.md). Close the scraper first.

- Creators are matched by account id. It's looked up in OF-DL's users.db and
  in the creator's own user_data.db; --id gives one that neither has.
- A media is marked downloaded only if its file is on disk with the recorded
  name and size. The files stay where they are, and that place is recorded.
- What the scraper already has is kept: a media it downloaded keeps its
  record, and a post it saved keeps its text.
- With --apply each database is copied to its backup folder first, and gets
  all of a creator's rows or none. Running it again adds nothing twice.
"""

import argparse
import asyncio
import contextlib
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import uuid
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

import ofscraper.db.creator_rows as creator_rows
import ofscraper.db.postgres as postgres
import ofscraper.sites as sites
from ofscraper.commands.creator_names import DEFAULT_DATA_DIR
from ofscraper.commands.verify import _full_path

DATABASE = "user_data.db"
OFDL_DATA = "__user_data__"
# OF-DL's name for the area; the others have the same name in both
AREAS = {"posts": "Timeline"}
COPIED = ("posts", "messages", "stories", "others", "products")
MEDIA = {"media_id", "post_id", "model_id", "directory", "filename", "size", "downloaded"}
# of a media row: which file it is on this disk is worked out, not copied
FILE = {"directory", "filename", "size", "downloaded"}


def _read_only(path):
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)


def _columns(conn, table):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _rows(conn, table):
    """A table's rows as dicts; none if there is no such table."""
    columns = _columns(conn, table)
    if not columns:
        return []
    return [dict(zip(columns, row)) for row in conn.execute(f"SELECT * FROM {table}")]


def _id(value):
    """An account id as a number, or None for anything else."""
    text = str(value or "").strip()
    return int(text) if text.isascii() and text.isdigit() and int(text) else None


def _date(saved):
    """OF-DL's date as the scraper saves one. It has no offset: it's UTC."""
    try:
        when = datetime.datetime.fromisoformat(str(saved).strip())
    except ValueError:
        return saved
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when.astimezone(datetime.timezone.utc).isoformat()


# --- what OF-DL has ---


def ofdl_root(folder):
    """The folder OF-DL ran in, which its recorded folders start from."""
    folder = Path(os.path.abspath(folder))
    for parent in (folder, *folder.parents):
        if parent.name == OFDL_DATA:
            return parent.parent
    return folder


def usernames(root):
    """{username: {ids}} from every users.db"""
    found = defaultdict(set)
    for path in sorted(root.rglob("users.db")):
        # one that can't be read leaves its creators without an id, which `sources` reports
        with contextlib.suppress(sqlite3.Error), closing(_read_only(path)) as conn:
            for row in _rows(conn, "users"):
                if row.get("username") and _id(row.get("user_id")):
                    found[str(row["username"]).lower()].add(_id(row["user_id"]))
    return found


def sources(folder, given):
    """({id: [(username, database)]}, [skipped]) for OF-DL's creators in `folder`."""
    known = usernames(ofdl_root(folder))
    found, skipped = defaultdict(list), []
    for path in sorted(folder.rglob(f"Metadata/{DATABASE}")):
        name = path.parent.parent.name
        ids = {given[name.lower()]} if name.lower() in given else None
        try:
            with closing(_read_only(path)) as conn:
                if not _columns(conn, "medias"):
                    raise ValueError("it has no medias table")
                if ids is None:
                    ids = known[name.lower()] | {_id(row.get("user_id")) for row in _rows(conn, "profiles")} - {None}
            if len(ids) != 1:
                raise ValueError(
                    f"OF-DL recorded {'more than one account id' if ids else 'no account id'}"
                    f" for this name; give the right one with --id {name} ID"
                )
        except (sqlite3.Error, ValueError) as error:
            skipped.append({"username": name, "database": str(path), "why": str(error)})
            continue
        found[ids.pop()].append((name, path))
    return dict(sorted(found.items())), skipped


# --- what the scraper has ---


def existing(data_dir):
    """({id: [databases]}, whether each is in a folder named by its id) for
    the OnlyFans creators in data_dir."""
    found, by_id = defaultdict(list), True
    for path in sorted(Path(data_dir).rglob(DATABASE)):
        rows = creator_rows.FileRows(path)
        try:
            if rows.site != sites.DEFAULT_SITE:
                continue
            ids = set()
            for table, column in (("models", "model_id"), ("profiles", "user_id")):
                if column in rows.columns(table):
                    ids |= {_id(value) for (value,) in rows.select(table, [column])}
        except sqlite3.Error as error:
            raise ValueError(f"{path} can't be read: {error}") from None
        finally:
            rows.close()
        for model_id in ids - {None}:
            found[model_id].append((path, len(ids - {None})))
            by_id = by_id and path.parent.name == str(model_id)
    return found, by_id


def new_database(path):
    """Make an empty database the way a scan makes a new creator's."""
    from ofscraper.commands.postgres_import import _app

    app = _app()

    async def make():
        await app.operations.create_tables(db_path=path)
        await app.transition.modify_tables(db_path=path, new_db=True, backup_labels=set())

    try:
        asyncio.run(make())
    finally:
        # that code has a thread of its own: wait until it's done with the file
        app.wrapper._DB_POOL.submit(lambda: None).result()


# --- the import ---


def _on_disk(row, root, mappings):
    """(the file's path, None), or (None, why it doesn't count)."""
    if not row.get("filename"):
        return None, "no file recorded"
    if not _id(row.get("size")):
        return None, "no size recorded"
    directory = str(row.get("directory") or "")
    if os.name != "nt" and not mappings and directory.startswith((OFDL_DATA, ".\\")):
        # recorded on Windows, and the folder is read here
        directory = directory.replace("\\", "/")
    try:
        path = Path(_full_path(directory, str(row["filename"]), root, mappings))
    except ValueError:
        return None, "recorded on another system (see --path-map)"
    try:
        size = path.stat().st_size if path.is_file() else None
    except OSError:
        size = None
    if size is None:
        return None, "not on disk"
    return (path, None) if size == _id(row["size"]) else (None, "another size on disk")


def _insert(conn, table, values):
    """Add the row unless its key is there already: whether it was added."""
    return conn.execute(
        f"INSERT OR IGNORE INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' for _ in values)})",
        list(values.values()),
    ).rowcount == 1


def _copy(conn, table, rows, model_id):
    """Add the rows of a table the scraper doesn't have: how many."""
    columns = set(_columns(conn, table)) - {"id", "model_id"}
    added = 0
    for row in rows:
        values = {k: v for k, v in row.items() if k in columns}
        if not columns or values.get("post_id") is None:
            continue
        if "created_at" in values:
            values["created_at"] = _date(values["created_at"])
        added += _insert(conn, table, {**values, "model_id": model_id})
    return added


def import_rows(conn, model_id, found, root, mappings, is_new):
    """Add OF-DL's rows for one creator to the database `conn` has open: the
    counts for the report."""
    columns = set(_columns(conn, "medias"))
    if not MEDIA <= columns:
        raise ValueError("its tables are from an old version: run the scraper on this creator once, then try again")
    report = {"media_added": 0, "marked_downloaded": 0, "already_downloaded": 0, "not_marked": Counter()}
    report.update({f"{table}_added": 0 for table in COPIED})
    media, names = [], []
    for name, path in found:
        with closing(_read_only(path)) as source:
            media.extend(_rows(source, "medias"))
            for table in COPIED:
                report[f"{table}_added"] += _copy(conn, table, _rows(source, table), model_id)
            names.extend(str(row["username"]) for row in _rows(source, "profiles") if row.get("username"))
        names.append(name)
    media = [row for row in media if _id(row.get("media_id")) and row.get("post_id") is not None]

    files, owners, why = {}, defaultdict(set), {}
    for row in media:
        media_id = _id(row["media_id"])
        path, reason = _on_disk(row, root, mappings)
        if path is not None:
            files.setdefault(media_id, (path, _id(row["size"])))
            owners[os.path.normcase(path)].add(media_id)
        elif row.get("downloaded"):
            why.setdefault(media_id, reason)
    for media_id, (path, _size) in list(files.items()):
        # one file can't be two media: which one it is isn't known
        if len(owners[os.path.normcase(path)]) > 1:
            del files[media_id]
            why[media_id] = "recorded for more than one media"

    had = {row[0] for row in conn.execute(
        "SELECT media_id FROM medias WHERE downloaded = 1 AND model_id = ?", (model_id,)
    )}
    changed = set()
    for row in media:
        date = _date(row.get("created_at"))
        area = str(row.get("api_type") or "")
        values = {
            **{k: v for k, v in row.items() if k in columns - FILE - {"id"}},
            "media_id": _id(row["media_id"]), "model_id": model_id, "downloaded": 0,
            "api_type": AREAS.get(area.lower(), area or None),
        }
        values.update({k: date for k in ("created_at", "posted_at") if k in columns})
        if _insert(conn, "medias", values):
            report["media_added"] += 1
            changed.add(values["media_id"])
    # downloaded is per media, in every post it's in, as a download saves it
    kept = sorted((columns & {"hash", "skip_permanent"}) | FILE)
    for media_id in sorted(changed & had):
        record = conn.execute(
            f"SELECT {', '.join(kept)} FROM medias WHERE media_id = ? AND model_id = ? AND downloaded = 1"
            " ORDER BY post_id", (media_id, model_id),
        ).fetchone()
        conn.execute(
            f"UPDATE medias SET {', '.join(f'{k} = ?' for k in kept)}"
            " WHERE media_id = ? AND model_id = ? AND downloaded IS NOT 1", (*record, media_id, model_id),
        )
    for media_id, (path, size) in files.items():
        if media_id in had:
            report["already_downloaded"] += 1
            continue
        conn.execute(
            "UPDATE medias SET directory = ?, filename = ?, size = ?, downloaded = 1"
            f"{', hash = NULL' if 'hash' in columns else ''} WHERE media_id = ? AND model_id = ?",
            (str(path.parent), path.name, size, media_id, model_id),
        )
        report["marked_downloaded"] += 1
    report["not_marked"] = dict(Counter(
        reason for media_id, reason in why.items() if media_id not in files and media_id not in had
    ))
    if is_new:
        conn.execute("INSERT OR IGNORE INTO models (model_id) VALUES (?)", (model_id,))
        for name in dict.fromkeys(names):
            conn.execute("INSERT OR IGNORE INTO profiles (user_id, username) VALUES (?, ?)", (model_id, name))
    return report


def _changes(report):
    return any(value for key, value in report.items() if key.endswith("_added") or key == "marked_downloaded")


def _into_existing(database, apply, *work):
    """Preview on a copy in memory; with apply, back the file up and add the
    rows in one transaction."""
    with closing(_read_only(database)) as conn, closing(sqlite3.connect(":memory:")) as copy:
        conn.backup(copy)
        report = import_rows(copy, *work, False)
    if not apply or not _changes(report):
        return report
    with closing(sqlite3.connect(database, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            backup = database.parent / "backup" / f"before_import_ofdl_{stamp}_{uuid.uuid4().hex[:6]}.db"
            backup.parent.mkdir(exist_ok=True)
            with closing(_read_only(database)) as before, closing(sqlite3.connect(backup)) as copy:
                before.backup(copy)
            report = import_rows(conn, *work, False)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return {**report, "backup": str(backup)}


def _remove_if_empty(folder):
    with contextlib.suppress(OSError):
        folder.rmdir()


def _into_new(database, apply, *work):
    """Fill a new database under another name, and give it its own only once
    it's complete. A preview makes it in the system's temporary folder."""
    from ofscraper.commands.postgres_export import BESIDE, Taken, place

    with contextlib.ExitStack() as cleanup:
        if apply and not database.parent.exists():
            database.parent.mkdir(parents=True)
            # last: gone again if the database wasn't made
            cleanup.callback(_remove_if_empty, database.parent)
        folder = database.parent if apply else Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
        unfinished = folder / f"{DATABASE}.{uuid.uuid4().hex}.partial"
        for suffix in BESIDE:
            cleanup.callback(unfinished.with_name(unfinished.name + suffix).unlink, missing_ok=True)
        new_database(unfinished)
        with closing(sqlite3.connect(unfinished)) as conn:
            with conn:
                report = import_rows(conn, *work, True)
            if conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise ValueError("the rows couldn't be moved into the file")
        if apply:
            try:
                place(unfinished, database)
            except Taken:
                raise ValueError(f"{database} appeared while this ran, and was left as it is") from None
    return report


def run(folder, data_dir, apply=False, given=None, mappings=()):
    """Import every creator OF-DL has in `folder`: the report."""
    if not Path(folder).is_dir():
        raise ValueError(f"There is no folder {folder}")
    root = ofdl_root(folder)
    found, skipped = sources(Path(folder), given or {})
    if not found and not skipped:
        raise ValueError(f"No OF-DL databases (<username>/Metadata/{DATABASE}) in {folder}")
    if not Path(data_dir).is_dir():
        raise ValueError(f"There is no folder {data_dir}: give the scraper's data folder with --data-dir")
    here, by_id = existing(data_dir)
    creators = []
    for model_id, databases in found.items():
        entry = {"model_id": model_id, "usernames": [name for name, _path in databases]}
        try:
            targets = here.get(model_id, [])
            if len(targets) > 1:
                raise ValueError(f"more than one database holds this creator: {', '.join(str(p) for p, _ in targets)}")
            if targets and targets[0][1] > 1:
                raise ValueError(f"{targets[0][0]} holds more than one creator")
            if not targets and not by_id:
                raise ValueError(
                    "the scraper has no database for this creator, and the data folder isn't laid out by id,"
                    " so where to make one isn't known: run the scraper on this creator once, then try again"
                )
            database = targets[0][0] if targets else Path(os.path.abspath(data_dir), str(model_id), DATABASE)
            into = _into_existing if targets else _into_new
            if not targets and os.path.lexists(database):
                raise ValueError(f"{database} is there already, and isn't an OnlyFans creator's with this id")
            entry.update(database=str(database), new_database=not targets)
            entry.update(into(database, apply, model_id, databases, root, mappings))
        except (sqlite3.Error, OSError, ValueError) as error:
            skipped.append({**entry, "why": str(error)})
            continue
        creators.append(entry)
    return {"applied": apply, "creators": creators, "skipped": skipped}


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog=os.path.basename(sys.argv[0]),
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("folder", type=Path, help="OF-DL's folder: the one that holds __user_data__")
    parser.add_argument("--apply", action="store_true", help="write the rows; without it, only report")
    parser.add_argument(
        "--data-dir", type=Path, default=DEFAULT_DATA_DIR,
        help="the scraper's folder of user_data.db files (default: the main profile's .data folder)",
    )
    parser.add_argument(
        "--id", nargs=2, action="append", default=[], metavar=("USERNAME", "ID"),
        help="the account id of a creator OF-DL recorded none for; repeatable",
    )
    parser.add_argument(
        "--path-map", action="append", default=[], metavar="RECORDED=HERE",
        help="read a recorded path prefix as another, for files moved since; repeatable",
    )
    args = parser.parse_args(argv)
    given = {}
    for name, number in args.id:
        if _id(number) is None:
            parser.error(f"--id needs a username and a number, got {number!r}")
        given[name.lower()] = _id(number)
    if any("=" not in item for item in args.path_map):
        parser.error("--path-map needs RECORDED=HERE")
    postgres.warn_sqlite_files("import_ofdl")
    try:
        report = run(args.folder, args.data_dir, args.apply, given,
                     [tuple(item.split("=", 1)) for item in args.path_map])
    except (sqlite3.Error, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
