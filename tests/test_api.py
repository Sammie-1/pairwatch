from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from pairwatch.api import create_app, plain
from pairwatch.db import open_pool
from pairwatch.ingest import run_once

from .conftest import NOW


@pytest.fixture(scope="module")
def pool(database_url):
    pool = open_pool(database_url, max_size=2, read_only=True)
    yield pool
    pool.close()


@pytest.fixture
def api(conn, pool):
    return TestClient(create_app(pool))


@pytest.fixture
def loaded(conn, source, api):
    run_once(conn, source, now=NOW)
    run_once(conn, source, now=NOW + timedelta(minutes=5))
    return api


def test_health(api):
    assert api.get("/api/health").json() == {"status": "ok"}


def test_an_empty_database_answers_with_empty_lists(api):
    assert api.get("/api/pairs").json() == {"pairs": []}
    assert api.get("/api/runs").json() == {"runs": []}
    stats = api.get("/api/stats").json()
    assert stats["pairs"] == 0 and stats["last_run"] is None and stats["chains"] == []


def test_pairs_come_best_first_with_exact_money(loaded):
    response = loaded.get("/api/pairs")
    pairs = response.json()["pairs"]

    assert response.headers["cache-control"] == "public, max-age=15"
    assert len(pairs) == 8
    assert [p["score"] for p in pairs] == sorted((p["score"] for p in pairs), reverse=True)
    top = pairs[0]
    assert isinstance(top["liquidity_usd"], str) and "e" not in top["liquidity_usd"].lower()
    assert top["snapshots"] == 2
    assert set(top["score_parts"]) == {"liquidity", "age", "activity", "turnover", "balance"}


def test_pairs_can_be_filtered(loaded):
    everything = loaded.get("/api/pairs").json()["pairs"]
    cutoff = everything[2]["score"]

    assert len(loaded.get("/api/pairs", params={"limit": 3}).json()["pairs"]) == 3
    assert loaded.get("/api/pairs", params={"chain": "base"}).json()["pairs"] == []
    assert len(loaded.get("/api/pairs", params={"chain": "solana"}).json()["pairs"]) == 8
    strong = loaded.get("/api/pairs", params={"min_score": cutoff}).json()["pairs"]
    assert strong == [p for p in everything if p["score"] >= cutoff]
    clean = loaded.get("/api/pairs", params={"hide_flagged": "true"}).json()["pairs"]
    assert clean == [p for p in everything if not p["flags"]]
    assert len(clean) < len(everything)


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"limit": "many"},
        {"min_score": -1},
        {"min_score": 101},
        {"chain": "sol ana"},
        {"chain": "x'; DROP TABLE tokens; --"},
        {"chain": "a" * 121},
    ],
)
def test_bad_filters_are_refused(loaded, params):
    assert loaded.get("/api/pairs", params=params).status_code == 422
    assert len(loaded.get("/api/pairs").json()["pairs"]) == 8


def test_a_pair_comes_with_its_history_oldest_first(loaded):
    listed = loaded.get("/api/pairs").json()["pairs"][0]

    body = loaded.get(f"/api/pairs/{listed['chain_id']}/{listed['pair_address']}").json()

    assert body["pair"]["base_symbol"] == listed["base_symbol"]
    assert body["pair"]["has_profile"] is True
    times = [row["captured_at"] for row in body["history"]]
    assert len(times) == 2 and times == sorted(times)
    assert body["history"][-1]["score"] == listed["score"]


def test_history_can_be_limited_to_the_most_recent(loaded):
    listed = loaded.get("/api/pairs").json()["pairs"][0]
    url = f"/api/pairs/{listed['chain_id']}/{listed['pair_address']}"

    history = loaded.get(url, params={"history": 1}).json()["history"]

    assert len(history) == 1
    assert history[0]["captured_at"] == listed["captured_at"]


def test_an_unknown_pair_is_a_404(loaded):
    response = loaded.get("/api/pairs/solana/nosuchpair")
    assert response.status_code == 404
    assert response.json() == {"detail": "No such pair."}


def test_an_address_with_odd_characters_is_refused(loaded):
    assert loaded.get("/api/pairs/solana/a b").status_code == 422
    assert loaded.get("/api/pairs/solana/a'b").status_code == 422


def test_runs_and_stats_describe_the_pipeline(loaded):
    runs = loaded.get("/api/runs").json()["runs"]
    assert [r["status"] for r in runs] == ["ok", "ok"]
    assert runs[0]["id"] > runs[1]["id"]
    assert len(loaded.get("/api/runs", params={"limit": 1}).json()["runs"]) == 1

    stats = loaded.get("/api/stats").json()
    assert stats["tokens"] == 12 and stats["pairs"] == 8 and stats["snapshots"] == 16
    assert stats["chains"] == [{"chain_id": "solana", "pairs": 8}]
    assert stats["last_run"]["id"] == runs[0]["id"]


def test_the_api_connections_cannot_write(loaded, pool):
    with pytest.raises(Exception, match="read-only"), pool.connection() as conn:
        conn.execute("DELETE FROM pair_snapshots")
    assert len(loaded.get("/api/pairs").json()["pairs"]) == 8


def test_the_dashboard_is_served_with_a_strict_content_policy(api):
    page = api.get("/")
    assert page.status_code == 200 and "pairwatch" in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert api.get("/app.js").status_code == 200
    assert api.get("/styles.css").status_code == 200


def test_an_unknown_page_gets_the_designed_404(api):
    missing = api.get("/nothing-here")
    assert missing.status_code == 404
    assert "There is no page at this address" in missing.text


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_only_reading_is_allowed(loaded, method):
    assert getattr(loaded, method)("/api/pairs").status_code == 405


def test_responses_carry_security_headers(api):
    headers = api.get("/api/health").headers
    assert headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]


def test_plain_keeps_small_and_large_numbers_exact():
    from decimal import Decimal

    assert plain(Decimal("0.0000004108")) == "0.0000004108"
    assert plain(Decimal("1E+3")) == "1000"
    assert plain({"a": [Decimal("1.50"), None, NOW]}) == {"a": ["1.50", None, NOW.isoformat()]}
