"""Confirm deposit receipts against the bank through the links.et API.

links.et (https://links.et) fetches an Ethiopian payment receipt from the
provider's own record over an Ethiopia-egress link, parses it, and returns one
JSON envelope for every bank and wallet. That lets us confirm a deposit really
happened instead of trusting the reference a user typed in.

Only :func:`verify_deposit` talks to the network. It posts to
``POST /api/verify`` with the ``x-api-key`` header, optionally sending the
``expect`` block so the answer says whether the money reached *our* account and
whether the amount is right (``receiverCheck`` / ``amountCheck``).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
import time

import httpx

from app.config import settings

# Amount fields that hold "what the receiver got", most specific first. Field
# names differ per provider and some (telebirr, Awash) carry a unit suffix, so
# every value is run through :func:`_to_decimal`.
_AMOUNT_KEYS = (
    "settledAmount",
    "transferredAmount",
    "creditAmount",
    "paidAmount",
    "amount",
    "totalAmountPaid",
    "totalAmount",
)
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")


class PaymentVerificationError(RuntimeError):
    """Raised when a receipt could not be checked (config, network or API error).

    ``code`` mirrors links.et's own error codes where one is available;
    ``retryable`` tells the caller whether a later attempt might succeed.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "verify_error",
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class ReceiptVerification:
    """The outcome of a deposit check."""

    ok: bool
    provider_key: str | None = None
    source: str | None = None
    reference: str | None = None
    # What reached the receiver, in birr (``None`` when the receipt omits it).
    amount: Decimal | None = None
    currency: str | None = None
    receiver_name: str | None = None
    receiver_account: str | None = None
    # ``True``/``False``/``None`` — ``None`` means "the receipt cannot tell".
    receiver_match: bool | None = None
    amount_match: bool | None = None
    amount_result: str | None = None  # exact | over | under
    checked_before: bool | None = None
    message: str | None = None
    cached: bool = False


def auto_credit_block_reason(
    result: ReceiptVerification | None,
    *,
    verifier_configured: bool,
    receiver_account: str,
) -> str | None:
    """Require a confirmed receipt and an exact amount to credit automatically.

    The receiver check is *reported*, not enforced: Ethiopian receipts mostly
    print the credited party as a masked number, so ``receiverCheck.match`` is
    routinely ``null`` (or ``false`` against a merchant short code) even when the
    payment really did reach us. The amount is the decider; the caller records
    ``receiver_match`` and flags it to an admin.
    """
    if not verifier_configured:
        return "links.et verification is not configured"
    if not receiver_account.strip():
        return "receiver account is not configured for this payment method"
    if result is None or not result.ok:
        message = result.message if result is not None else None
        return f"receipt could not be confirmed ({message or 'no receipt match'})"
    if result.amount_match is not True:
        shown = f"{result.amount} Birr" if result.amount is not None else "an unconfirmed amount"
        return f"amount did not match the receipt ({shown})"
    return None


def is_configured() -> bool:
    """Whether a links.et API key is present so receipts can be verified."""
    return bool(settings.links_et_api_key)


def _to_decimal(value: object) -> Decimal | None:
    """Coerce a provider amount (number or ``"100 Birr"``) to a Decimal."""
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            return Decimal(str(value))
        except InvalidOperation:
            return None
    if isinstance(value, str):
        match = _NUMBER_RE.search(value.replace(",", ""))
        if match:
            try:
                return Decimal(match.group())
            except InvalidOperation:
                return None
    return None


def _extract_amount(
    receipt: dict | None, amount_check: dict | None
) -> Decimal | None:
    """Pull the receiver-side amount out of a links.et receipt."""
    if isinstance(amount_check, dict) and amount_check.get("paid") is not None:
        parsed = _to_decimal(amount_check["paid"])
        if parsed is not None:
            return parsed
    if not isinstance(receipt, dict):
        return None
    transaction = receipt.get("transaction")
    if isinstance(transaction, dict):
        parsed = _to_decimal(transaction.get("amount"))
        if parsed is not None:
            return parsed
    for key in _AMOUNT_KEYS:
        if key in receipt:
            parsed = _to_decimal(receipt.get(key))
            if parsed is not None:
                return parsed
    return None


