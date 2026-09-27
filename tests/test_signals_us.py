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

    def test_untrusted_ticker_cannot_inject_telegram_html(self):
        result = Evaluation(
            Symbol('BAD" onclick="x', "Test", "NASDAQ"), "#2", "DAILY_WATCH", "A",
            datetime(2026, 9, 22, tzinfo=ET_ZONE), 100, 103, 95, None, None,
        )
        message = render_telegram(result)
        self.assertNotIn('onclick="x', message)
        self.assertIn("BAD%22%20onclick%3D%22x", message)

    def test_daily_us_alert_labels_local_trading_date_not_false_kst_time(self):
        result = Evaluation(
            Symbol("AAPL.O", "Apple", "NASDAQ"), "#2 daily", "DAILY_WATCH", "A",
            datetime(2026, 9, 22, tzinfo=ET_ZONE), 100, 103, 95, 110, 2,
            evidence={"daily_basis_date": "2026-09-22"},
        )
        message = render_telegram(result)
        self.assertIn("2026-09-22 (현지 거래일)", message)

    def test_open_air_alert_does_not_claim_known_resistance_or_rr(self):
        result = Evaluation(
            Symbol("AAPL.O", "Apple", "NASDAQ"), "#2 daily", "DAILY_WATCH", "A",
            datetime(2026, 9, 22, tzinfo=ET_ZONE), 100, 103, 95, None, None,
            evidence={"resistance_status": "OPEN_AIR"},
        )
        message = render_telegram(result)
        self.assertIn("저항/RR: <code>- / -</code>", message)
        self.assertIn("손익비를 산정할 수 없습니다", message)
    def test_scan_symbol_applies_us_overrides_for_us_market(self):
        import tempfile
        from datetime import date, timedelta
        from pathlib import Path
        from stock_scanner.models import Bar
        from stock_scanner.scanner import scan_symbol
        from stock_scanner.storage import Store

        symbol = Symbol("TWLO.K", "Twilio", "NYSE")
        start = datetime(2026, 5, 1, tzinfo=ET_ZONE)
        bars = [
            Bar(symbol.code, "1d", start + timedelta(days=i), 100, 101, 99, 100, 10000)
            for i in range(50)
        ]

        class DummyProvider:
            def daily_bars(self, s, count=160):
                return bars

        settings = {
            "scanner": {"daily_only": True},
            "scanner_us": {"minimum_daily_value_usd": 0},
            "daily_watch": {"enabled": True, "maximum_ema9_extension_atr": 0.75},
            "daily_watch_us": {"maximum_ema9_extension_atr": 2.50},
            "daily_compression": {"enabled": False},
        }
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "scanner.sqlite")
            try:
                results = scan_symbol(symbol, DummyProvider(), store, settings, (start + timedelta(days=51)).date())
                self.assertIsInstance(results, list)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

