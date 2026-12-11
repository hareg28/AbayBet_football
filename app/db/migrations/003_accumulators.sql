-- ===========================================================================
-- 003_accumulators.sql — multi-leg accumulator ("parlay") tickets and the
-- expanded market catalogue (Both Teams To Score + Double Chance).
--
-- A single ticket lives in `bets`; each of its selections lives in `bet_legs`.
-- Single bets keep bet_type = 'SINGLE' and populate match_id/market_id directly;
-- accumulator tickets leave those NULL and are defined entirely by their legs.
-- ===========================================================================

-- Accumulator tickets span multiple fixtures, so the per-ticket fixture columns
-- must become nullable. The foreign keys are untouched (NULL is allowed).
ALTER TABLE bets ALTER COLUMN match_id DROP NOT NULL;
ALTER TABLE bets ALTER COLUMN market_id DROP NOT NULL;

ALTER TABLE bets
    ADD COLUMN IF NOT EXISTS bet_type TEXT NOT NULL DEFAULT 'SINGLE'
    CHECK (bet_type IN ('SINGLE', 'ACCUMULATOR'));

-- Widen the market catalogue. The original inline CHECK was auto-named by
-- PostgreSQL, so we drop it by that name and re-add the superset.
ALTER TABLE markets DROP CONSTRAINT IF EXISTS markets_market_type_check;
ALTER TABLE markets
    ADD CONSTRAINT markets_market_type_check
    CHECK (market_type IN ('1X2', 'OVER_UNDER', 'CORRECT_SCORE', 'BTTS', 'DOUBLE_CHANCE'));

CREATE TABLE IF NOT EXISTS bet_legs (
    id            BIGSERIAL PRIMARY KEY,
    bet_id        BIGINT NOT NULL REFERENCES bets (id) ON DELETE CASCADE,
    match_id      BIGINT NOT NULL REFERENCES matches (id),
    market_id     BIGINT NOT NULL REFERENCES markets (id),
    selection_key TEXT   NOT NULL,
    -- Odds snapshotted at placement, same guarantee as bets.locked_odds.
    locked_odds   NUMERIC(8,3) NOT NULL,
    leg_status    TEXT   NOT NULL DEFAULT 'PENDING'
                  CHECK (leg_status IN ('PENDING', 'WON', 'LOST', 'VOID')),
    settled_at    TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- One selection per market within a ticket.
    UNIQUE (bet_id, market_id)
);

CREATE INDEX IF NOT EXISTS idx_bet_legs_match_status
    ON bet_legs (match_id, leg_status);
CREATE INDEX IF NOT EXISTS idx_bet_legs_bet
    ON bet_legs (bet_id);
