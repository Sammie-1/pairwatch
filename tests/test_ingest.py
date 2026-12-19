from datetime import timedelta

import pytest

from pairwatch import store
from pairwatch.db import INGEST_LOCK, connect, migrate
from pairwatch.ingest import Settings, run_once

from .conftest import NOW


def count(conn, table: str) -> int:
    return conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]


def test_migrating_twice_applies_nothing_the_second_time(conn):
    assert migrate(conn) == []
    assert count(conn, "schema_migrations") == 1


def test_a_run_discovers_tokens_and_stores_scored_snapshots(conn, source):
    result = run_once(conn, source, now=NOW)

    assert result.ran and result.status == "ok" and result.errors == []
    # 8 profiled tokens plus 6 boosted ones, 2 of which are in both feeds.
    assert result.counts["tokens_discovered"] == 12
    assert result.counts["tokens_new"] == 12
    assert result.counts["tokens_checked"] == 12
    assert result.counts["snapshots_written"] == 8
    assert count(conn, "tokens") == 12
    assert count(conn, "pairs") == 8
    assert count(conn, "pair_snapshots") == 8

    run = store.recent_runs(conn)[0]
    assert run["status"] == "ok" and run["finished_at"] == NOW
    assert run["snapshots_written"] == 8


def test_a_token_in_both_feeds_keeps_its_profile_and_its_boost(conn, source):
    run_once(conn, source, now=NOW)
    both = conn.execute(
        "SELECT count(*) AS n FROM tokens WHERE has_profile AND boost_total > 0"
    ).fetchone()["n"]
    assert both == 2


def test_a_boost_total_never_goes_down(conn, source):
    run_once(conn, source, now=NOW)
    before = conn.execute("SELECT sum(boost_total) AS n FROM tokens").fetchone()["n"]
    for boost in source.boosts:
        boost["totalAmount"] = 1

    run_once(conn, source, now=NOW + timedelta(minutes=5))

    after = conn.execute("SELECT sum(boost_total) AS n FROM tokens").fetchone()["n"]
    assert before > 6 and after == before


def test_a_failure_while_storing_leaves_no_partial_snapshots(conn, source, monkeypatch):
    real, calls = store.insert_snapshot, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 4:
            raise RuntimeError("disk full")
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "insert_snapshot", flaky)
    with pytest.raises(RuntimeError):
        run_once(conn, source, now=NOW)

    assert count(conn, "pair_snapshots") == 0
    assert count(conn, "pairs") == 0
    run = store.recent_runs(conn)[0]
    assert run["status"] == "failed" and run["snapshots_written"] == 0


def test_a_second_run_adds_history_instead_of_overwriting(conn, source):
    run_once(conn, source, now=NOW)
    second = run_once(conn, source, now=NOW + timedelta(minutes=5))

    assert second.counts["tokens_new"] == 0
    assert second.counts["snapshots_written"] == 8
    assert count(conn, "tokens") == 12
    assert count(conn, "pairs") == 8
    assert count(conn, "pair_snapshots") == 16
    first_seen = conn.execute("SELECT DISTINCT first_seen_at FROM tokens").fetchall()
    assert [row["first_seen_at"] for row in first_seen] == [NOW]


def test_a_tracked_token_is_rechecked_after_it_leaves_the_feeds(conn, source):
    run_once(conn, source, now=NOW)
    source.profiles, source.boosts = [], []
    source.calls.clear()

    later = run_once(conn, source, now=NOW + timedelta(hours=2))

    assert later.counts["tokens_discovered"] == 0
    assert later.counts["tokens_checked"] == 12
    assert later.counts["snapshots_written"] == 8


def test_a_token_past_its_tracking_window_is_left_alone(conn, source):
    run_once(conn, source, now=NOW)
    source.profiles, source.boosts = [], []
    source.calls.clear()

    later = run_once(conn, source, now=NOW + timedelta(hours=73), settings=Settings(track_hours=72))

    assert later.status == "ok"
    assert source.calls == []
    assert later.counts["snapshots_written"] == 0
    assert count(conn, "pair_snapshots") == 8


def test_the_token_limit_bounds_one_run(conn, source):
    result = run_once(conn, source, now=NOW, settings=Settings(max_tokens=5))
    assert result.counts["tokens_checked"] == 5
    assert sum(len(addresses) for _, addresses in source.calls) == 5


def test_one_feed_failing_makes_the_run_partial_not_lost(conn, source):
    source.fail.add("boosts")
    result = run_once(conn, source, now=NOW)

    assert result.status == "partial"
    assert result.errors == ["boosts: HTTP 503"]
    assert result.counts["snapshots_written"] == 8
    assert store.recent_runs(conn)[0]["errors"] == ["boosts: HTTP 503"]


