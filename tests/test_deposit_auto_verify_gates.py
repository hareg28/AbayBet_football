"""Fail-closed checks for automatic deposit crediting."""
from __future__ import annotations

from decimal import Decimal
import unittest

from app.services.payment_verification import (
    ReceiptVerification,
    auto_credit_block_reason,
)


class AutomaticDepositCreditGateTests(unittest.TestCase):
    def test_missing_verifier_blocks_auto_credit(self) -> None:
        reason = auto_credit_block_reason(
            None,
            verifier_configured=False,
            receiver_account="0911000000",
        )
        self.assertIn("not configured", reason)

    def test_missing_provider_account_blocks_auto_credit(self) -> None:
        result = ReceiptVerification(ok=True, receiver_match=True, amount_match=True)
        reason = auto_credit_block_reason(
            result,
            verifier_configured=True,
            receiver_account=" ",
        )
        self.assertIn("receiver account", reason)

    def test_unconfirmed_receipt_blocks_auto_credit(self) -> None:
        result = ReceiptVerification(ok=False, message="receipt unavailable")
        reason = auto_credit_block_reason(
            result,
            verifier_configured=True,
            receiver_account="0911000000",
        )
        self.assertIn("receipt could not be confirmed", reason)

    def test_amount_match_credits_without_a_receiver_verdict(self) -> None:
        """A masked receipt number reads as ``null``; the amount is the decider."""
        result = ReceiptVerification(
            ok=True,
            receiver_match=None,
            amount_match=True,
        )
        self.assertIsNone(
            auto_credit_block_reason(
                result,
                verifier_configured=True,
                receiver_account="0911000000",
            )
        )

    def test_unconfirmed_amount_match_blocks_auto_credit(self) -> None:
        result = ReceiptVerification(
            ok=True,
            receiver_match=True,
            amount_match=None,
        )
        reason = auto_credit_block_reason(
            result,
            verifier_configured=True,
            receiver_account="0911000000",
        )
        self.assertIn("amount", reason)

    def test_exact_receiver_and_amount_allow_auto_credit(self) -> None:
        result = ReceiptVerification(
            ok=True,
            receiver_match=True,
            amount_match=True,
            amount=Decimal("25.00"),
        )
        self.assertIsNone(
            auto_credit_block_reason(
                result,
                verifier_configured=True,
                receiver_account="0911000000",
            )
        )


if __name__ == "__main__":
    unittest.main()
