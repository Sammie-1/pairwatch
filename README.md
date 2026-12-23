# pairwatch

A data pipeline that watches newly listed token pairs on decentralised
exchanges, records how each one changes over time, and scores it.

New tokens appear by the thousand and most are worthless or traps. A single
look at one tells you little; what matters is how its pool, volume and trading
behave over the following hours. pairwatch keeps that history and turns it into
a score that always comes with its reasons.

It is a screen for deciding what deserves a human look. It is not a prediction
and not financial advice.

```
score  symbol       chain       age  liquidity   vol 24h seen  flags
   97  AGI          robinhood   11h    $175.4k     $1.3M    2  -
   82  HYDRA        base         3h     $36.6k   $102.5k    2  -
   77  CBUCKS       solana      74d    $198.8k    $44.0k    2  -
   71  CLANKER      solana      11h     $39.5k     $2.3M    2  wash_like_turnover
```

## What a run does

1. **Discover.** Read Dexscreener's latest token profiles and boosts, and
   record any token not seen before.
2. **Re-check.** Fetch current pair data for every token still inside its
   tracking window (72 hours by default), not only the ones found just now.
   This is the step that builds history.
3. **Score and store.** Score each pair, comparing it with the previous look,
   and append a snapshot. Snapshots are never updated.

## Design decisions

**History is append-only.** `pair_snapshots` gets one row per pair per run.
Nothing overwrites an earlier row, so any score can be traced back to the
numbers that produced it, and a change between two looks (a pool that halves)
can be detected.

**Every run is recorded, including the failed ones.** `ingest_runs` holds what
each run discovered, checked, wrote and skipped, and the errors it met. A run
that could not finish says so; it does not just leave a gap.

**One thing failing does not lose the rest.** If one feed or one batch of
lookups fails, the run continues and is marked `partial` with the errors
listed. Only when nothing could be fetched is it `failed`. Tracked tokens are
still re-checked when discovery is down.

**One run at a time.** A PostgreSQL advisory lock means a slow run and the
next scheduled one cannot interleave. The second one skips.

**A run's snapshots land together or not at all.** They are written in one
transaction, and a unique key on (run, pair) means a retry cannot double them
up. No transaction is held open while waiting on the network.

**The API is treated as untrusted.** Fields come and go (a pair on a bonding
curve reports no liquidity at all). Optional numbers that are missing or
nonsense become `NULL`; a record with no address is dropped and counted.
Nothing is guessed. Addresses are checked before they go into a URL.

**Retries are selective.** Rate limits, server errors and dropped connections
are retried with backoff, honouring `Retry-After` up to a ceiling. A 4xx is
not retried: the request is wrong and repeating it will not help.

**Numbers are exact.** Prices and amounts are parsed to `Decimal` and stored
as `NUMERIC`, never as floats.

**Scoring is a pure function.** Same inputs, same answer; the clock is an
argument. That makes it testable down to each boundary.

## The score

Out of 100, from five parts:

| Part | Points | What earns them |
| --- | --- | --- |
| Liquidity | 30 | Pool size, on a log scale from $5k to $250k |
| Age | 20 | Most for 1 to 24 hours old; less when brand new or old |
| Activity | 20 | Trades in 24 hours, on a log scale from 20 to 2,000 |
| Turnover | 15 | Daily volume between 0.2 and 8 times the pool |
| Balance | 15 | Buys making up 45% to 70% of trades |

Flags record anything that looks wrong, and some cap the score however good
the rest looks:

| Flag | Meaning | Effect |
| --- | --- | --- |
| `liquidity_dropped` | The pool is half or less of what it was at the last look | Score capped at 10 |
| `no_sells` | 20 or more trades, none of them sells | Score capped at 15 |
| `no_liquidity` | The exchange reports no pool | Score capped at 35 |
| `thin_liquidity` | Pool under $5k | No liquidity points |
| `wash_like_turnover` | Daily volume over 25 times the pool | No turnover points |
| `valuation_far_above_liquidity` | Valuation over 200 times the pool | 10 points off |

The thresholds are judgement calls, written down in one file
(`src/pairwatch/scoring.py`) so they are easy to argue with and change. They
have not been validated against outcomes; that needs weeks of history first.

## Running it

Needs Python 3.11 or newer. No Docker, and no API key: the Dexscreener
endpoints used are public.

