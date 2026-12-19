from datetime import UTC, datetime
from decimal import Decimal

import pytest

from pairwatch.models import (
    Discovery,
    merge_discoveries,
    parse_discoveries,
    parse_pair,
    parse_pairs,
    to_decimal,
)

from .conftest import load


def test_recorded_pairs_all_parse():
    pairs, skipped = parse_pairs(load("pairs.json"))
    assert len(pairs) == 8
    assert skipped == 0
    assert all(p.chain_id == "solana" and p.pair_created_at is not None for p in pairs)


def test_a_pair_without_a_liquidity_field_parses_with_none():
    pairs, _ = parse_pairs(load("pairs.json"))
    missing = [p for p in pairs if p.liquidity_usd is None]
    assert len(missing) == 3
    assert all(p.volume_h24_usd is not None for p in missing)


def test_numbers_keep_their_exact_value():
    pair = parse_pair(load("pairs.json")[0])
    raw = load("pairs.json")[0]
    assert pair is not None
    assert pair.price_usd == Decimal(raw["priceUsd"])
    assert pair.liquidity_usd == Decimal(str(raw["liquidity"]["usd"]))
    assert to_decimal(0.1) == Decimal("0.1")


def test_pair_creation_time_is_read_as_utc_milliseconds():
    pair = parse_pair(
        {"chainId": "x", "pairAddress": "p", "baseToken": {"address": "t"},
         "pairCreatedAt": 1_700_000_000_000}
    )
    assert pair is not None
    assert pair.pair_created_at == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)


@pytest.mark.parametrize(
    "item",
    [
        None,
        "a string",
        {},
        {"chainId": "solana", "baseToken": {"address": "t"}},
        {"chainId": "solana", "pairAddress": "p"},
        {"chainId": "", "pairAddress": "p", "baseToken": {"address": "t"}},
        {"chainId": "solana", "pairAddress": "p", "baseToken": "not an object"},
    ],
)
def test_a_pair_without_identity_is_dropped(item):
    assert parse_pair(item) is None


def test_malformed_pairs_are_counted_not_fatal():
    good = load("pairs.json")[0]
    pairs, skipped = parse_pairs([good, {"nope": True}, None, good])
    assert len(pairs) == 1  # the duplicate collapses
    assert skipped == 2


@pytest.mark.parametrize("value", ["abc", "NaN", "Infinity", "-Infinity", True, [], {}, None])
def test_unusable_numbers_become_none(value):
    assert to_decimal(value) is None


def test_bad_optional_fields_do_not_drop_the_pair():
    pair = parse_pair(
        {
            "chainId": "solana",
            "pairAddress": "p",
            "baseToken": {"address": "t"},
            "priceUsd": "-1",
            "liquidity": {"usd": "NaN"},
            "volume": "oops",
            "txns": {"h24": {"buys": -4, "sells": 2.5}},
            "pairCreatedAt": "yesterday",
            "priceChange": {"h24": -62.5},
        }
    )
    assert pair is not None
    assert pair.price_usd is None
    assert pair.liquidity_usd is None
    assert pair.volume_h24_usd is None
    assert pair.buys_h24 is None and pair.sells_h24 is None
    assert pair.pair_created_at is None
    assert pair.price_change_h24 == Decimal("-62.5")  # a change may be negative
    assert pair.base_symbol == "?"


def test_a_non_list_payload_yields_nothing():
    assert parse_pairs({"pairs": None}) == ([], 0)
    assert parse_discoveries({"error": "x"}, source="profile") == ([], 0)


def test_discoveries_read_from_both_feeds():
    profiles, _ = parse_discoveries(load("profiles.json"), source="profile")
    boosts, _ = parse_discoveries(load("boosts.json"), source="boost")
    assert len(profiles) == 8 and all(d.has_profile and d.boost_total == 0 for d in profiles)
    assert all(not d.has_profile and d.boost_total > 0 for d in boosts)


def test_a_discovery_without_an_address_is_skipped():
    found, skipped = parse_discoveries(
        [{"chainId": "solana"}, {"tokenAddress": "t"}, {"chainId": "base", "tokenAddress": "t"}],
        source="profile",
    )
    assert found == [Discovery("base", "t", has_profile=True)]
    assert skipped == 2


def test_repeated_boosts_keep_the_largest_total():
    found, _ = parse_discoveries(
        [
            {"chainId": "solana", "tokenAddress": "t", "totalAmount": 30},
            {"chainId": "solana", "tokenAddress": "t", "totalAmount": 500},
            {"chainId": "solana", "tokenAddress": "t", "totalAmount": "lots"},
        ],
        source="boost",
    )
    assert found == [Discovery("solana", "t", boost_total=500)]


def test_merging_feeds_keeps_profile_and_boost():
    merged = merge_discoveries(
        [Discovery("solana", "t", has_profile=True)],
        [Discovery("solana", "t", boost_total=40), Discovery("base", "t", boost_total=10)],
    )
    assert sorted(merged, key=lambda d: d.chain_id) == [
        Discovery("base", "t", boost_total=10),
        Discovery("solana", "t", has_profile=True, boost_total=40),
    ]


def test_an_unknown_source_is_a_programming_error():
    with pytest.raises(ValueError):
        parse_discoveries([], source="rumour")
