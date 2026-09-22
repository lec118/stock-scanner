import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from stock_scanner.data.provider import DataUnavailable
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.scanner import scan_symbol
from stock_scanner.storage import Store


KST = timezone(timedelta(hours=9))


class StaleProvider:
    def daily_bars(self, symbol, count=520):
        if count != 160:
            raise AssertionError("scanner should request only the daily history it needs")
        return [
            Bar(
                symbol.code, "1d",
                datetime(2026, 7, 1, tzinfo=KST) + timedelta(days=index),
                100, 101, 99, 100, 1_000_000,
            )
            for index in range(60)
        ]

    def intraday_minutes(self, symbol, session_date):
        return [Bar(
            symbol.code, "1m", datetime(2026, 9, 17, 15, 30, tzinfo=KST),
            100, 101, 99, 100, 100,
        )]


class ScannerTests(unittest.TestCase):
    def test_stale_minutes_cannot_produce_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "test.sqlite")
            try:
                with self.assertRaises(DataUnavailable):
                    scan_symbol(
                        Symbol("123456", "TEST", "KOSDAQ"),
                        StaleProvider(), store,
                        {
                            "scanner": {"minimum_daily_value_krw": 0},
                            "daily_watch": {"enabled": False},
                            "strategy2": {"enabled": True},
                            "strategy3": {"enabled": True},
                        },
                        date(2026, 9, 18),
                    )
            finally:
                store.close()

    def test_daily_only_profile_never_requests_intraday_data(self):
        symbol = Symbol("123456", "TEST", "KOSDAQ")
        friday = datetime(2026, 9, 18, tzinfo=KST)
        session = date(2026, 9, 21)
        daily = [
            Bar(
                symbol.code, "1d", friday - timedelta(days=79-index),
                99.7 + index * .5, 101 + index * .5,
                99 + index * .5, 100 + index * .5, 1_000_000,
            )
            for index in range(80)
        ]
        settings = {
            "scanner": {"minimum_daily_value_krw": 0, "daily_only": True},
            "daily_watch": {"enabled": True},
            # Stale legacy flags cannot override the daily-only profile.
            "strategy2": {"enabled": True},
            "strategy3": {"enabled": True},
        }

        class Provider:
            minute_called = False

            def daily_bars(self, symbol, count):
                return daily

            def intraday_minutes(self, symbol, session_date):
                self.minute_called = True
                raise AssertionError("daily-only scanner must not request minute data")

        expected = Evaluation(
            symbol=symbol, strategy="#2 일봉 주도봉 눌림", stage="DAILY_WATCH",
            grade="S", signal_time=friday, trigger=141, chase_limit=143,
            invalidation=130, nearest_resistance=150, rr=1.8,
            evidence={"daily_basis_date": "2026-09-18"},
        )
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "test.sqlite")
            try:
                provider = Provider()
                with patch(
                    "stock_scanner.scanner.daily_watch.evaluate",
                    return_value=expected,
                ):
                    results = scan_symbol(symbol, provider, store, settings, session)
                self.assertEqual(["DAILY_WATCH"], [row.stage for row in results])
                self.assertFalse(provider.minute_called)
                self.assertEqual(friday, results[0].signal_time)
                count = store.connection.execute(
                    "SELECT COUNT(*) FROM bars WHERE timeframe='1d'"
                ).fetchone()[0]
                self.assertEqual(80, count)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
