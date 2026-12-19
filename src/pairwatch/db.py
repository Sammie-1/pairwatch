"""Connecting to PostgreSQL and applying migrations."""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_PACKAGED = Path(__file__).resolve().parent / "migrations"
MIGRATIONS_DIR = (
    _PACKAGED if _PACKAGED.is_dir() else Path(__file__).resolve().parents[2] / "migrations"
)
LOCAL_DATA_DIR = Path(__file__).resolve().parents[2] / ".pgdata"

# Keeps two migrators, and two pipeline runs, from working at the same time.
MIGRATE_LOCK = 7302001
INGEST_LOCK = 7302002


def database_url() -> str:
    """The configured database, or a local PostgreSQL started on demand."""
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    try:
        import pgserver
    except ImportError as error:
        raise RuntimeError(
            "Set DATABASE_URL, or install the dev extras to use a local PostgreSQL."
        ) from error
    return pgserver.get_server(LOCAL_DATA_DIR, cleanup_mode="stop").get_uri()


def _read_only(conn: psycopg.Connection) -> None:
    conn.read_only = True


def open_pool(url: str, *, max_size: int = 5, read_only: bool = False) -> ConnectionPool:
    """A pool of connections. With read_only, PostgreSQL itself refuses any write."""
    pool = ConnectionPool(
        url,
        min_size=1,
        max_size=max_size,
        kwargs={"row_factory": dict_row},
        configure=_read_only if read_only else None,
        # Hosted databases drop idle connections; test each one before lending it.
        check=ConnectionPool.check_connection,
        open=False,
    )
    pool.open(wait=True, timeout=30)
    return pool


def connect(url: str) -> psycopg.Connection:
    return psycopg.connect(url, row_factory=dict_row)


def migrate(conn: psycopg.Connection, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply any migration not yet recorded. Returns the names it applied."""
    applied: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATE_LOCK,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        done = {row["name"] for row in conn.execute("SELECT name FROM schema_migrations")}
        for path in sorted(directory.glob("*.sql")):
            if path.name in done:
                continue
            conn.execute(path.read_text(encoding="utf-8"))  # type: ignore[arg-type]
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
    return applied