def _extract_reference(receipt: dict | None) -> str | None:
    if not isinstance(receipt, dict):
        return None
    for key in ("reference", "receiptNo", "transactionId", "invoiceNo"):
        value = receipt.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _build_payload(
    value: str,
    expect_amount: Decimal | None,
    receiver_account: str,
    receiver_name: str,
) -> dict[str, object]:
    """Build the ``POST /api/verify`` body from a reference or receipt link."""
    body: dict[str, object] = {}
    cleaned = value.strip()
    if cleaned.lower().startswith(("http://", "https://")):
        body["url"] = cleaned
    else:
        # Bare references resolve directly for telebirr; other providers need
        # the full receipt link (links.et reports ``invalid_request`` otherwise).
        body["reference"] = cleaned

    if settings.links_et_wait_ms:
        body["waitMs"] = int(settings.links_et_wait_ms)

    expect: dict[str, object] = {}
    if receiver_account.strip():
        expect["receiverAccount"] = receiver_account.strip()
    if receiver_name.strip():
        expect["receiverName"] = receiver_name.strip()
    if expect_amount is not None:
        expect["amount"] = float(expect_amount)
    if expect:
        body["expect"] = expect
    return body


def _error_from_response(response: httpx.Response) -> tuple[str, str]:
    """Read links.et's ``{ok:false,error:{code,message}}`` envelope."""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return (
                str(error.get("code") or "verify_error"),
                str(error.get("message") or "Verification failed."),
            )
        if isinstance(error, str) and error:
            return "verify_error", error
    return "verify_error", f"Verification service returned HTTP {response.status_code}."


# links.et suggests 1.5–3 s between polls; faster buys nothing.
_POLL_INTERVAL_S = 2.0


def _queued_status_url(response: httpx.Response) -> str | None:
    """The polling URL links.et attaches to a ``202`` (``None`` when absent)."""
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    for key in ("statusUrl", "pollUrl", "url"):
        value = payload.get(key)
        if isinstance(value, str) and value.startswith("http"):
            return value
    return None


async def _poll_queued(
    client: httpx.AsyncClient, submitted: httpx.Response, headers: dict[str, str]
) -> httpx.Response:
    """Follow a queued verification until it resolves or the budget runs out.

    Returns the terminal response, or ``submitted`` (still a ``202``) when the
    bank has not answered within ``LINKS_ET_POLL_SECONDS`` or a poll fails.
    """
    status_url = _queued_status_url(submitted)
    if status_url is None:
        return submitted
    deadline = time.monotonic() + max(settings.links_et_poll_seconds, 0.0)
    while time.monotonic() < deadline:
        await asyncio.sleep(min(_POLL_INTERVAL_S, deadline - time.monotonic()))
        try:
            response = await client.get(status_url, headers=headers)
        except httpx.RequestError:
            return submitted
        if response.status_code != 202:
            return response
    return submitted


