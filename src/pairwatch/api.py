"""A read-only HTTP API over the stored history, and the dashboard that uses it.

Everything here reads, so the API needs no login. It is meant to be given a
read-only connection pool (`open_pool(url, read_only=True)`), which makes
PostgreSQL itself refuse a write. Inputs are still validated.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import psycopg
from fastapi import FastAPI, HTTPException, Query, Response
from fastapi import Path as PathParam
from fastapi.staticfiles import StaticFiles
from psycopg_pool import ConnectionPool

from . import __version__, store

WEB_DIR = Path(__file__).resolve().parent / "web"

# Chain ids and addresses are short runs of letters, digits and a few marks.
SAFE = r"^[A-Za-z0-9._:\-]{1,120}$"
Chain = Annotated[str, PathParam(pattern=SAFE)]
Address = Annotated[str, PathParam(pattern=SAFE)]

# The data only changes when a run finishes, so a short cache is safe.
CACHE = "public, max-age=15"


def plain(value: Any) -> Any:
    """Make a database row safe for JSON. Money stays exact, as a string."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


def create_app(pool: ConnectionPool) -> FastAPI:
    app = FastAPI(
        title="pairwatch",
        version=__version__,
        description="Read-only access to tracked DEX pairs, their history and scores.",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )

    @contextmanager
    def reader() -> Iterator[psycopg.Connection]:
        with pool.connection() as conn:
            yield conn

    @app.get("/api/health")
    def health() -> dict[str, str]:
        with reader() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    @app.get("/api/stats")
    def stats(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = CACHE
        with reader() as conn:
            return plain(store.stats(conn))

    @app.get("/api/pairs")
    def pairs(
        response: Response,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        chain: Annotated[str | None, Query(pattern=SAFE)] = None,
        min_score: Annotated[int, Query(ge=0, le=100)] = 0,
        hide_flagged: bool = False,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = CACHE
        with reader() as conn:
            rows = store.top_pairs(
                conn, limit=limit, chain_id=chain, min_score=min_score, hide_flagged=hide_flagged
            )
        return {"pairs": plain(rows)}

    @app.get("/api/pairs/{chain}/{address}")
    def pair(
        response: Response,
        chain: Chain,
        address: Address,
        history: Annotated[int, Query(ge=1, le=2000)] = 500,
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = CACHE
        with reader() as conn:
            found = store.get_pair(conn, chain, address)
            if found is None:
                raise HTTPException(status_code=404, detail="No such pair.")
            snapshots = store.pair_history(conn, chain, address, limit=history)
        return {"pair": plain(found), "history": plain(snapshots)}

    @app.get("/api/runs")
    def runs(
        response: Response, limit: Annotated[int, Query(ge=1, le=100)] = 20
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = CACHE
        with reader() as conn:
            return {"runs": plain(store.recent_runs(conn, limit=limit))}

    @app.middleware("http")
    async def security_headers(request, call_next):  # noqa: ANN001, ANN202
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.url.path.startswith("/api/docs"):
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; object-src 'none'; "
                "base-uri 'none'; frame-ancestors 'none'",
            )
        return response

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app
