"""Scores a pair from 0 to 100 and says why.

This is a screen, not a prediction. It answers "is this worth a human look?"
using only what the market data shows: is there a real pool, is it young, are
people trading both ways, and does anything look like a trap. Every point and
every flag is recorded with the score, so a result can always be explained.

The function is pure: same inputs, same answer. The clock is an argument.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from .models import PairData

MAX_PARTS = {"liquidity": 30, "age": 20, "activity": 20, "turnover": 15, "balance": 15}

# A flag can cap the score however good the rest looks.
CAPS = {"liquidity_dropped": 10, "no_sells": 15, "no_liquidity": 35}

MIN_LIQUIDITY = 5_000
FULL_LIQUIDITY = 250_000
MIN_TRADES = 20
FULL_TRADES = 2_000


@dataclass(frozen=True)
class Previous:
    """An earlier look at the same pair, to compare against."""

    captured_at: datetime
    liquidity_usd: Decimal | None


@dataclass(frozen=True)
class Score:
    value: int
    parts: dict[str, int]
    flags: list[str] = field(default_factory=list)


def score_pair(pair: PairData, *, now: datetime, previous: Previous | None = None) -> Score:
    flags: list[str] = []
    parts = {
        "liquidity": _liquidity(pair, flags),
        "age": _age(pair, now),
        "activity": _activity(pair),
        "turnover": _turnover(pair, flags),
        "balance": _balance(pair, flags),
    }
    total = sum(parts.values())

    liquidity, fdv = pair.liquidity_usd, pair.fdv_usd
    if liquidity and fdv and fdv > liquidity * 200:
        # A huge valuation resting on a small pool: the price is easy to move.
        flags.append("valuation_far_above_liquidity")
        total -= 10

    fell = previous and previous.liquidity_usd and liquidity is not None
    if fell and liquidity <= previous.liquidity_usd / 2:
        flags.append("liquidity_dropped")

    for flag in flags:
        if flag in CAPS:
            total = min(total, CAPS[flag])
    return Score(value=max(0, min(100, total)), parts=parts, flags=flags)


def _log_scale(value: float, low: float, high: float, points: int) -> int:
    """0 at `low`, full points at `high`, and a log curve between them."""
    if value <= low:
        return 0
    if value >= high:
        return points
    return round(points * math.log(value / low) / math.log(high / low))


def _liquidity(pair: PairData, flags: list[str]) -> int:
    if pair.liquidity_usd is None:
        flags.append("no_liquidity")
        return 0
    if pair.liquidity_usd < MIN_LIQUIDITY:
        flags.append("thin_liquidity")
        return 0
    return _log_scale(
        float(pair.liquidity_usd), MIN_LIQUIDITY, FULL_LIQUIDITY, MAX_PARTS["liquidity"]
    )


def _age(pair: PairData, now: datetime) -> int:
    if pair.pair_created_at is None:
        return 0
    hours = (now - pair.pair_created_at).total_seconds() / 3600
    if hours < 0:
        return 0
    if hours < 1:
        return 8  # too new to have shown anything yet
    if hours < 24:
        return 20
    if hours < 72:
        return 14
    if hours < 168:
        return 8
    return 2


def _trades(pair: PairData) -> int | None:
    if pair.buys_h24 is None or pair.sells_h24 is None:
        return None
    return pair.buys_h24 + pair.sells_h24


def _activity(pair: PairData) -> int:
    trades = _trades(pair)
    if trades is None:
        return 0
    return _log_scale(float(trades), MIN_TRADES, FULL_TRADES, MAX_PARTS["activity"])


def _turnover(pair: PairData, flags: list[str]) -> int:
    """Daily volume against the pool. Some is healthy; many times over is not."""
    if not pair.liquidity_usd or pair.volume_h24_usd is None:
        return 0
    ratio = pair.volume_h24_usd / pair.liquidity_usd
    if ratio > 25:
        flags.append("wash_like_turnover")
        return 0
    if ratio > 8:
        return 7
    if ratio >= Decimal("0.2"):
        return MAX_PARTS["turnover"]
    return 4


def _balance(pair: PairData, flags: list[str]) -> int:
    """Whether people can and do sell. Buys with no sells is the classic trap."""
    trades = _trades(pair)
    if trades is None or trades < MIN_TRADES:
        return 0
    assert pair.buys_h24 is not None and pair.sells_h24 is not None
    if pair.sells_h24 == 0:
        flags.append("no_sells")
        return 0
    share = pair.buys_h24 / trades
    if 0.45 <= share <= 0.70:
        return MAX_PARTS["balance"]
    if 0.35 <= share <= 0.85:
        return 8
    return 2