async def verify_deposit(
    *,
    value: str,
    expect_amount: Decimal | None = None,
    payment_method: str = "TELEBIRR",
    client: httpx.AsyncClient | None = None,
) -> ReceiptVerification:
    """Verify a single deposit receipt via links.et.

    ``value`` is either a bare transaction reference (telebirr) or a full
    receipt URL. ``payment_method`` selects which receiver account the money
    must have reached (Telebirr vs CBE Birr). Raises
    :class:`PaymentVerificationError` when the check cannot be completed;
    returns a :class:`ReceiptVerification` with ``ok=False`` when the bank has
    no matching receipt.
    """
    if not settings.links_et_api_key:
        raise PaymentVerificationError(
            "links.et verification is not configured.", code="not_configured", retryable=False
        )

    receiver_account, receiver_name = settings.receiver_for(payment_method)
    payload = _build_payload(value, expect_amount, receiver_account, receiver_name)
    url = f"{settings.links_et_base_url.rstrip('/')}/api/verify"
    headers = {
        "x-api-key": settings.links_et_api_key,
        "content-type": "application/json",
    }

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=httpx.Timeout(settings.links_et_timeout))
    try:
        try:
            response = await client.post(url, json=payload, headers=headers)
        except httpx.RequestError as exc:
            raise PaymentVerificationError(
                f"Could not reach the verification service ({type(exc).__name__})."
            ) from exc

        if response.status_code == 202:
            # Still queued: links.et keeps working and hands back a URL to poll.
            # Follow it, so a slow bank delays the credit instead of losing it.
            response = await _poll_queued(client, response, headers)
        if response.status_code == 202:
            raise PaymentVerificationError(
                "The bank is taking too long to answer.", code="timeout", retryable=True
            )
        if response.status_code >= 400:
            code, message = _error_from_response(response)
            raise PaymentVerificationError(
                message, code=code, retryable=code in {"rate_limited"}
            )

        data = response.json()
        if not isinstance(data, dict) or not data.get("ok"):
            message = data.get("error") if isinstance(data, dict) else None
            return ReceiptVerification(
                ok=False,
                message=str(message) if isinstance(message, str) and message else "The receipt could not be confirmed.",
            )

        return _parse_receipt(data, expect_amount)
    finally:
        if owns_client:
            await client.aclose()


def _parse_receipt(data: dict, expect_amount: Decimal | None) -> ReceiptVerification:
    """Turn a successful links.et envelope into a :class:`ReceiptVerification`."""
    receipt = data.get("receipt") if isinstance(data.get("receipt"), dict) else {}
    receiver_check = data.get("receiverCheck") if isinstance(data.get("receiverCheck"), dict) else {}
    amount_check = data.get("amountCheck") if isinstance(data.get("amountCheck"), dict) else {}
    history = data.get("history") if isinstance(data.get("history"), dict) else {}
    receiver = receiver_check.get("receiver") if isinstance(receiver_check.get("receiver"), dict) else {}

    amount = _extract_amount(receipt, amount_check)
    amount_match = amount_check.get("match") if "match" in amount_check else None
    if amount_match is None and expect_amount is not None and amount is not None:
        amount_match = amount == expect_amount

    return ReceiptVerification(
        ok=True,
        provider_key=data.get("providerKey"),
        source=receipt.get("source") if isinstance(receipt, dict) else None,
        reference=_extract_reference(receipt),
        amount=amount,
        currency=receipt.get("currency") if isinstance(receipt, dict) else None,
        receiver_name=receiver.get("name"),
        receiver_account=receiver.get("account"),
        receiver_match=receiver_check.get("match") if "match" in receiver_check else None,
        amount_match=amount_match,
        amount_result=amount_check.get("result") if "result" in amount_check else None,
        checked_before=history.get("checkedBefore") if "checkedBefore" in history else None,
        cached=bool(data.get("cached")),
    )


async def health() -> dict[str, object]:
    """Report whether links.et is configured and reachable (for admins)."""
    receivers = {
        method: {
            "account": account,
            "name": name,
            "checked": bool(account.strip() or name.strip()),
        }
        for method in ("TELEBIRR", "CBE_BIRR")
        for account, name in (settings.receiver_for(method),)
    }
    result: dict[str, object] = {
        "configured": is_configured(),
        "base_url": settings.links_et_base_url,
        "reachable": None,
        "receiver_check": any(info["checked"] for info in receivers.values()),
        "receivers": receivers,
        "message": "",
    }
    if not is_configured():
        result["message"] = "LINKS_ET_API_KEY is not set; deposits are not verified."
        return result

    # GET /api/verify is an open liveness probe that answers ``{ "ok": true }``.
    url = f"{settings.links_et_base_url.rstrip('/')}/api/verify"
    timeout = httpx.Timeout(min(settings.links_et_timeout, 10.0))
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(url)
        reachable = response.status_code < 500 and bool(response.json().get("ok", True))
        result["reachable"] = reachable
        result["message"] = (
            "links.et is reachable." if reachable else f"links.et returned HTTP {response.status_code}."
        )
    except (httpx.RequestError, ValueError) as exc:
        result["reachable"] = False
        result["message"] = f"Could not reach links.et ({type(exc).__name__})."
    return result