def test_both_feeds_failing_is_a_failed_run_that_still_rechecks(conn, source):
    run_once(conn, source, now=NOW)
    source.fail.update({"profiles", "boosts"})

    result = run_once(conn, source, now=NOW + timedelta(minutes=5))

    assert result.status == "failed"
    assert len(result.errors) == 2
    # What we already track is still re-checked: history has no gap.
    assert result.counts["snapshots_written"] == 8
    assert [r["status"] for r in store.recent_runs(conn)] == ["failed", "ok"]


def test_pair_lookups_failing_is_a_failed_run_with_no_snapshots(conn, source):
    source.fail.add("pairs")
    result = run_once(conn, source, now=NOW)

    assert result.status == "failed"
    assert result.counts["snapshots_written"] == 0
    assert count(conn, "tokens") == 12  # discovery is kept for the next run
    assert count(conn, "pair_snapshots") == 0


def test_a_malformed_record_is_skipped_and_counted(conn, source):
    source.pairs.append({"chainId": "solana", "baseToken": {"address": "junk"}})
    source.profiles.append({"chainId": "solana"})
    source.pairs[0]["baseToken"]["address"] = source.profiles[0]["tokenAddress"]

    result = run_once(conn, source, now=NOW)

    assert result.status == "ok"
    assert result.counts["records_skipped"] >= 1


def test_only_one_run_works_at_a_time(conn, source, database_url):
    with connect(database_url) as other:
        other.execute("SELECT pg_advisory_lock(%s)", (INGEST_LOCK,))
        other.commit()

        blocked = run_once(conn, source, now=NOW)

        assert blocked.ran is False and blocked.status == "skipped"
        assert count(conn, "ingest_runs") == 0
        other.execute("SELECT pg_advisory_unlock(%s)", (INGEST_LOCK,))
        other.commit()

    assert run_once(conn, source, now=NOW).status == "ok"


def test_the_lock_is_released_after_a_run(conn, source):
    run_once(conn, source, now=NOW)
    assert run_once(conn, source, now=NOW + timedelta(minutes=1)).ran is True


def test_an_unexpected_error_records_a_failed_run_and_keeps_nothing_half_done(conn, source):
    class Broken(type(source)):
        def pairs_for_tokens(self, chain_id, addresses):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run_once(conn, Broken(), now=NOW)

    run = store.recent_runs(conn)[0]
    assert run["status"] == "failed" and run["errors"] == ["unexpected: RuntimeError"]
    assert count(conn, "pair_snapshots") == 0
    # And the lock was let go, so the next run works.
    assert run_once(conn, source, now=NOW + timedelta(minutes=1)).status == "ok"


def test_a_liquidity_collapse_between_runs_is_flagged(conn, source):
    run_once(conn, source, now=NOW)
    target = next(p for p in source.pairs if "liquidity" in p)
    target["liquidity"]["usd"] = target["liquidity"]["usd"] / 10

    run_once(conn, source, now=NOW + timedelta(minutes=5))

    latest = conn.execute(
        "SELECT score, flags FROM pair_snapshots WHERE pair_address = %s"
        " ORDER BY captured_at DESC LIMIT 1",
        (target["pairAddress"],),
    ).fetchone()
    assert "liquidity_dropped" in latest["flags"]
    assert latest["score"] <= 10


def test_snapshots_cannot_be_written_twice_for_one_run(conn, source):
    result = run_once(conn, source, now=NOW)
    row = conn.execute("SELECT * FROM pair_snapshots LIMIT 1").fetchone()
    with pytest.raises(Exception, match="duplicate key"):
        conn.execute(
            "INSERT INTO pair_snapshots (run_id, chain_id, pair_address, captured_at, score,"
            " score_parts) VALUES (%s, %s, %s, %s, 1, '{}')",
            (result.run_id, row["chain_id"], row["pair_address"], NOW),
        )
    conn.rollback()


def test_top_lists_each_token_once_best_first(conn, source):
    run_once(conn, source, now=NOW)
    run_once(conn, source, now=NOW + timedelta(minutes=5))

    rows = store.top_pairs(conn, limit=50)

    assert len(rows) == 8
    assert len({(r["chain_id"], r["token_address"]) for r in rows}) == 8
    assert [r["score"] for r in rows] == sorted((r["score"] for r in rows), reverse=True)
    assert all(r["snapshots"] == 2 for r in rows)
    assert all(r["captured_at"] == NOW + timedelta(minutes=5) for r in rows)
    assert store.top_pairs(conn, limit=3) == rows[:3]
