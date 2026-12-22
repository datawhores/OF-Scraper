"""The recorded livestreams' details, one row per stream."""

import contextlib

import ofscraper.db.operations_.wrapper as wrapper
import ofscraper.db.utils.columns as db_columns
import ofscraper.db.utils.rebuild as rebuild

livestreamsCreate = """
CREATE TABLE IF NOT EXISTS livestreams (
    id INTEGER NOT NULL,
    stream_id INTEGER NOT NULL,
    text VARCHAR,
    price INTEGER,
    paid INTEGER,
    created_at TIMESTAMP,
    finished_at TIMESTAMP,
    duration INTEGER,
    views_count INTEGER,
    model_id INTEGER,
    PRIMARY KEY (id),
    UNIQUE (stream_id,model_id)
)
"""
livestreamsInsert = """INSERT INTO livestreams(
stream_id,text,price,paid,created_at,finished_at,duration,views_count,model_id)
VALUES (?,?,?,?,?,?,?,?,?)"""
# a stream recorded in several goes keeps one row, which gets what's known by now
livestreamsSave = (
    livestreamsInsert
    + """ ON CONFLICT (stream_id,model_id) DO UPDATE SET
text=excluded.text, price=excluded.price, paid=excluded.paid, created_at=excluded.created_at,
finished_at=COALESCE(excluded.finished_at, livestreams.finished_at),
duration=COALESCE(livestreams.duration + excluded.duration, excluded.duration, livestreams.duration),
views_count=COALESCE(excluded.views_count, livestreams.views_count);"""
)
_COLUMNS = (
    "stream_id", "text", "price", "paid", "created_at", "finished_at",
    "duration", "views_count", "model_id",
)
LIVESTREAMS = rebuild.TableSpec(
    "livestreams", livestreamsCreate, livestreamsInsert, _COLUMNS, keys=_COLUMNS
)


@wrapper.operation_wrapper_async
def create_livestreams_table(conn=None, **kwargs):
    with contextlib.closing(conn.cursor()) as cur:
        cur.execute(livestreamsCreate)
        conn.commit()


@wrapper.operation_wrapper_async
def save_livestream(
    stream_id, text, price, paid, created_at, finished_at,
    duration=None, views_count=None, model_id=None, conn=None, **kwargs
):
    """Save what's known of a stream after recording it. ``duration`` is what was recorded
    this time, in seconds: it's added to what was recorded of the stream before."""
    with contextlib.closing(conn.cursor()) as cur:
        cur.execute(
            livestreamsSave,
            [
                stream_id,
                text,
                price,
                paid,
                wrapper.date_value(conn, created_at),
                wrapper.date_value(conn, finished_at),
                duration,
                views_count,
                model_id,
            ],
        )
        conn.commit()


@wrapper.operation_wrapper_async
def get_livestreams(model_id=None, conn=None, **kwargs) -> list:
    """The creator's streams, oldest first."""
    with contextlib.closing(conn.cursor()) as cur:
        creator, params = db_columns.creator_filter(cur, "livestreams", model_id, "WHERE")
        cur.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM livestreams{creator} ORDER BY stream_id", params
        )
        return [dict(row) for row in cur.fetchall()]


@wrapper.operation_wrapper_async
def get_all_livestreams_transition(conn=None, database_model=None, **kwargs) -> list:
    return rebuild.read_transition(conn, LIVESTREAMS, database_model)


@wrapper.operation_wrapper_async
def write_livestreams_table_transition(inputData, conn=None, **kwargs):
    with contextlib.closing(conn.cursor()) as cur:
        cur.executemany(livestreamsInsert, rebuild.transition_rows(LIVESTREAMS, inputData))
        conn.commit()
