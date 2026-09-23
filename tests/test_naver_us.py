from __future__ import annotations

import unittest
from datetime import datetime
from unittest.mock import patch

from stock_scanner.data.naver_us import ET_ZONE, NaverUSProvider
from stock_scanner.models import Symbol


class NaverUSTests(unittest.TestCase):
    @patch.object(NaverUSProvider, "_get_json")
    def test_daily_bars_parsing(self, mock_get):
        mock_get.return_value = [
            {
                "localDate": "20260921",
                "openPrice": 100.0,
                "highPrice": 105.0,
                "lowPrice": 99.0,
                "closePrice": 104.0,
                "accumulatedTradingVolume": 1000000,
            },
            {
                "localDate": "20260922",
                "openPrice": 104.5,
                "highPrice": 108.0,
                "lowPrice": 104.0,
                "closePrice": 107.5,
                "accumulatedTradingVolume": 1500000,
            },
        ]
        provider = NaverUSProvider()
        symbol = Symbol("AAPL.O", "Apple Inc.", "NASDAQ", "COMMON")
        bars = provider.daily_bars(symbol, count=10)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0].close, 104.0)
        self.assertEqual(bars[1].close, 107.5)
        self.assertEqual(bars[0].volume, 1000000)
        self.assertEqual(bars[1].traded_value, 107.5 * 1500000)

    @patch.object(NaverUSProvider, "_get_json")
    def test_current_session_is_incomplete_until_after_close_buffer(self, mock_get):
        mock_get.return_value = [{
            "localDate": "20260922", "openPrice": 100.0, "highPrice": 105.0,
            "lowPrice": 99.0, "closePrice": 104.0,
            "accumulatedTradingVolume": 1_000_000,
        }]
        symbol = Symbol("AAPL.O", "Apple Inc.", "NASDAQ", "COMMON")
        before = NaverUSProvider(
            now_fn=lambda: datetime(2026, 9, 22, 15, 59, tzinfo=ET_ZONE)
        ).daily_bars(symbol, 10)
        after = NaverUSProvider(
            now_fn=lambda: datetime(2026, 9, 22, 16, 15, tzinfo=ET_ZONE)
        ).daily_bars(symbol, 10)
        self.assertFalse(before[-1].is_complete)
        self.assertTrue(after[-1].is_complete)


if __name__ == "__main__":
    unittest.main()
