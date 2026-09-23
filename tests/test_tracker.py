"""Unit tests for PerformanceTracker with 120m shooting star & daily EMA9 exit rules."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.tracker import PerformanceTracker, calculate_ema, is_shooting_star

KST = timezone(timedelta(hours=9))
SYMBOL = Symbol("123456", "테스트종목", "KOSDAQ")


class PerformanceTrackerTests(unittest.TestCase):
    def test_seed_justem_trade_exists_and_remains_open(self):
        """저스템 (417840): EMA9 지지 & 피뢰침 미발생으로 OPEN (홀딩 중) 상태 유지 검증."""
        with tempfile.TemporaryDirectory() as folder:
            tracker = PerformanceTracker(Path(folder) / "scanner.sqlite")
            try:
                positions = tracker.get_all_positions()
                self.assertEqual(1, len(positions))
                justem = positions[0]
                self.assertEqual("417840", justem.symbol)
                self.assertEqual("저스템", justem.name)
                self.assertEqual("OPEN", justem.status)
                self.assertIsNone(justem.exit_price)
                self.assertIsNone(justem.exit_date)
                self.assertAlmostEqual(15.77, justem.pnl_pct, places=2)
                self.assertAlmostEqual(17.20, justem.max_pnl_pct, places=2)
                report = tracker.render_telegram_report()
                self.assertIn("저스템", report)
                self.assertIn("+15.77%", report)
                self.assertIn("추세 홀딩", report)
            finally:
                tracker.close()

    def test_trend_holding_beyond_target_when_no_exit_trigger(self):
        """목표가를 넘어가더라도 피뢰침이나 EMA9 이탈이 없으면 OPEN으로 계속 홀딩하며 최고 수익률 추적."""
        with tempfile.TemporaryDirectory() as folder:
            tracker = PerformanceTracker(Path(folder) / "scanner.sqlite")
            try:
                eval_obj = Evaluation(
                    symbol=SYMBOL, strategy="#2 일봉 주도봉 눌림목", stage="DAILY_WATCH",
                    grade="S", signal_time=datetime(2026, 9, 21, tzinfo=KST),
                    trigger=10000.0, chase_limit=10300.0, invalidation=9500.0,
                    nearest_resistance=11000.0, rr=2.0,
                )
                registered = tracker.record_recommendation(eval_obj, entry_price=10000.0, entry_date=date(2026, 9, 22))
                self.assertTrue(registered)

                # Day 1: 10000 -> 10500 (EMA9 support)
                bar1 = Bar(SYMBOL.code, "1d", datetime(2026, 9, 22, tzinfo=KST), 10000, 10800, 9800, 10500, 10000)
                # Day 2: 10500 -> 11800 (Breaks target 11000, but candle is solid bull bar without needle, above EMA9)
                bar2 = Bar(SYMBOL.code, "1d", datetime(2026, 9, 23, tzinfo=KST), 10500, 12000, 10400, 11800, 15000)
                tracker.update_with_bars(SYMBOL.code, [bar1, bar2])

                positions = tracker.get_all_positions()
                pos = next(p for p in positions if p.symbol == SYMBOL.code)
                self.assertEqual("OPEN", pos.status)
                self.assertAlmostEqual(18.0, pos.pnl_pct, places=1)
                self.assertAlmostEqual(20.0, pos.max_pnl_pct, places=1)
            finally:
                tracker.close()

    def test_shooting_star_exit(self):
        """120분봉에서 윗꼬리 50% 이상 피뢰침 출현 시 SHOOTING_STAR_EXIT 청산."""
        with tempfile.TemporaryDirectory() as folder:
            tracker = PerformanceTracker(Path(folder) / "scanner.sqlite")
            try:
                eval_obj = Evaluation(
                    symbol=SYMBOL, strategy="#2 일봉 주도봉 눌림목", stage="DAILY_WATCH",
                    grade="S", signal_time=datetime(2026, 9, 21, tzinfo=KST),
                    trigger=10000.0, chase_limit=10300.0, invalidation=9500.0,
                    nearest_resistance=12000.0, rr=2.0,
                )
                tracker.record_recommendation(eval_obj, entry_price=10000.0, entry_date=date(2026, 9, 22))

                # Day 1 Daily Bar
                bar1 = Bar(SYMBOL.code, "1d", datetime(2026, 9, 22, tzinfo=KST), 10000, 11500, 9900, 10200, 10000)
                # Day 1 120m Bar with huge upper wick needle:
                # Open 10000, High 11500, Low 9900, Close 10200
                # total range = 1600, upper wick = 11500 - 10200 = 1300 (81.25% upper wick!)
                bar_120m = Bar(SYMBOL.code, "120m", datetime(2026, 9, 22, 11, 0, tzinfo=KST), 10000, 11500, 9900, 10200, 5000)
                self.assertTrue(is_shooting_star(bar_120m))

                tracker.update_with_bars(SYMBOL.code, [bar1], [bar_120m])
                positions = tracker.get_all_positions()
                pos = next(p for p in positions if p.symbol == SYMBOL.code)
                self.assertEqual("SHOOTING_STAR_EXIT", pos.status)
                self.assertEqual(10200.0, pos.exit_price)
                self.assertAlmostEqual(2.0, pos.pnl_pct, places=1)
                self.assertAlmostEqual(15.0, pos.max_pnl_pct, places=1)
            finally:
                tracker.close()

    def test_daily_ema9_breakdown_exit(self):
        """일봉 종가가 EMA9 밑으로 마감하면 EMA9_EXIT 청산."""
        with tempfile.TemporaryDirectory() as folder:
            tracker = PerformanceTracker(Path(folder) / "scanner.sqlite")
            try:
                eval_obj = Evaluation(
                    symbol=SYMBOL, strategy="#2 일봉 주도봉 눌림목", stage="DAILY_WATCH",
                    grade="S", signal_time=datetime(2026, 9, 20, tzinfo=KST),
                    trigger=10000.0, chase_limit=10300.0, invalidation=9000.0,
                    nearest_resistance=15000.0, rr=2.0,
                )
                tracker.record_recommendation(eval_obj, entry_price=10000.0, entry_date=date(2026, 9, 21))

                # Build 10 historical daily bars to form EMA9
                # 9/11 ~ 9/20: around 10000
                history = [
                    Bar(SYMBOL.code, "1d", datetime(2026, 9, 10 + i, tzinfo=KST), 10000, 10200, 9800, 10000, 1000)
                    for i in range(10)
                ]
                # Entry day 9/21: close 10200
                entry_bar = Bar(SYMBOL.code, "1d", datetime(2026, 9, 21, tzinfo=KST), 10000, 10300, 9900, 10200, 1000)
                # Next day 9/22: breakdown close 9400 (well below EMA9 ~10000)
                breakdown_bar = Bar(SYMBOL.code, "1d", datetime(2026, 9, 22, tzinfo=KST), 10100, 10100, 9300, 9400, 1000)

                all_bars = history + [entry_bar, breakdown_bar]
                tracker.update_with_bars(SYMBOL.code, all_bars)

                positions = tracker.get_all_positions()
                pos = next(p for p in positions if p.symbol == SYMBOL.code)
                self.assertEqual("EMA9_EXIT", pos.status)
                self.assertEqual(9400.0, pos.exit_price)
                self.assertAlmostEqual(-6.0, pos.pnl_pct, places=1)
            finally:
                tracker.close()

    def test_stop_loss_hit(self):
        """손절가(invalidation) 하향 터치 시 SL_HIT 손절 청산."""
        with tempfile.TemporaryDirectory() as folder:
            tracker = PerformanceTracker(Path(folder) / "scanner.sqlite")
            try:
                eval_obj = Evaluation(
                    symbol=SYMBOL, strategy="#2 일봉 주도봉 눌림목", stage="DAILY_WATCH",
                    grade="S", signal_time=datetime(2026, 9, 21, tzinfo=KST),
                    trigger=10000.0, chase_limit=10300.0, invalidation=9500.0,
                    nearest_resistance=12000.0, rr=2.0,
                )
                tracker.record_recommendation(eval_obj, entry_price=10000.0, entry_date=date(2026, 9, 22))

                # Low drops to 9400 (breaking 9500 stop loss)
                bar = Bar(SYMBOL.code, "1d", datetime(2026, 9, 22, tzinfo=KST), 10000, 10100, 9400, 9600, 1000)
                tracker.update_with_bars(SYMBOL.code, [bar])

                positions = tracker.get_all_positions()
                pos = next(p for p in positions if p.symbol == SYMBOL.code)
                self.assertEqual("SL_HIT", pos.status)
                self.assertEqual(9500.0, pos.exit_price)
                self.assertAlmostEqual(-5.0, pos.pnl_pct, places=1)
            finally:
                tracker.close()


if __name__ == "__main__":
    unittest.main()
