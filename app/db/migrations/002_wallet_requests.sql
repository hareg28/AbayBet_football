CREATE TABLE IF NOT EXISTS wallet_requests (
    id              BIGSERIAL PRIMARY KEY,
    user_id         BIGINT NOT NULL REFERENCES users (id),
    request_type    TEXT NOT NULL CHECK (request_type IN ('DEPOSIT')),
    amount          NUMERIC(14,2) NOT NULL CHECK (amount > 0),
    status          TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED')),
    note            TEXT,
    reviewed_by     BIGINT,
    reviewed_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_wallet_requests_user_created
    ON wallet_requests (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_wallet_requests_pending
    ON wallet_requests (status, created_at)
    WHERE status = 'PENDING';
