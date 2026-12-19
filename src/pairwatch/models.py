"""The shapes the pipeline works with, and parsing of the API's JSON into them.

The API is somebody else's and its fields come and go: a pair on a bonding
curve reports no liquidity, a brand-new one reports no hourly volume. Parsing
is therefore tolerant about optional numbers and strict about identity. A
record without an address is dropped and counted, never guessed at.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True)
class Discovery:
    """A token the API has just surfaced, from its profile or boost feed."""

    chain_id: str
    address: str
    has_profile: bool = False
    boost_total: int = 0


@dataclass(frozen=True)
class PairData:
    """One trading pair as the API describes it right now."""

    chain_id: str
    pair_address: str
    token_address: str
    dex_id: str
    base_symbol: str
    base_name: str
    quote_symbol: str
    url: str | None
    pair_created_at: datetime | None
    price_usd: Decimal | None
    liquidity_usd: Decimal | None
    fdv_usd: Decimal | None
    market_cap_usd: Decimal | None
    volume_h24_usd: Decimal | None
    volume_h1_usd: Decimal | None
    buys_h24: int | None
    sells_h24: int | None
    buys_h1: int | None
    sells_h1: int | None
    price_change_h24: Decimal | None


def to_decimal(value: Any) -> Decimal | None:
    """A finite Decimal, or None. Floats go through str() so 0.1 stays 0.1."""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _amount(value: Any) -> Decimal | None:
    """A Decimal that cannot be negative: a price, a volume, a pool size."""
    number = to_decimal(value)
    return number if number is not None and number >= 0 else None


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _record(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _from_millis(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def parse_discoveries(payload: Any, *, source: str) -> tuple[list[Discovery], int]:
    """Read a profile or boost feed. Returns the tokens and how many were skipped."""
    if source not in ("profile", "boost"):
        raise ValueError(f"unknown source: {source}")
    if not isinstance(payload, list):
        return [], 0
    found: dict[tuple[str, str], Discovery] = {}
    skipped = 0
    for item in payload:
        row = _record(item)
        chain_id, address = _text(row.get("chainId")), _text(row.get("tokenAddress"))
        if chain_id is None or address is None:
            skipped += 1
            continue
        boost = _count(row.get("totalAmount")) or 0 if source == "boost" else 0
        previous = found.get((chain_id, address))
        found[(chain_id, address)] = Discovery(
            chain_id=chain_id,
            address=address,
            has_profile=source == "profile",
            boost_total=max(boost, previous.boost_total if previous else 0),
        )
    return list(found.values()), skipped


def merge_discoveries(*groups: list[Discovery]) -> list[Discovery]:
    """Combine feeds: a token in both keeps its profile flag and its largest boost."""
    merged: dict[tuple[str, str], Discovery] = {}
    for group in groups:
        for item in group:
            key = (item.chain_id, item.address)
            existing = merged.get(key)
            if existing is None:
                merged[key] = item
            else:
                merged[key] = Discovery(
                    chain_id=item.chain_id,
                    address=item.address,
                    has_profile=existing.has_profile or item.has_profile,
                    boost_total=max(existing.boost_total, item.boost_total),
                )
    return list(merged.values())


def parse_pairs(payload: Any) -> tuple[list[PairData], int]:
    """Read a list of pairs. Returns the pairs and how many were skipped."""
    if not isinstance(payload, list):
        return [], 0
    pairs: dict[tuple[str, str], PairData] = {}
    skipped = 0
    for item in payload:
        pair = parse_pair(item)
        if pair is None:
            skipped += 1
        else:
            pairs[(pair.chain_id, pair.pair_address)] = pair
    return list(pairs.values()), skipped


def parse_pair(item: Any) -> PairData | None:
    row = _record(item)
    base, quote = _record(row.get("baseToken")), _record(row.get("quoteToken"))
    chain_id = _text(row.get("chainId"))
    pair_address = _text(row.get("pairAddress"))
    token_address = _text(base.get("address"))
    if chain_id is None or pair_address is None or token_address is None:
        return None
    volume, txns = _record(row.get("volume")), _record(row.get("txns"))
    h24, h1 = _record(txns.get("h24")), _record(txns.get("h1"))
    return PairData(
        chain_id=chain_id,
        pair_address=pair_address,
        token_address=token_address,
        dex_id=_text(row.get("dexId")) or "unknown",
        base_symbol=_text(base.get("symbol")) or "?",
        base_name=_text(base.get("name")) or "?",
        quote_symbol=_text(quote.get("symbol")) or "?",
        url=_text(row.get("url")),
        pair_created_at=_from_millis(row.get("pairCreatedAt")),
        price_usd=_amount(row.get("priceUsd")),
        liquidity_usd=_amount(_record(row.get("liquidity")).get("usd")),
        fdv_usd=_amount(row.get("fdv")),
        market_cap_usd=_amount(row.get("marketCap")),
        volume_h24_usd=_amount(volume.get("h24")),
        volume_h1_usd=_amount(volume.get("h1")),
        buys_h24=_count(h24.get("buys")),
        sells_h24=_count(h24.get("sells")),
        buys_h1=_count(h1.get("buys")),
        sells_h1=_count(h1.get("sells")),
        price_change_h24=to_decimal(_record(row.get("priceChange")).get("h24")),
    )
