"""Shared test setup: a real PostgreSQL, and the recorded API responses."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pgserver
import pytest

from pairwatch.client import DexscreenerError
from pairwatch.db import connect, migrate
from pairwatch.models import parse_discoveries, parse_pairs

FIXTURES = Path(__file__).parent / "fixtures"

# A fixed "now", shortly after the fixtures were recorded.
NOW = datetime.fromtimestamp(1_797_670_000, tz=UTC)

TABLES = "pair_snapshots, pairs, ingest_runs, tokens"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def database_url(tmp_path_factory):
    server = pgserver.get_server(tmp_path_factory.mktemp("pg"), cleanup_mode="stop")
    url = server.get_uri()
    with connect(url) as conn:
        migrate(conn)
    yield url
    server.cleanup()


@pytest.fixture
def conn(database_url):
    with connect(database_url) as connection:
        connection.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
        connection.commit()
        yield connection
        connection.rollback()


class FakeSource:
    """Stands in for the API, serving the recorded responses through the real parsers."""

    def __init__(self) -> None:
        self.profiles = load("profiles.json")
        self.boosts = load("boosts.json")
        self.pairs = load("pairs.json")
        self.fail: set[str] = set()
        self.calls: list[tuple[str, list[str]]] = []

    def latest_profiles(self):
        if "profiles" in self.fail:
            raise DexscreenerError("HTTP 503", status=503)
        return parse_discoveries(self.profiles, source="profile")

    def latest_boosts(self):
        if "boosts" in self.fail:
            raise DexscreenerError("HTTP 503", status=503)
        return parse_discoveries(self.boosts, source="boost")

    def pairs_for_tokens(self, chain_id, addresses):
        self.calls.append((chain_id, list(addresses)))
        if "pairs" in self.fail or f"pairs:{chain_id}" in self.fail:
            raise DexscreenerError("HTTP 503", status=503)
        wanted = set(addresses)
        return parse_pairs(
            [
                p
                for p in self.pairs
                if p.get("chainId") == chain_id
                and isinstance(p.get("baseToken"), dict)
                and p["baseToken"].get("address") in wanted
            ]
        )


@pytest.fixture
def source():
    return FakeSource()
