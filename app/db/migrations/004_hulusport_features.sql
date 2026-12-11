-- ===========================================================================
-- 004_hulusport_features.sql — HuluSport Ethiopia feature expansion:
--   * Live in-play betting & Cashout
--   * Multi-bet accumulator win bonus & Booking codes
--   * Ethiopian payment channels (Telebirr, CBE Birr, Chapa, Amole) + Withdrawals
--   * Jackpots (Mega 13 & Daily 8)
--   * Instant Games (Aviator, Keno, Virtual Football)
-- ===========================================================================

-- 1. Bets: allow CASHOUT status, track cashout amount, accumulator win bonus, booking code.
ALTER TABLE bets DROP CONSTRAINT IF EXISTS bets_status_check;
ALTER TABLE bets
    ADD CONSTRAINT bets_status_check
    CHECK (status IN ('PENDING', 'WON', 'LOST', 'VOID', 'CASHOUT'));

ALTER TABLE bets
    ADD COLUMN IF NOT EXISTS cashout_amount NUMERIC(14,2),
    ADD COLUMN IF NOT EXISTS bonus_pct NUMERIC(5,2) NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS booking_code TEXT;

-- 2. Ledger: allow CASHOUT, JACKPOT_*, GAME_*, CASHBACK, REFERRAL_BONUS.
ALTER TABLE ledger_entries DROP CONSTRAINT IF EXISTS ledger_entries_entry_type_check;
ALTER TABLE ledger_entries
    ADD CONSTRAINT ledger_entries_entry_type_check
    CHECK (entry_type IN (
        'DEPOSIT', 'WITHDRAWAL', 'BET_STAKE', 'BET_WIN', 'BET_VOID_REFUND',
        'ADMIN_ADJUST', 'CASHOUT', 'JACKPOT_STAKE', 'JACKPOT_WIN',
        'GAME_STAKE', 'GAME_WIN', 'CASHBACK', 'REFERRAL_BONUS'
    ));

-- 3. Wallet requests: allow WITHDRAWAL and Ethiopian payment channel metadata.
ALTER TABLE wallet_requests DROP CONSTRAINT IF EXISTS wallet_requests_request_type_check;
ALTER TABLE wallet_requests
    ADD CONSTRAINT wallet_requests_request_type_check
    CHECK (request_type IN ('DEPOSIT', 'WITHDRAWAL'));

ALTER TABLE wallet_requests
    ADD COLUMN IF NOT EXISTS payment_method TEXT NOT NULL DEFAULT 'TELEBIRR',
    ADD COLUMN IF NOT EXISTS account_ref TEXT;

-- 4. Markets: add HANDICAP and ODD_EVEN.
ALTER TABLE markets DROP CONSTRAINT IF EXISTS markets_market_type_check;
ALTER TABLE markets
    ADD CONSTRAINT markets_market_type_check
    CHECK (market_type IN (
        '1X2', 'OVER_UNDER', 'CORRECT_SCORE', 'BTTS', 'DOUBLE_CHANCE',
        'HANDICAP', 'ODD_EVEN'
    ));

-- 5. Booking codes for sharing & loading bet slips.
CREATE TABLE IF NOT EXISTS booking_codes (
    code        TEXT PRIMARY KEY,
    market_ids  JSONB NOT NULL,
    created_by  BIGINT REFERENCES users (id),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 6. Jackpots (Weekly Mega 13 & Daily 8).
CREATE TABLE IF NOT EXISTS jackpots (
    id          BIGSERIAL PRIMARY KEY,
    slug        TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    prize_pool  NUMERIC(14,2) NOT NULL,
    ticket_cost NUMERIC(14,2) NOT NULL,
    closes_at   TIMESTAMPTZ NOT NULL,
    status      TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED', 'SETTLED')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS jackpot_matches (
    id          BIGSERIAL PRIMARY KEY,
    jackpot_id  BIGINT NOT NULL REFERENCES jackpots (id) ON DELETE CASCADE,
    match_order INTEGER NOT NULL,
    league      TEXT,
    home_team   TEXT NOT NULL,
    away_team   TEXT NOT NULL,
    kickoff_at  TIMESTAMPTZ NOT NULL,
    result      TEXT CHECK (result IN ('1', 'X', '2'))
);

CREATE TABLE IF NOT EXISTS jackpot_tickets (
    id              BIGSERIAL PRIMARY KEY,
    jackpot_id      BIGINT NOT NULL REFERENCES jackpots (id) ON DELETE CASCADE,
    user_id         BIGINT NOT NULL REFERENCES users (id),
    picks           JSONB NOT NULL,
    stake           NUMERIC(14,2) NOT NULL,
    correct_count   INTEGER,
    payout          NUMERIC(14,2) NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'WON', 'LOST')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 7. Instant & Crash game rounds (Aviator, Keno, Virtual Football).
CREATE TABLE IF NOT EXISTS game_rounds (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users (id),
    game_type   TEXT NOT NULL CHECK (game_type IN ('AVIATOR', 'KENO', 'VIRTUAL_FOOTBALL')),
    stake       NUMERIC(14,2) NOT NULL CHECK (stake > 0),
    payout      NUMERIC(14,2) NOT NULL DEFAULT 0,
    multiplier  NUMERIC(8,2) NOT NULL DEFAULT 0,
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_game_rounds_user_created
    ON game_rounds (user_id, created_at DESC);