```bash
python -m venv .venv
.venv/Scripts/activate            # Windows; use `source .venv/bin/activate` elsewhere
pip install -e ".[dev]"

pairwatch ingest                  # run once
pairwatch top                     # highest-scoring pairs
pairwatch runs                    # recent runs and how they went
pairwatch watch --interval 300    # run every five minutes
pairwatch serve --ingest-every 300   # API and dashboard, with the pipeline on a timer
```

`serve` listens on http://127.0.0.1:8000. The dashboard is at `/`, the API
under `/api`, and interactive API documentation at `/api/docs`.

With `DATABASE_URL` unset, pairwatch starts its own PostgreSQL in `.pgdata/`.
Set `DATABASE_URL` to use a real server. See `.env.example` for the settings.

## Deploying

The repository is set up to run as two free pieces sharing one database:

- **The web service** (API and dashboard) on Render, from `render.yaml`.
- **The pipeline** as a GitHub Actions job (`.github/workflows/ingest.yml`),
  meant to run every ten minutes. Its timer is switched off until the project
  is deployed; the file says how to turn it on.

They are separate on purpose. A free web service sleeps when nobody visits, and
a pipeline that sleeps leaves holes in the history. Run from a scheduler, it
keeps recording whether or not anyone is looking, and the web service can stay
read-only.

Both need one setting, `DATABASE_URL`, pointing at any PostgreSQL (a free Neon
database works). Set it as an environment variable on the web service and as a
repository secret for the job. The tables are created on first start.

## The API

Read-only JSON. It needs no key, because nothing it offers can change anything:
its database connections are opened read-only, so PostgreSQL itself refuses a
write.

| Route | Returns |
| --- | --- |
| `GET /api/pairs` | Each token's best pair, highest score first. Filters: `chain`, `min_score`, `hide_flagged`, `limit` |
| `GET /api/pairs/{chain}/{address}` | One pair and its snapshots, oldest first. `history` limits how many |
| `GET /api/runs` | Recent pipeline runs and what went wrong in each |
| `GET /api/stats` | Totals, pairs per chain and the last finished run |
| `GET /api/health` | Whether the database answers |

Money is sent as strings (`"0.0000004108"`), so no precision is lost on the
way to the browser. Filters are validated before they reach a query.

## The dashboard

Three pages, plain HTML, CSS and JavaScript with no build step:

- **Pairs:** the scored list, with filters, and a line saying how fresh the
  data is. It warns when the last run failed or nothing has run for 30 minutes.
- **A pair:** the score, each warning in plain words, where every point came
  from, charts of score and pool size over time, and a table of every look.
- **Runs:** every pipeline run and what went wrong in it.

Token names and symbols are written by strangers, so the page writes them as
text, never as HTML, and is served with a content security policy that allows
no inline or third-party script. Charts can be read with the keyboard, and the
table under them carries the same numbers. Fonts are Atkinson Hyperlegible Next
and Mono (SIL Open Font License), self-hosted; they were designed to keep
lookalike characters such as 0 and O apart, which matters for addresses.

## Tests

```bash
pytest
ruff check .
```

122 tests. The storage, pipeline and API tests run against a real PostgreSQL, not a
mock, and the API is replaced by responses recorded from the live service
(`tests/fixtures/`), fed through the real parsers. They cover:

- parsing: missing and nonsense fields, duplicates, exact numbers
- the client: backoff, `Retry-After`, giving up, no retry on 4xx, bad JSON,
  addresses that try to rewrite the URL
- scoring: every part at its boundaries, every flag and cap
- the pipeline: history accumulating, tokens re-checked after leaving the
  feeds, the tracking window, partial and failed runs, the run lock, a crash
  mid-write leaving nothing half-stored
- the API: filters, refused inputs, exact money, history order, 404s, and that
  its connections cannot write

## Not built yet

- Checking the score against what later happened to each pair.
- Sources beyond Dexscreener's profile and boost feeds, which only surface
  tokens whose owners paid for a listing or promotion.
- Pruning or downsampling old snapshots.

## Layout

```
migrations/          the schema
src/pairwatch/
  models.py          data shapes and tolerant parsing of API JSON
  client.py          Dexscreener client with selective retries
  scoring.py         the score, as a pure function
  store.py           every SQL statement
  ingest.py          one run of the pipeline
  db.py              connection and migrations
  api.py             the read-only HTTP API
  web/               the dashboard
  cli.py             the command line
tests/               122 tests and recorded API responses
```
