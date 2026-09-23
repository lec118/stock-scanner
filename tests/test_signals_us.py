from __future__ import annotations

import unittest
from datetime import datetime

from stock_scanner.data.naver_us import ET_ZONE
from stock_scanner.models import Evaluation, Symbol
from stock_scanner.signals import render_telegram, stock_url


class USSignalRenderingTests(unittest.TestCase):
    def test_reuters_suffix_is_removed_without_breaking_class_share_ticker(self):
        self.assertEqual(
            "https://finance.yahoo.com/quote/AAPL",
            stock_url(Symbol("AAPL.O", "Apple", "NASDAQ")),
        )
        self.assertEqual(
            "https://finance.yahoo.com/quote/BRK-B",
            stock_url(Symbol("BRK.B.N", "Berkshire", "NYSE")),
        )

    def test_daily_us_alert_labels_local_trading_date_not_false_kst_time(self):
        result = Evaluation(
            Symbol("AAPL.O", "Apple", "NASDAQ"), "#2 daily", "DAILY_WATCH", "A",
            datetime(2026, 9, 22, tzinfo=ET_ZONE), 100, 103, 95, 110, 2,
            evidence={"daily_basis_date": "2026-09-22"},
        )
        message = render_telegram(result)
        self.assertIn("2026-09-22 (현지 거래일)", message)
        self.assertNotIn("00:00 (KST)", message)


if __name__ == "__main__":
    unittest.main()
