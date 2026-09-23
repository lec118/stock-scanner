from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import Mock

from stock_scanner.data.naver_us import ET_ZONE
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.us import USDailyProvider
from stock_scanner.models import Bar, Symbol


class USDailyProviderTests(unittest.TestCase):
    def test_yahoo_fallback_is_used_only_when_naver_is_unavailable(self):
        symbol = Symbol("AAPL.O", "Apple", "NASDAQ")
        expected = [Bar(
            symbol.code, "1d", datetime(2026, 9, 21, tzinfo=ET_ZONE),
            100, 105, 99, 104, 1_000_000,
        )]
        primary = Mock()
        primary.daily_bars.side_effect = DataUnavailable("temporary")
        fallback = Mock()
        fallback.daily_bars.return_value = expected
        provider = USDailyProvider(primary, fallback)

        self.assertEqual(expected, provider.daily_bars(symbol, 160))
        fallback.daily_bars.assert_called_once_with(symbol, 160)


if __name__ == "__main__":
    unittest.main()
