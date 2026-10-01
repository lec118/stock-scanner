from __future__ import annotations

import unittest
import json
from datetime import date, datetime, timezone
from unittest.mock import Mock

from stock_scanner.data.naver_us import ET_ZONE
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.us import USDailyProvider
from stock_scanner.data.yahoo import YahooProvider, is_us_weekly_bar_complete, us_week_start_date
from stock_scanner.models import Bar, Symbol


class USDailyProviderTests(unittest.TestCase):
    def test_utc_monday_weekly_label_is_not_a_completed_sunday_bar(self):
        previous = int(datetime(2026, 9, 14, tzinfo=timezone.utc).timestamp())
        current = int(datetime(2026, 9, 21, tzinfo=timezone.utc).timestamp())
        self.assertEqual(us_week_start_date(current), date(2026, 9, 21))
        payload = {"chart": {"result": [{
            "timestamp": [previous, current],
            "indicators": {"quote": [{
                "open": [100, 101], "high": [105, 106], "low": [99, 100],
                "close": [104, 105], "volume": [1000, 1100],
            }]},
        }]}}
        yahoo = YahooProvider(now_fn=lambda: datetime(2026, 9, 21, 10, tzinfo=ET_ZONE))
        yahoo._get = Mock(return_value=json.dumps(payload).encode("utf-8"))
        bars = yahoo.weekly_bars(Symbol("AAPL.O", "Apple", "NASDAQ"))
        self.assertEqual([date(2026, 9, 14), date(2026, 9, 21)],
                         [bar.timestamp.date() for bar in bars])
        self.assertEqual([True, False], [bar.is_complete for bar in bars])
        self.assertFalse(is_us_weekly_bar_complete(
            date(2026, 9, 21), datetime(2026, 9, 25, 16, 14, tzinfo=ET_ZONE)))
        self.assertTrue(is_us_weekly_bar_complete(
            date(2026, 9, 21), datetime(2026, 9, 25, 16, 15, tzinfo=ET_ZONE)))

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
