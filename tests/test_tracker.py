"""Unit tests for PerformanceTracker."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.tracker import PerformanceTracker

KST = timezone(timedelta(hours=9))
SYMBOL = Symbol("123456", "테스트종목", "KOSDAQ")


class PerformanceTrackerTests(unittest.TestCase):
    def test_seed_justem_trade_exists(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = PerformanceTracker(Path(folder) / "scanner.sqlite")
            try:
                positions = tracker.get_all_positions()
                self.assertEqual(1, len(positions))
                justem = positions[0]
                self.assertEqual("417840", justem.symbol)
                self.assertEqual("저스템", justem.name)
                self.assertEqual("TP_HIT", justem.status)
                self.assertAlmostEqual(15.77, justem.pnl_pct, places=2)
                self.assertAlmostEqual(17.20, justem.max_pnl_pct, places=2)
                report = tracker.render_telegram_report()
                self.assertIn("저스템", report)
                self.assertIn("15.77%", report)
            finally:
                tracker.close()

    def test_record_new_recommendation_and_tp_hit(self):
        with tempfile.TemporaryDirectory() as folder:
            tracker = PerformanceTracker(Path(folder) / "scanner.sqlite")
            try:
                eval_obj = Evaluation(
                    symbol=SYMBOL, strategy="#2 일봉 주도봉 눌림목", stage="DAILY_WATCH",
                    grade="S", signal_time=datetime(2026, 9, 21, tzinfo=KST),
                    trigger=10000.0, chase_limit=10300.0, invalidation=9500.0,
                    nearest_resistance=11500.0, rr=2.0,
                )
                registered = tracker.record_recommendation(eval_obj, entry_price=10000.0, entry_date=date(2026, 9, 22))
                self.assertTrue(registered)

                # Day 1: normal bar (holds support)
                bar1 = Bar(SYMBOL.code, "1d", datetime(2026, 9, 22, tzinfo=KST), 10000, 10800, 9800, 10500, 10000)
                tracker.update_with_bars(SYMBOL.code, [bar1])
                positions = tracker.get_all_positions()
                open_pos = next(p for p in positions if p.symbol == SYMBOL.code)
                self.assertEqual("OPEN", open_pos.status)
                self.assertEqual(5.0, open_pos.pnl_pct)
                self.assertEqual(8.0, open_pos.max_pnl_pct)

                # Day 2: hits target price 11500 -> TP_HIT
                bar2 = Bar(SYMBOL.code, "1d", datetime(2026, 9, 23, tzinfo=KST), 10600, 11600, 10400, 11500, 15000)
                tracker.update_with_bars(SYMBOL.code, [bar1, bar2])
                positions = tracker.get_all_positions()
                closed_pos = next(p for p in positions if p.symbol == SYMBOL.code)
                self.assertEqual("TP_HIT", closed_pos.status)
                self.assertEqual(11500.0, closed_pos.exit_price)
                self.assertEqual(15.0, closed_pos.pnl_pct)
                self.assertEqual(16.0, closed_pos.max_pnl_pct)
            finally:
                tracker.close()


if __name__ == "__main__":
    unittest.main()
