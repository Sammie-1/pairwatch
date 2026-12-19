"""A small client for the public Dexscreener API.

It retries what is worth retrying (rate limits, server errors, dropped
connections) with backoff, and gives up at once on what is not (a 4xx means
the request itself is wrong, and sending it again will not fix it).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any

import httpx

from .models import Discovery, PairData, parse_discoveries, parse_pairs

BASE_URL = "https://api.dexscreener.com"

# The API accepts up to 30 token addresses in one call.
BATCH_SIZE = 30


class DexscreenerError(Exception):
    """The API could not be reached or answered with something unusable."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def batches(items: Iterable[str], size: int = BATCH_SIZE) -> list[list[str]]:
    unique = list(dict.fromkeys(items))
    return [unique[i : i + size] for i in range(0, len(unique), size)]


class DexscreenerClient:
    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 20.0,
        max_attempts: int = 4,
        max_wait: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url,
            transport=transport,
            timeout=timeout,
            headers={"Accept": "application/json", "User-Agent": "pairwatch"},
        )
        self._max_attempts = max_attempts
        self._max_wait = max_wait
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> DexscreenerClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def latest_profiles(self) -> tuple[list[Discovery], int]:
        return parse_discoveries(self._get("/token-profiles/latest/v1"), source="profile")

    def latest_boosts(self) -> tuple[list[Discovery], int]:
        return parse_discoveries(self._get("/token-boosts/latest/v1"), source="boost")

    def pairs_for_tokens(self, chain_id: str, addresses: list[str]) -> tuple[list[PairData], int]:
        """Pairs for up to BATCH_SIZE token addresses on one chain."""
        if not addresses:
            return [], 0
        if len(addresses) > BATCH_SIZE:
            raise ValueError(f"at most {BATCH_SIZE} addresses per call")
        path = f"/tokens/v1/{_segment(chain_id)}/{','.join(_segment(a) for a in addresses)}"
        return parse_pairs(self._get(path))

    def _get(self, path: str) -> Any:
        last: DexscreenerError | None = None
        for attempt in range(1, self._max_attempts + 1):
            wait = min(2.0 ** (attempt - 1), self._max_wait)
            try:
                response = self._http.get(path)
            except httpx.HTTPError as error:
                last = DexscreenerError(f"request failed: {type(error).__name__}")
            else:
                if response.status_code == 429 or response.status_code >= 500:
                    last = DexscreenerError(
                        f"HTTP {response.status_code}", status=response.status_code
                    )
                    wait = _retry_after(response, wait, self._max_wait)
                elif response.status_code >= 400:
                    raise DexscreenerError(
                        f"HTTP {response.status_code}", status=response.status_code
                    )
                else:
                    try:
                        return response.json()
                    except ValueError as error:
                        raise DexscreenerError(
                            "response was not JSON", status=response.status_code
                        ) from error
            if attempt < self._max_attempts:
                self._sleep(wait)
        assert last is not None
        raise last


def _segment(value: str) -> str:
    """Addresses go into the URL path, so they must not be able to change it."""
    if not value or not all(c.isalnum() or c in "-_.:" for c in value):
        raise ValueError("unexpected characters in a chain id or address")
    return value


def _retry_after(response: httpx.Response, fallback: float, ceiling: float) -> float:
    header = response.headers.get("Retry-After", "")
    try:
        seconds = float(header)
    except ValueError:
        return fallback
    return min(max(seconds, 0.0), ceiling)
