-- A token we have heard about, and where we heard it.
CREATE TABLE tokens (
  chain_id       TEXT        NOT NULL,
  address        TEXT        NOT NULL,
  first_seen_at  TIMESTAMPTZ NOT NULL,
  last_seen_at   TIMESTAMPTZ NOT NULL,
  has_profile    BOOLEAN     NOT NULL DEFAULT FALSE,
  boost_total    INTEGER     NOT NULL DEFAULT 0 CHECK (boost_total >= 0),
  PRIMARY KEY (chain_id, address)
);

CREATE INDEX tokens_first_seen_idx ON tokens (first_seen_at DESC);

-- One row per run of the pipeline, kept whether it worked or not.
CREATE TABLE ingest_runs (
  id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  started_at         TIMESTAMPTZ NOT NULL,
  finished_at        TIMESTAMPTZ,
  status             TEXT        NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'failed')),
  tokens_discovered  INTEGER     NOT NULL DEFAULT 0,
  tokens_new         INTEGER     NOT NULL DEFAULT 0,
  tokens_checked     INTEGER     NOT NULL DEFAULT 0,
  snapshots_written  INTEGER     NOT NULL DEFAULT 0,
  records_skipped    INTEGER     NOT NULL DEFAULT 0,
  errors             JSONB       NOT NULL DEFAULT '[]'
);

-- A trading pair for a token. The facts here do not change between runs.
CREATE TABLE pairs (
  chain_id         TEXT        NOT NULL,
  pair_address     TEXT        NOT NULL,
  token_address    TEXT        NOT NULL,
  dex_id           TEXT        NOT NULL,
  base_symbol      TEXT        NOT NULL,
  base_name        TEXT        NOT NULL,
  quote_symbol     TEXT        NOT NULL,
  url              TEXT,
  pair_created_at  TIMESTAMPTZ,
  first_seen_at    TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (chain_id, pair_address),
  FOREIGN KEY (chain_id, token_address) REFERENCES tokens (chain_id, address)
);

CREATE INDEX pairs_token_idx ON pairs (chain_id, token_address);

-- What a pair looked like at one moment. Append-only: history is the point.
CREATE TABLE pair_snapshots (
  id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id            BIGINT      NOT NULL REFERENCES ingest_runs (id),
  chain_id          TEXT        NOT NULL,
  pair_address      TEXT        NOT NULL,
  captured_at       TIMESTAMPTZ NOT NULL,
  price_usd         NUMERIC,
  liquidity_usd     NUMERIC,
  fdv_usd           NUMERIC,
  market_cap_usd    NUMERIC,
  volume_h24_usd    NUMERIC,
  volume_h1_usd     NUMERIC,
  buys_h24          INTEGER,
  sells_h24         INTEGER,
  buys_h1           INTEGER,
  sells_h1          INTEGER,
  price_change_h24  NUMERIC,
  score             SMALLINT    NOT NULL CHECK (score BETWEEN 0 AND 100),
  score_parts       JSONB       NOT NULL,
  flags             TEXT[]      NOT NULL DEFAULT '{}',
  FOREIGN KEY (chain_id, pair_address) REFERENCES pairs (chain_id, pair_address),
  -- A run records each pair once, so a retried write cannot double up.
  UNIQUE (run_id, chain_id, pair_address)
);

CREATE INDEX pair_snapshots_pair_time_idx
  ON pair_snapshots (chain_id, pair_address, captured_at DESC);
