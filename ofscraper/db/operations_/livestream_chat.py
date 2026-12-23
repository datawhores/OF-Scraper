"""What the recorded livestreams brought in: each tip's amount and time, and the viewers each minute. No names."""

import contextlib

import ofscraper.db.operations_.wrapper as wrapper
import ofscraper.db.utils.columns as db_columns
import ofscraper.db.utils.rebuild as rebuild

tipsCreate = """
CREATE TABLE IF NOT EXISTS livestream_tips (
    id INTEGER NOT NULL,
    stream_id INTEGER NOT NULL,
    tip_id VARCHAR NOT NULL,
    amount REAL,
    created_at TIMESTAMP,
    model_id INTEGER,
    PRIMARY KEY (id),
    UNIQUE (stream_id,tip_id,model_id)
)
"""
viewersCreate = """
CREATE TABLE IF NOT EXISTS livestream_viewers (
    id INTEGER NOT NULL,
    stream_id INTEGER NOT NULL,
    created_at TIMESTAMP NOT NULL,
    viewers INTEGER,
    model_id INTEGER,
    PRIMARY KEY (id),
    UNIQUE (stream_id,created_at,model_id)
)
"""
tipsInsert = """INSERT INTO livestream_tips(
stream_id,tip_id,amount,created_at,model_id)
VALUES (?,?,?,?,?)"""
viewersInsert = """INSERT INTO livestream_viewers(
stream_id,created_at,viewers,model_id)
VALUES (?,?,?,?)"""
_TIPS = ("stream_id", "tip_id", "amount", "created_at", "model_id")
_VIEWERS = ("stream_id", "created_at", "viewers", "model_id")
TIPS = rebuild.TableSpec("livestream_tips", tipsCreate, tipsInsert, _TIPS, keys=_TIPS)
VIEWERS = rebuild.TableSpec("livestream_viewers", viewersCreate, viewersInsert, _VIEWERS, keys=_VIEWERS)


@wrapper.operation_wrapper_async
def create_livestream_chat_tables(conn=None, **kwargs):
    with contextlib.closing(conn.cursor()) as cur:
        cur.execute(tipsCreate)
        cur.execute(viewersCreate)
        conn.commit()


@wrapper.operation_wrapper_async
def save_livestream_chat(stream_id, tips, viewers, model_id=None, conn=None, **kwargs):
    """Save ``tips`` as (id, amount, when) and ``viewers`` as (minute, most); what's there already stays."""
    with contextlib.closing(conn.cursor()) as cur:
        cur.executemany(
            tipsInsert + " ON CONFLICT DO NOTHING;",
            [(stream_id, tip_id, amount, wrapper.date_value(conn, when), model_id) for tip_id, amount, when in tips],
        )
        cur.executemany(
            viewersInsert + " ON CONFLICT DO NOTHING;",
            [(stream_id, wrapper.date_value(conn, when), most, model_id) for when, most in viewers],
        )
        conn.commit()


def _rows(conn, spec, model_id):
    with contextlib.closing(conn.cursor()) as cur:
        creator, params = db_columns.creator_filter(cur, spec.name, model_id, "WHERE")
        cur.execute(
            f"SELECT {', '.join(spec.keys)} FROM {spec.name}{creator} ORDER BY stream_id, created_at, id", params
        )
        return [dict(row) for row in cur.fetchall()]


@wrapper.operation_wrapper_async
def get_livestream_tips(model_id=None, conn=None, **kwargs) -> list:
    """The tips heard during the creator's recorded streams, oldest first."""
    return _rows(conn, TIPS, model_id)


@wrapper.operation_wrapper_async
def get_livestream_viewers(model_id=None, conn=None, **kwargs) -> list:
    """The most viewers in each minute of the creator's recorded streams, oldest first."""
    return _rows(conn, VIEWERS, model_id)


@wrapper.operation_wrapper_async
def get_all_livestream_tips_transition(conn=None, database_model=None, **kwargs) -> list:
    return rebuild.read_transition(conn, TIPS, database_model)


@wrapper.operation_wrapper_async
def get_all_livestream_viewers_transition(conn=None, database_model=None, **kwargs) -> list:
    return rebuild.read_transition(conn, VIEWERS, database_model)


def _write(conn, spec, rows):
    with contextlib.closing(conn.cursor()) as cur:
        cur.executemany(spec.insert, rebuild.transition_rows(spec, rows))
        conn.commit()


@wrapper.operation_wrapper_async
def write_livestream_tips_table_transition(inputData, conn=None, **kwargs):
    _write(conn, TIPS, inputData)


@wrapper.operation_wrapper_async
def write_livestream_viewers_table_transition(inputData, conn=None, **kwargs):
    _write(conn, VIEWERS, inputData)
