"""One run of the pipeline: discover, re-check, score, store.

A run is built to be safe to repeat and safe to fail:

- only one run works at a time (a PostgreSQL advisory lock), so a slow run and
  the next scheduled one cannot interleave;
- every run leaves a row in `ingest_runs` saying what it did and what went
  wrong, including runs that failed;
- one feed or one batch failing does not throw away the rest: the run is
  recorded as `partial` with the errors listed;
- no database transaction is held open while waiting on the network.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

import psycopg

from . import store
from .client import DexscreenerError, batches
from .db import INGEST_LOCK
from .models import Discovery, PairData, merge_discoveries
from .scoring import score_pair


class Source(Protocol):
    def latest_profiles(self) -> tuple[list[Discovery], int]: ...
    def latest_boosts(self) -> tuple[list[Discovery], int]: ...
    def pairs_for_tokens(
        self, chain_id: str, addresses: list[str]
    ) -> tuple[list[PairData], int]: ...


@dataclass(frozen=True)
class Settings:
    track_hours: int = 72
    max_tokens: int = 300


@dataclass
class RunResult:
    ran: bool
    run_id: int | None = None
    status: str = "skipped"
    counts: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def run_once(
    conn: psycopg.Connection,
    source: Source,
    *,
    now: datetime,
    settings: Settings | None = None,
) -> RunResult:
    settings = settings or Settings()
    locked = conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (INGEST_LOCK,)).fetchone()
    conn.commit()
    if not locked or not locked["ok"]:
        return RunResult(ran=False)
    try:
        return _run(conn, source, now, settings)
    finally:
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (INGEST_LOCK,))
        conn.commit()


def _run(conn: psycopg.Connection, source: Source, now: datetime, settings: Settings) -> RunResult:
    run_id = store.start_run(conn, now)
    conn.commit()
    counts = {
        "tokens_discovered": 0,
        "tokens_new": 0,
        "tokens_checked": 0,
        "snapshots_written": 0,
        "records_skipped": 0,
    }
    errors: list[str] = []
    feeds_ok = 0
    pairs: list[PairData] = []

    try:
        # 1. Discover. Network only; nothing is held in the database meanwhile.
        groups: list[list[Discovery]] = []
        for name, fetch in (("profiles", source.latest_profiles), ("boosts", source.latest_boosts)):
            try:
                found, skipped = fetch()
            except DexscreenerError as error:
                errors.append(f"{name}: {error}")
                continue
            feeds_ok += 1
            groups.append(found)
            counts["records_skipped"] += skipped
        discovered = merge_discoveries(*groups)
        counts["tokens_discovered"] = len(discovered)

        with conn.transaction():
            counts["tokens_new"] = store.upsert_tokens(conn, discovered, now)
            tracked = store.tracked_tokens(
                conn, now=now, track_hours=settings.track_hours, limit=settings.max_tokens
            )
        conn.commit()

        # 2. Re-check every tracked token, not only the ones discovered just now.
        #    This is what builds history.
        batches_tried = batches_ok = 0
        for chain_id, addresses in tracked.items():
            for batch in batches(addresses):
                batches_tried += 1
                try:
                    found_pairs, skipped = source.pairs_for_tokens(chain_id, batch)
                except DexscreenerError as error:
                    errors.append(f"pairs {chain_id}: {error}")
                    continue
                batches_ok += 1
                counts["tokens_checked"] += len(batch)
                counts["records_skipped"] += skipped
                pairs.extend(found_pairs)

        # 3. Score and store, all in one transaction: a run's snapshots land
        #    together or not at all.
        with conn.transaction():
            for pair in pairs:
                store.upsert_pair(conn, pair, now)
                previous = store.previous_snapshot(conn, pair, before=now)
                score = score_pair(pair, now=now, previous=previous)
                if store.insert_snapshot(conn, run_id, pair, score, now):
                    counts["snapshots_written"] += 1

        if feeds_ok == 0 or (batches_tried > 0 and batches_ok == 0):
            status = "failed"
        elif errors:
            status = "partial"
        else:
            status = "ok"
    except Exception as error:
        # Something unexpected. Undo the half-done work, record the failure,
        # and let the error surface.
        conn.rollback()
        errors.append(f"unexpected: {type(error).__name__}")
        counts["snapshots_written"] = 0
        store.finish_run(conn, run_id, now=now, status="failed", counts=counts, errors=errors)
        conn.commit()
        raise

    store.finish_run(conn, run_id, now=now, status=status, counts=counts, errors=errors)
    conn.commit()
    return RunResult(ran=True, run_id=run_id, status=status, counts=counts, errors=errors)
