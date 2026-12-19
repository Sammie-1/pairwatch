"""Every SQL statement the pipeline runs lives here."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from .models import Discovery, PairData
from .scoring import Previous, Score


def start_run(conn: psycopg.Connection, now: datetime) -> int:
    row = conn.execute(
        "INSERT INTO ingest_runs (started_at, status) VALUES (%s, 'running') RETURNING id",
        (now,),
    ).fetchone()
    assert row is not None
    return int(row["id"])


def finish_run(
    conn: psycopg.Connection,
    run_id: int,
    *,
    now: datetime,
    status: str,
    counts: dict[str, int],
    errors: list[str],
) -> None:
    conn.execute(
        """
        UPDATE ingest_runs
           SET finished_at = %s, status = %s, tokens_discovered = %s, tokens_new = %s,
               tokens_checked = %s, snapshots_written = %s, records_skipped = %s, errors = %s
         WHERE id = %s
        """,
        (
            now,
            status,
            counts.get("tokens_discovered", 0),
            counts.get("tokens_new", 0),
            counts.get("tokens_checked", 0),
            counts.get("snapshots_written", 0),
            counts.get("records_skipped", 0),
            Jsonb(errors),
            run_id,
        ),
    )


def upsert_tokens(conn: psycopg.Connection, found: list[Discovery], now: datetime) -> int:
    """Record tokens. Returns how many were new. A boost total never goes down."""
    new = 0
    for item in found:
        row = conn.execute(
            """
            INSERT INTO tokens (chain_id, address, first_seen_at, last_seen_at,
                                has_profile, boost_total)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (chain_id, address) DO UPDATE
               SET last_seen_at = EXCLUDED.last_seen_at,
                   has_profile = tokens.has_profile OR EXCLUDED.has_profile,
                   boost_total = GREATEST(tokens.boost_total, EXCLUDED.boost_total)
            RETURNING (xmax = 0) AS inserted
            """,
            (item.chain_id, item.address, now, now, item.has_profile, item.boost_total),
        ).fetchone()
        assert row is not None
        new += 1 if row["inserted"] else 0
    return new


def tracked_tokens(
    conn: psycopg.Connection, *, now: datetime, track_hours: int, limit: int
) -> dict[str, list[str]]:
    """Tokens still inside their tracking window, newest first, grouped by chain."""
    rows = conn.execute(
        """
        SELECT chain_id, address FROM tokens
         WHERE first_seen_at >= %s
         ORDER BY first_seen_at DESC, chain_id, address
         LIMIT %s
        """,
        (now - timedelta(hours=track_hours), limit),
    ).fetchall()
    by_chain: dict[str, list[str]] = {}
    for row in rows:
        by_chain.setdefault(row["chain_id"], []).append(row["address"])
    return by_chain


def upsert_pair(conn: psycopg.Connection, pair: PairData, now: datetime) -> None:
    # A pair can come back for a token we never discovered ourselves (the API
    # matches on either side of the pair), so make sure its token row exists.
    conn.execute(
        """
        INSERT INTO tokens (chain_id, address, first_seen_at, last_seen_at)
        VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
        """,
        (pair.chain_id, pair.token_address, now, now),
    )
    conn.execute(
        """
        INSERT INTO pairs (chain_id, pair_address, token_address, dex_id, base_symbol,
                           base_name, quote_symbol, url, pair_created_at, first_seen_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (chain_id, pair_address) DO UPDATE
           SET pair_created_at = COALESCE(pairs.pair_created_at, EXCLUDED.pair_created_at),
               url = COALESCE(EXCLUDED.url, pairs.url)
        """,
        (
            pair.chain_id,
            pair.pair_address,
            pair.token_address,
            pair.dex_id,
            pair.base_symbol,
            pair.base_name,
            pair.quote_symbol,
            pair.url,
            pair.pair_created_at,
            now,
        ),
    )


def previous_snapshot(
    conn: psycopg.Connection, pair: PairData, *, before: datetime
) -> Previous | None:
    row = conn.execute(
        """
        SELECT captured_at, liquidity_usd FROM pair_snapshots
         WHERE chain_id = %s AND pair_address = %s AND captured_at < %s
         ORDER BY captured_at DESC LIMIT 1
        """,
        (pair.chain_id, pair.pair_address, before),
    ).fetchone()
    if row is None:
        return None
    return Previous(captured_at=row["captured_at"], liquidity_usd=row["liquidity_usd"])


def insert_snapshot(
    conn: psycopg.Connection, run_id: int, pair: PairData, score: Score, now: datetime
) -> bool:
    """Write one snapshot. False when this run already recorded the pair."""
    row = conn.execute(
        """
        INSERT INTO pair_snapshots (
          run_id, chain_id, pair_address, captured_at, price_usd, liquidity_usd, fdv_usd,
          market_cap_usd, volume_h24_usd, volume_h1_usd, buys_h24, sells_h24, buys_h1,
          sells_h1, price_change_h24, score, score_parts, flags)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (run_id, chain_id, pair_address) DO NOTHING
        RETURNING id
        """,
        (
            run_id,
            pair.chain_id,
            pair.pair_address,
            now,
            pair.price_usd,
            pair.liquidity_usd,
            pair.fdv_usd,
            pair.market_cap_usd,
            pair.volume_h24_usd,
            pair.volume_h1_usd,
            pair.buys_h24,
            pair.sells_h24,
            pair.buys_h1,
            pair.sells_h1,
            pair.price_change_h24,
            score.value,
            Jsonb(score.parts),
            score.flags,
        ),
    ).fetchone()
    return row is not None


def top_pairs(
    conn: psycopg.Connection,
    *,
    limit: int = 20,
    chain_id: str | None = None,
    min_score: int = 0,
    hide_flagged: bool = False,
) -> list[dict[str, Any]]:
    """The best pair of each token, by its most recent snapshot."""
    return conn.execute(
        """
        WITH latest AS (
          SELECT DISTINCT ON (s.chain_id, s.pair_address) s.*
            FROM pair_snapshots s
           ORDER BY s.chain_id, s.pair_address, s.captured_at DESC
        ), best AS (
          SELECT DISTINCT ON (p.chain_id, p.token_address)
                 p.chain_id, p.token_address, p.pair_address, p.dex_id, p.base_symbol,
                 p.base_name, p.quote_symbol, p.url, p.pair_created_at, l.captured_at,
                 l.score, l.flags, l.score_parts, l.liquidity_usd, l.volume_h24_usd,
                 l.price_usd,
                 (SELECT count(*) FROM pair_snapshots h
                   WHERE h.chain_id = p.chain_id AND h.pair_address = p.pair_address) AS snapshots
            FROM latest l
            JOIN pairs p USING (chain_id, pair_address)
           ORDER BY p.chain_id, p.token_address, l.score DESC, l.liquidity_usd DESC NULLS LAST
        )
        SELECT * FROM best
         WHERE score >= %(min_score)s
           AND (%(chain_id)s::text IS NULL OR chain_id = %(chain_id)s)
           AND (NOT %(hide_flagged)s OR flags = '{}')
         ORDER BY score DESC, liquidity_usd DESC NULLS LAST, chain_id, pair_address
         LIMIT %(limit)s
        """,
        {"limit": limit, "chain_id": chain_id, "min_score": min_score,
         "hide_flagged": hide_flagged},
    ).fetchall()


def get_pair(conn: psycopg.Connection, chain_id: str, pair_address: str) -> dict[str, Any] | None:
    return conn.execute(
        """
        SELECT p.*, t.has_profile, t.boost_total, t.first_seen_at AS token_first_seen_at
          FROM pairs p
          JOIN tokens t ON t.chain_id = p.chain_id AND t.address = p.token_address
         WHERE p.chain_id = %s AND p.pair_address = %s
        """,
        (chain_id, pair_address),
    ).fetchone()


def pair_history(
    conn: psycopg.Connection, chain_id: str, pair_address: str, *, limit: int = 500
) -> list[dict[str, Any]]:
    """The most recent snapshots of a pair, oldest first."""
    rows = conn.execute(
        """
        SELECT captured_at, price_usd, liquidity_usd, fdv_usd, market_cap_usd, volume_h24_usd,
               buys_h24, sells_h24, price_change_h24, score, score_parts, flags
          FROM pair_snapshots
         WHERE chain_id = %s AND pair_address = %s
         ORDER BY captured_at DESC LIMIT %s
        """,
        (chain_id, pair_address, limit),
    ).fetchall()
    return rows[::-1]


def stats(conn: psycopg.Connection) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT (SELECT count(*) FROM tokens) AS tokens,
               (SELECT count(*) FROM pairs) AS pairs,
               (SELECT count(*) FROM pair_snapshots) AS snapshots,
               (SELECT count(*) FROM ingest_runs) AS runs,
               (SELECT min(started_at) FROM ingest_runs) AS first_run_at
        """
    ).fetchone()
    assert row is not None
    chains = conn.execute(
        "SELECT chain_id, count(*) AS pairs FROM pairs GROUP BY chain_id"
        " ORDER BY count(*) DESC, chain_id"
    ).fetchall()
    last = conn.execute(
        "SELECT * FROM ingest_runs WHERE status <> 'running' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {**row, "chains": chains, "last_run": last}


def recent_runs(conn: psycopg.Connection, *, limit: int = 10) -> list[dict[str, Any]]:
    return conn.execute(
        "SELECT * FROM ingest_runs ORDER BY id DESC LIMIT %s", (limit,)
    ).fetchall()
