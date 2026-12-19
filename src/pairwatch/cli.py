"""Command line: `pairwatch migrate | ingest | watch | top | runs`."""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal

from . import store
from .client import DexscreenerClient
from .db import connect, database_url, migrate
from .ingest import RunResult, Settings, run_once


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pairwatch", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="create or update the database tables")
    commands.add_parser("ingest", help="run the pipeline once")
    watch = commands.add_parser("watch", help="run the pipeline on a timer")
    watch.add_argument("--interval", type=int, default=300, help="seconds between runs")
    top = commands.add_parser("top", help="show the highest-scoring pairs")
    top.add_argument("--limit", type=int, default=20)
    commands.add_parser("runs", help="show recent pipeline runs")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with connect(database_url()) as conn:
        applied = migrate(conn)
        if args.command == "migrate":
            print("applied: " + ", ".join(applied) if applied else "nothing to apply")
        elif args.command == "ingest":
            with DexscreenerClient() as client:
                result = run_once(conn, client, now=_now(), settings=_settings())
            _print_result(result)
            return 0 if result.status in ("ok", "partial", "skipped") else 1
        elif args.command == "watch":
            _watch(conn, max(args.interval, 30))
        elif args.command == "top":
            _print_top(store.top_pairs(conn, limit=args.limit))
        elif args.command == "runs":
            for run in store.recent_runs(conn):
                print(
                    f"#{run['id']}  {run['started_at']:%Y-%m-%d %H:%M}  {run['status']:<8}"
                    f"new {run['tokens_new']:>3}  checked {run['tokens_checked']:>3}  "
                    f"snapshots {run['snapshots_written']:>3}  errors {len(run['errors'])}"
                )
    return 0


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _settings() -> Settings:
    return Settings(
        track_hours=int(os.environ.get("PAIRWATCH_TRACK_HOURS", "72")),
        max_tokens=int(os.environ.get("PAIRWATCH_MAX_TOKENS", "300")),
    )


def _watch(conn, interval: int) -> None:  # noqa: ANN001
    print(f"running every {interval}s; Ctrl+C to stop")
    with DexscreenerClient() as client:
        try:
            while True:
                try:
                    _print_result(run_once(conn, client, now=_now(), settings=_settings()))
                except Exception as error:  # noqa: BLE001 - keep the timer alive
                    print(f"run failed: {type(error).__name__}: {error}")
                time.sleep(interval)
        except KeyboardInterrupt:
            print("stopped")


def _print_result(result: RunResult) -> None:
    if not result.ran:
        print("skipped: another run is in progress")
        return
    c = result.counts
    print(
        f"run #{result.run_id} {result.status}: {c['tokens_discovered']} discovered "
        f"({c['tokens_new']} new), {c['tokens_checked']} checked, "
        f"{c['snapshots_written']} snapshots, {c['records_skipped']} skipped"
    )
    for error in result.errors:
        print(f"  error: {error}")


def _money(value: Decimal | None) -> str:
    if value is None:
        return "-"
    if value >= 1_000_000:
        return f"${value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"${value / 1_000:.1f}k"
    return f"${value:.0f}"


def _age(created: datetime | None, now: datetime) -> str:
    if created is None:
        return "-"
    hours = (now - created).total_seconds() / 3600
    return f"{hours:.0f}h" if hours < 48 else f"{hours / 24:.0f}d"


def _print_top(rows: list[dict]) -> None:
    if not rows:
        print("nothing yet: run `pairwatch ingest` first")
        return
    now = _now()
    print(f"{'score':>5}  {'symbol':<12} {'chain':<9} {'age':>5} {'liquidity':>10} "
          f"{'vol 24h':>9} {'seen':>4}  flags")
    for row in rows:
        print(
            f"{row['score']:>5}  {row['base_symbol'][:12]:<12} {row['chain_id'][:9]:<9} "
            f"{_age(row['pair_created_at'], now):>5} {_money(row['liquidity_usd']):>10} "
            f"{_money(row['volume_h24_usd']):>9} {row['snapshots']:>4}  "
            f"{', '.join(row['flags']) or '-'}"
        )


if __name__ == "__main__":
    raise SystemExit(main())
