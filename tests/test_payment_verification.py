"""Unit tests for the links.et deposit verification service."""
from __future__ import annotations

from decimal import Decimal
import unittest

from app.config import settings
from app.services import payment_verification as pv


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: object = None, raw: bool = False) -> None:
        self.status_code = status_code
        self._payload = payload
        self._raw = raw

    def json(self) -> object:
        if self._raw:
            raise ValueError("not json")
        return self._payload


class _FakeClient:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response
        self.calls: list[dict] = []

    async def post(self, url: str, json: object = None, headers: object = None) -> _FakeResponse:
        self.calls.append({"url": url, "json": json, "headers": headers})
        return self._response


class _PollingClient(_FakeClient):
    """Returns a queued 202 from the submit, then resolved polls."""

    def __init__(self, queued: dict, resolved: list[_FakeResponse]) -> None:
        super().__init__(_FakeResponse(202, queued))
        self._resolved = resolved
        self.polls = 0

    async def get(self, url: str, headers: object = None) -> _FakeResponse:
        self.polls += 1
        index = min(self.polls - 1, len(self._resolved) - 1)
        return self._resolved[index]


class PaymentVerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._orig = (
            settings.links_et_api_key,
            settings.links_et_receiver_telebirr_account,
            settings.links_et_receiver_telebirr_name,
            settings.links_et_receiver_cbe_account,
            settings.links_et_receiver_cbe_name,
            settings.links_et_wait_ms,
            settings.links_et_poll_seconds,
            pv._POLL_INTERVAL_S,
        )
        settings.links_et_api_key = "vk_live_test"
        settings.links_et_receiver_telebirr_account = ""
        settings.links_et_receiver_telebirr_name = ""
        settings.links_et_receiver_cbe_account = ""
        settings.links_et_receiver_cbe_name = ""
        settings.links_et_wait_ms = 8000
        settings.links_et_poll_seconds = 5.0
        pv._POLL_INTERVAL_S = 0.01  # keep the polling tests instant

    def tearDown(self) -> None:
        (
            settings.links_et_api_key,
            settings.links_et_receiver_telebirr_account,
            settings.links_et_receiver_telebirr_name,
            settings.links_et_receiver_cbe_account,
            settings.links_et_receiver_cbe_name,
            settings.links_et_wait_ms,
            settings.links_et_poll_seconds,
            pv._POLL_INTERVAL_S,
        ) = self._orig

    async def test_bare_reference_is_sent_as_reference(self) -> None:
        client = _FakeClient(_FakeResponse(200, {"ok": True, "receipt": {}}))
        await pv.verify_deposit(
            value="ABCD1234EF", expect_amount=Decimal("100"), client=client
        )
        body = client.calls[0]["json"]
        self.assertEqual(body["reference"], "ABCD1234EF")
        self.assertNotIn("url", body)
        self.assertEqual(body["expect"]["amount"], 100.0)
        self.assertEqual(body["waitMs"], 8000)
        self.assertEqual(client.calls[0]["headers"]["x-api-key"], "vk_live_test")

    async def test_receipt_link_is_sent_as_url(self) -> None:
        link = "https://transactioninfo.ethiotelecom.et/receipt/ABCD1234EF"
        client = _FakeClient(_FakeResponse(200, {"ok": True, "receipt": {}}))
        await pv.verify_deposit(value=link, client=client)
        body = client.calls[0]["json"]
        self.assertEqual(body["url"], link)
        self.assertNotIn("reference", body)

    async def test_telebirr_receiver_expect_is_included_when_configured(self) -> None:
        settings.links_et_receiver_telebirr_account = "0911000000"
        settings.links_et_receiver_telebirr_name = "Abay Bet"
        client = _FakeClient(_FakeResponse(200, {"ok": True, "receipt": {}}))
        await pv.verify_deposit(
            value="ABCD1234EF", payment_method="TELEBIRR", client=client
        )
        expect = client.calls[0]["json"]["expect"]
        self.assertEqual(expect["receiverAccount"], "0911000000")
        self.assertEqual(expect["receiverName"], "Abay Bet")

    async def test_cbe_receiver_is_used_for_cbe_birr(self) -> None:
        settings.links_et_receiver_telebirr_account = "0911000000"
        settings.links_et_receiver_cbe_account = "1000123456789"
        settings.links_et_receiver_cbe_name = "Abay Bet CBE"
        client = _FakeClient(_FakeResponse(200, {"ok": True, "receipt": {}}))
        await pv.verify_deposit(
            value="https://mbreciept.cbe.com.et/FT123", payment_method="CBE_BIRR", client=client
        )
        expect = client.calls[0]["json"]["expect"]
        self.assertEqual(expect["receiverAccount"], "1000123456789")
        self.assertEqual(expect["receiverName"], "Abay Bet CBE")

    async def test_success_parses_amount_receiver_and_history(self) -> None:
        payload = {
            "ok": True,
            "providerKey": "telebirr",
            "cached": False,
            "receipt": {
                "source": "telebirr-html",
                "receiptNo": "ABCD1234EF",
                "settledAmount": "100 Birr",
            },
            "receiverCheck": {
                "match": True,
                "receiver": {"name": "Abay Bet", "account": "0911****00"},
            },
            "amountCheck": {"match": True, "result": "exact", "paid": 100},
            "history": {"checkedBefore": False},
        }
        client = _FakeClient(_FakeResponse(200, payload))
        result = await pv.verify_deposit(
            value="ABCD1234EF", expect_amount=Decimal("100"), client=client
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.provider_key, "telebirr")
        self.assertEqual(result.source, "telebirr-html")
        self.assertEqual(result.reference, "ABCD1234EF")
        self.assertEqual(result.amount, Decimal("100"))
        self.assertTrue(result.receiver_match)
        self.assertTrue(result.amount_match)
        self.assertEqual(result.amount_result, "exact")
        self.assertFalse(result.checked_before)

    async def test_amount_parsed_from_string_without_amount_check(self) -> None:
        payload = {
            "ok": True,
            "receipt": {"source": "telebirr-html", "settledAmount": "1,500.00 Birr"},
        }
        client = _FakeClient(_FakeResponse(200, payload))
        result = await pv.verify_deposit(
            value="ABCD1234EF", expect_amount=Decimal("1500"), client=client
        )
        self.assertEqual(result.amount, Decimal("1500.00"))
        self.assertTrue(result.amount_match)

    async def test_amount_mismatch_is_reported(self) -> None:
        payload = {
            "ok": True,
            "receipt": {"source": "cbe-pdf", "transferredAmount": 40},
            "amountCheck": {"match": False, "result": "under", "paid": 40},
        }
        client = _FakeClient(_FakeResponse(200, payload))
        result = await pv.verify_deposit(
            value="FT00000000", expect_amount=Decimal("100"), client=client
        )
        self.assertTrue(result.ok)
        self.assertFalse(result.amount_match)
        self.assertEqual(result.amount_result, "under")
        self.assertEqual(result.amount, Decimal("40"))

    async def test_unconfirmed_receipt_returns_not_ok(self) -> None:
        client = _FakeClient(
            _FakeResponse(200, {"ok": False, "error": "parsed PDF but didn't look like a CBE receipt"})
        )
        result = await pv.verify_deposit(value="XXXXXXXX", client=client)
        self.assertFalse(result.ok)
        self.assertIn("CBE", result.message)

    async def test_api_error_raises_with_code(self) -> None:
        client = _FakeClient(
            _FakeResponse(401, {"ok": False, "error": {"code": "invalid_key", "message": "bad key"}})
        )
        with self.assertRaises(pv.PaymentVerificationError) as ctx:
            await pv.verify_deposit(value="ABCD1234EF", client=client)
        self.assertEqual(ctx.exception.code, "invalid_key")
        self.assertFalse(ctx.exception.retryable)

    async def test_queued_202_raises_retryable(self) -> None:
        client = _FakeClient(_FakeResponse(202, {"processingStatus": "queued", "requestId": "abc"}))
        with self.assertRaises(pv.PaymentVerificationError) as ctx:
            await pv.verify_deposit(value="ABCD1234EF", client=client)
        self.assertEqual(ctx.exception.code, "timeout")
        self.assertTrue(ctx.exception.retryable)

    async def test_queued_202_is_polled_until_it_resolves(self) -> None:
        client = _PollingClient(
            {
                "processingStatus": "queued",
                "requestId": "abc",
                "statusUrl": "https://links.et/api/verify/abc",
            },
            [
                _FakeResponse(202, {"processingStatus": "queued"}),
                _FakeResponse(200, {
                    "ok": True,
                    "receipt": {"source": "telebirr-html", "settledAmount": "100 Birr"},
                    "amountCheck": {"match": True, "result": "exact", "paid": 100},
                }),
            ],
        )
        result = await pv.verify_deposit(
            value="ABCD1234EF", expect_amount=Decimal("100"), client=client
        )
        self.assertTrue(result.ok)
        self.assertTrue(result.amount_match)
        self.assertEqual(client.polls, 2)

    async def test_queued_202_without_status_url_still_parks(self) -> None:
        client = _FakeClient(
            _FakeResponse(202, {"processingStatus": "queued", "requestId": "abc"})
        )
        with self.assertRaises(pv.PaymentVerificationError):
            await pv.verify_deposit(value="ABCD1234EF", client=client)

    def test_credit_needs_an_exact_amount_not_a_receiver_verdict(self) -> None:
        def check(receiver_match, amount_match):
            return pv.auto_credit_block_reason(
                pv.ReceiptVerification(
                    ok=True, receiver_match=receiver_match, amount_match=amount_match,
                    amount=Decimal("100"),
                ),
                verifier_configured=True,
                receiver_account="629662",
            )

        self.assertIsNone(check(None, True))       # masked receiver: amount decides
        self.assertIsNone(check(True, True))
        self.assertIsNone(check(False, True))      # reported, not enforced
        self.assertIsNotNone(check(True, False))   # wrong amount is a hard stop
        self.assertIsNotNone(check(None, None))

    async def test_not_configured_raises(self) -> None:
        settings.links_et_api_key = ""
        with self.assertRaises(pv.PaymentVerificationError) as ctx:
            await pv.verify_deposit(value="ABCD1234EF")
        self.assertEqual(ctx.exception.code, "not_configured")
        self.assertFalse(ctx.exception.retryable)


if __name__ == "__main__":
    unittest.main()
