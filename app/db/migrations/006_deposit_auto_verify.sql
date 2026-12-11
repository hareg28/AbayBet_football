-- ===========================================================================
-- 006_deposit_auto_verify.sql — automatic deposit verification.
--   * store the payer's transaction reference (from the Telebirr/CBE SMS)
--   * record how the deposit was verified (AUTO vs ADMIN)
--   * block reuse of a transaction reference across requests
-- ===========================================================================

ALTER TABLE wallet_requests
    ADD COLUMN IF NOT EXISTS payment_ref TEXT,
    ADD COLUMN IF NOT EXISTS verified_via TEXT;

-- One live request per reference: prevents crediting the same payment twice.
CREATE UNIQUE INDEX IF NOT EXISTS idx_wallet_requests_payment_ref
    ON wallet_requests (lower(payment_ref))
    WHERE payment_ref IS NOT NULL AND status <> 'REJECTED';
