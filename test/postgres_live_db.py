"""Per-worker PostgreSQL database isolation for parallel pytest-xdist runs.

Live PostgreSQL tests run DDL including ``ALTER DATABASE`` and read database
catalogues, so each xdist worker (``gw0``, ``gw1``, ...) gets its own throwaway
database derived from ``OFSC_TEST_POSTGRES_URL`` and drops it on exit.
"""

import atexit
import os
import re
import urllib.parse

_WORKER_URL = None


def _worker_db_url(base_url: str, worker: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(base_url)
    base_db = (parts.path or "/ofscraper_test").lstrip("/") or "ofscraper_test"
    safe_worker = re.sub(r"[^a-zA-Z0-9_]", "_", worker)
    suffix = f"_{safe_worker}"
    if base_db.endswith(suffix):
        return base_url, base_db
    worker_db = f"{base_db}{suffix}"
    new_url = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, f"/{worker_db}", parts.query, parts.fragment)
    )
    return new_url, worker_db


def ensure_worker_postgres_url(connect_fn=None) -> str:
    """Return ``OFSC_TEST_POSTGRES_URL``, isolated to a per-worker database
    when running under ``pytest-xdist``."""
    global _WORKER_URL
    raw = os.environ.get("OFSC_TEST_POSTGRES_URL", "")
    if not raw:
        return ""
    worker = os.environ.get("PYTEST_XDIST_WORKER", "")
    if not worker or worker == "master":
        return raw
    if _WORKER_URL is not None:
        return _WORKER_URL

    worker_url, worker_db = _worker_db_url(raw, worker)
    if worker_url == raw:
        _WORKER_URL = raw
        return raw

    if connect_fn is None:
        import psycopg

        connect_fn = psycopg.connect

    with connect_fn(raw, autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (worker_db,)
        ).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{worker_db}"')

    def _cleanup():
        try:
            import ofscraper.db.postgres as postgres

            postgres.POSTGRES.shutdown()
        except Exception:
            pass
        try:
            with connect_fn(raw, autocommit=True) as conn:
                conn.execute(f'DROP DATABASE IF EXISTS "{worker_db}" WITH (FORCE)')
        except Exception:
            pass

    atexit.register(_cleanup)
    os.environ["OFSC_TEST_POSTGRES_URL"] = worker_url
    _WORKER_URL = worker_url
    return worker_url
