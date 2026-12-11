"""Unit tests for compact callback_data encoding (Telegram's 64-byte limit)."""
from __future__ import annotations

import unittest

from app.bot import callbacks as cb


class CallbackTests(unittest.TestCase):
    def test_roundtrip(self) -> None:
        self.assertEqual(cb.parse(cb.encode(cb.MATCH, 4821)), ("m", ["4821"]))

    def test_confirm_payload_under_64_bytes(self) -> None:
        data = cb.encode(cb.CONFIRM, 999999, "1000000")
        self.assertLessEqual(len(data.encode()), cb.MAX_BYTES)

    def test_prefixes_are_unambiguous(self) -> None:
        # "m:" must not match "mk:" or "mt:" payloads.
        self.assertFalse(cb.encode(cb.MARKET, 1).startswith(cb.MATCH + cb.SEP))
        self.assertFalse(cb.encode(cb.MARKET_TYPE, 1, "OU").startswith(cb.MATCH + cb.SEP))

    def test_too_long_raises(self) -> None:
        with self.assertRaises(ValueError):
            cb.encode("x", "y" * 100)


if __name__ == "__main__":
    unittest.main()
