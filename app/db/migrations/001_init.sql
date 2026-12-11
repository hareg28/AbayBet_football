-- ===========================================================================
-- 001_init.sql — core schema for the Telegram Football Betting Bot
--
-- Money is stored as NUMERIC(14,2) (never FLOAT/DOUBLE) to avoid binary
-- rounding drift. All timestamps are TIMESTAMPTZ stored in UTC.
-- ===========================================================================

CREATE TABLE IF NOT EXISTS users (
    id          BIGSERIAL PRIMARY KEY,
    telegram_id BIGINT       NOT NULL UNIQUE,
    username    TEXT,
    first_name  TEXT,
    -- Database-level guard: a balance can never become negative even if a
    -- buggy application path tries to over-withdraw.
    balance     NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (balance >= 0),
    is_banned   BOOLEAN      NOT NULL DEFAULT FALSE,
    language    TEXT         NOT NULL DEFAULT 'en',
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS matches (
    id                  BIGSERIAL PRIMARY KEY,
    external_fixture_id TEXT        NOT NULL UNIQUE,
    league              TEXT,
    home_team           TEXT        NOT NULL,
    away_team           TEXT        NOT NULL,
    kickoff_at          TIMESTAMPTZ NOT NULL,
    -- UPCOMING -> LIVE -> FINISHED, or VOID for postponed/abandoned fixtures.
    status              TEXT        NOT NULL DEFAULT 'UPCOMING'
                        CHECK (status IN ('UPCOMING', 'LIVE', 'FINISHED', 'VOID')),
    home_goals          INTEGER,
    away_goals          INTEGER,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_matches_status_kickoff
    ON matches (status, kickoff_at);

CREATE TABLE IF NOT EXISTS markets (
    id            BIGSERIAL PRIMARY KEY,
    match_id      BIGINT NOT NULL REFERENCES matches (id) ON DELETE CASCADE,
    market_type   TEXT   NOT NULL
                  CHECK (market_type IN ('1X2', 'OVER_UNDER', 'CORRECT_SCORE')),
    -- e.g. HOME / DRAW / AWAY, OVER_2.5 / UNDER_2.5, CS:2-1 / OTHER
    selection_key TEXT   NOT NULL,
    line_value    NUMERIC(4,2),
    odds          NUMERIC(8,3) NOT NULL CHECK (odds > 1.000),
    is_open       BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (match_id, market_type, selection_key)
);

CREATE INDEX IF NOT EXISTS idx_markets_match_open
    ON markets (match_id, is_open);

CREATE TABLE IF NOT EXISTS bets (
    id               BIGSERIAL PRIMARY KEY,
    user_id          BIGINT NOT NULL REFERENCES users (id),
    match_id         BIGINT NOT NULL REFERENCES matches (id),
    market_id        BIGINT NOT NULL REFERENCES markets (id),
    selection_key    TEXT   NOT NULL,
    -- Odds are snapshotted at placement so later line movement never alters
    -- an accepted ticket.
    locked_odds      NUMERIC(8,3)  NOT NULL,
    stake            NUMERIC(14,2) NOT NULL CHECK (stake > 0),
    potential_payout NUMERIC(14,2) NOT NULL,
    status           TEXT NOT NULL DEFAULT 'PENDING'
                     CHECK (status IN ('PENDING', 'WON', 'LOST', 'VOID')),
    settled_at       TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_bets_match_status ON bets (match_id, status);
CREATE INDEX IF NOT EXISTS idx_bets_user_created ON bets (user_id, created_at DESC);

-- Append-only financial audit trail. Rows are never updated or deleted.
CREATE TABLE IF NOT EXISTS ledger_entries (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users (id),
    bet_id          BIGINT REFERENCES bets (id),
    entry_type      TEXT NOT NULL CHECK (entry_type IN (
                        'DEPOSIT', 'WITHDRAWAL', 'BET_STAKE',
                        'BET_WIN', 'BET_VOID_REFUND', 'ADMIN_ADJUST')),
    amount          NUMERIC(14,2) NOT NULL,
    balance_after   NUMERIC(14,2) NOT NULL,
    -- The UNIQUE constraint is the database-level guarantee that a winning
    -- bet can never be settled/payed twice.
    idempotency_key TEXT   NOT NULL UNIQUE,
    meta            JSONB  NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ledger_user_created
    ON ledger_entries (user_id, created_at DESC);
