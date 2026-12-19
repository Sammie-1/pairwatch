from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from pairwatch.models import PairData, parse_pairs
from pairwatch.scoring import MAX_PARTS, Previous, score_pair

from .conftest import NOW, load


def pair(**changes) -> PairData:
    """A healthy pair: a day old, a real pool, people trading both ways."""
    base = PairData(
        chain_id="solana",
        pair_address="pair",
        token_address="token",
        dex_id="raydium",
        base_symbol="OK",
        base_name="Okay",
        quote_symbol="SOL",
        url=None,
        pair_created_at=NOW - timedelta(hours=12),
        price_usd=Decimal("0.01"),
        liquidity_usd=Decimal("300000"),
        fdv_usd=Decimal("2000000"),
        market_cap_usd=Decimal("2000000"),
        volume_h24_usd=Decimal("600000"),
        volume_h1_usd=Decimal("30000"),
        buys_h24=1500,
        sells_h24=1200,
        buys_h1=80,
        sells_h1=70,
        price_change_h24=Decimal("12"),
    )
    return replace(base, **changes)


def test_the_parts_add_up_to_a_hundred():
    assert sum(MAX_PARTS.values()) == 100


def test_a_healthy_pair_scores_full_marks_with_no_flags():
    score = score_pair(pair(), now=NOW)
    assert score.value == 100
    assert score.parts == MAX_PARTS
    assert score.flags == []


def test_scoring_is_deterministic():
    assert score_pair(pair(), now=NOW) == score_pair(pair(), now=NOW)


def test_no_reported_liquidity_is_flagged_and_capped():
    score = score_pair(pair(liquidity_usd=None), now=NOW)
    assert "no_liquidity" in score.flags
    assert score.parts["liquidity"] == 0 and score.parts["turnover"] == 0
    assert score.value <= 35


def test_a_thin_pool_earns_nothing_for_liquidity():
    score = score_pair(pair(liquidity_usd=Decimal("4999")), now=NOW)
    assert "thin_liquidity" in score.flags
    assert score.parts["liquidity"] == 0


def test_liquidity_points_rise_with_the_pool():
    points = [
        score_pair(pair(liquidity_usd=Decimal(v), volume_h24_usd=Decimal(v)), now=NOW).parts[
            "liquidity"
        ]
        for v in ("5000", "20000", "80000", "250000", "5000000")
    ]
    assert points == sorted(points)
    assert points[0] == 0 and points[-2] == points[-1] == 30


@pytest.mark.parametrize(
    ("hours", "points"),
    [(0.5, 8), (1, 20), (23, 20), (24, 14), (71, 14), (72, 8), (167, 8), (168, 2), (5000, 2)],
)
def test_age_points(hours, points):
    created = NOW - timedelta(hours=hours)
    assert score_pair(pair(pair_created_at=created), now=NOW).parts["age"] == points


def test_an_unknown_or_future_creation_time_earns_nothing_for_age():
    assert score_pair(pair(pair_created_at=None), now=NOW).parts["age"] == 0
    future = NOW + timedelta(hours=3)
    assert score_pair(pair(pair_created_at=future), now=NOW).parts["age"] == 0


def test_buys_with_no_sells_is_flagged_and_capped():
    score = score_pair(pair(buys_h24=900, sells_h24=0), now=NOW)
    assert "no_sells" in score.flags
    assert score.value <= 15


def test_a_handful_of_trades_is_not_judged_for_balance():
    score = score_pair(pair(buys_h24=6, sells_h24=0), now=NOW)
    assert "no_sells" not in score.flags
    assert score.parts["balance"] == 0 and score.parts["activity"] == 0


@pytest.mark.parametrize(
    ("buys", "sells", "points"),
    [(550, 450, 15), (700, 300, 15), (800, 200, 8), (400, 600, 8), (950, 50, 2), (200, 800, 2)],
)
def test_balance_points(buys, sells, points):
    assert score_pair(pair(buys_h24=buys, sells_h24=sells), now=NOW).parts["balance"] == points


def test_volume_many_times_the_pool_is_flagged():
    score = score_pair(pair(volume_h24_usd=Decimal("9000000")), now=NOW)
    assert "wash_like_turnover" in score.flags
    assert score.parts["turnover"] == 0


@pytest.mark.parametrize(("volume", "points"), [("30000", 4), ("60000", 15), ("3000000", 7)])
def test_turnover_points(volume, points):
    assert score_pair(pair(volume_h24_usd=Decimal(volume)), now=NOW).parts["turnover"] == points


def test_a_valuation_far_above_the_pool_costs_points():
    score = score_pair(pair(fdv_usd=Decimal("90000000")), now=NOW)
    assert "valuation_far_above_liquidity" in score.flags
    assert score.value == 90


def test_liquidity_halving_since_the_last_look_caps_the_score():
    before = Previous(captured_at=NOW - timedelta(hours=1), liquidity_usd=Decimal("700000"))
    score = score_pair(pair(), now=NOW, previous=before)
    assert "liquidity_dropped" in score.flags
    assert score.value == 10


def test_a_modest_liquidity_change_is_not_flagged():
    before = Previous(captured_at=NOW - timedelta(hours=1), liquidity_usd=Decimal("400000"))
    assert score_pair(pair(), now=NOW, previous=before).flags == []


def test_missing_trade_counts_score_zero_for_activity_and_balance():
    score = score_pair(pair(buys_h24=None, sells_h24=None), now=NOW)
    assert score.parts["activity"] == 0 and score.parts["balance"] == 0


def test_every_recorded_pair_scores_within_range():
    pairs, _ = parse_pairs(load("pairs.json"))
    for item in pairs:
        score = score_pair(item, now=NOW)
        assert 0 <= score.value <= 100
        assert sum(score.parts.values()) >= score.value
        if item.liquidity_usd is None:
            assert score.flags[0] == "no_liquidity" and score.value <= 35
