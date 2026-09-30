"""Completed-daily #4 contracts; no network access or Telegram sends."""
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.scanner import _select_daily_signal, scan_symbol
from stock_scanner.signals import render_telegram
from stock_scanner.storage import Store
from stock_scanner.strategies.daily_compression import STAGE, evaluate

KST = timezone(timedelta(hours=9))
SYMBOL = Symbol("123456", "TEST", "KOSDAQ")


def example_bars() -> list[Bar]:
    start = datetime(2026, 5, 1, tzinfo=KST)
    rows = []
    for index in range(80):
        close = 100 + index * .02
        rows.append(Bar(SYMBOL.code, "1d", start + timedelta(days=index),
                        close - .4, close + 1, close - 1, close, 10_000))
    for offset, values in enumerate((
        (102, 109, 101, 108, 30_000),
        (108, 109, 102, 107, 9_000),
        (107, 108.5, 104.5, 106, 8_000),
        (106, 108, 104.5, 106.5, 8_000),
        (106.5, 109, 105, 108, 8_000),
        (108, 112, 107, 111, 32_000),
    ), start=80):
        rows.append(Bar(SYMBOL.code, "1d", start + timedelta(days=offset), *values))
    return rows


def settings() -> dict:
    return {"enabled": True}


class DailyCompressionTests(unittest.TestCase):
    def test_one_alert_per_symbol_prefers_stronger_grade(self):
        stamp = datetime(2026, 9, 21, tzinfo=KST)
        pullback = Evaluation(SYMBOL, "#2", "DAILY_WATCH", "A", stamp, 100, 103, 95, 110, 2)
        compression = Evaluation(SYMBOL, "#4", STAGE, "S", stamp, 100, 103, 95, None, None)
        self.assertEqual([compression], _select_daily_signal(pullback, compression))
        compression.grade = "A"
        self.assertEqual([pullback], _select_daily_signal(pullback, compression))

    def test_confirmed_ema50_reset_and_reignition(self):
        rows = example_bars()
        result = evaluate(SYMBOL, rows, settings(), rows[-1].timestamp.date() + timedelta(days=1))
        self.assertIsNotNone(result)
        self.assertEqual(STAGE, result.stage)
        self.assertEqual(rows[-5].timestamp.date().isoformat(), result.evidence["reset_date"])
        self.assertEqual(4, result.evidence["compression_bars"])
        self.assertGreater(result.evidence["signal_value_ratio"], 1.5)
        self.assertLess(result.evidence["contraction_ratio"], .7)
        self.assertGreater(result.chase_limit, result.trigger)
        self.assertLess(result.invalidation, result.trigger)

    def test_current_session_never_becomes_the_signal(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        expected = evaluate(SYMBOL, rows, settings(), session)
        rows.append(replace(rows[-1], timestamp=datetime.combine(session, datetime.min.time(), KST),
                            open=200, high=220, low=50, close=210, volume=1_000_000))
        self.assertEqual(expected.identity(), evaluate(SYMBOL, rows, settings(), session).identity())

    def test_weak_volume_or_failed_breakout_is_rejected(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        self.assertIsNone(evaluate(SYMBOL, rows[:-1] + [replace(rows[-1], volume=1_000)], settings(), session))
        self.assertIsNone(evaluate(SYMBOL, rows[:-1] + [replace(rows[-1], high=109, close=108)], settings(), session))

    def test_breakout_extension_beyond_cap_is_rejected(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        # prior_high is 109. 109 * 1.03 = 112.27. Close 113.0 exceeds 3% cap.
        overextended = rows[:-1] + [replace(rows[-1], high=114, close=113)]
        self.assertIsNone(evaluate(SYMBOL, overextended, settings(), session))

    def test_breakout_within_cap_is_accepted_and_bounds_chase_limit(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        result = evaluate(SYMBOL, rows, settings(), session)
        self.assertIsNotNone(result)
        # prior_high is 109. Max extension price is 109 * 1.03 = 112.27
        self.assertEqual(3.0, result.evidence["maximum_extension_pct"])
        self.assertAlmostEqual(112.27, result.evidence["max_extension_price"], places=2)
        self.assertLessEqual(result.chase_limit, result.evidence["max_extension_price"])

    def test_invalid_extension_configuration_fails_closed(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        for invalid in (-0.01, float("nan"), 0.21):
            with self.subTest(invalid=invalid):
                self.assertIsNone(evaluate(
                    SYMBOL, rows, {"enabled": True, "maximum_extension_pct": invalid},
                    session,
                ))

    def test_no_dry_up_or_broken_support_is_rejected(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        loud = rows[:]
        loud[-5:-1] = [replace(row, volume=35_000) for row in loud[-5:-1]]
        self.assertIsNone(evaluate(SYMBOL, loud, settings(), session))
        broken = rows[:]
        broken[-3] = replace(broken[-3], low=90)
        self.assertIsNone(evaluate(SYMBOL, broken, settings(), session))

    def test_ema50_proximity_without_post_impulse_reset_is_rejected(self):
        rows = example_bars()
        no_reset = rows[:]
        no_reset[-5] = replace(no_reset[-5], low=105)
        session = rows[-1].timestamp.date() + timedelta(days=1)
        self.assertIsNone(evaluate(SYMBOL, no_reset, settings(), session))

    def test_daily_only_pipeline_and_gap_warning(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        current = replace(rows[-1], timestamp=datetime.combine(session, datetime.min.time(), KST),
                          open=120, high=121, low=119, close=120, is_complete=False)

        class Provider:
            def daily_bars(self, symbol, count):
                if count != 160:
                    raise AssertionError("unexpected daily request")
                return rows + [current]

            def intraday_minutes(self, symbol, session_date):
                raise AssertionError("daily-only must not request minute bars")

        config = {"scanner": {"daily_only": True, "minimum_daily_value_krw": 0},
                  "daily_watch": {"enabled": False}, "daily_compression": settings()}
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "scanner.sqlite")
            try:
                results = scan_symbol(SYMBOL, Provider(), store, config, session)
            finally:
                store.close()
        self.assertEqual(1, len(results))
        self.assertEqual(STAGE, results[0].stage)
        self.assertEqual("ABOVE_CHASE_LIMIT", results[0].evidence["opening_gap_status"])
        self.assertIn("추격 금지", render_telegram(results[0]))

    def test_sma20_reset_supported_when_enabled(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        res = evaluate(
            SYMBOL, rows,
            {"enabled": True, "allow_sma20_reset": True, "max_ma_gap_pct": 0.05},
            session,
        )
        self.assertIsNotNone(res)
        self.assertIn("reset_reference_line", res.evidence)
        self.assertIn(res.evidence["reset_reference_line"], render_telegram(res))
        self.assertIsNotNone(res.evidence["reset_reference"])

    def test_candle_sma20_gap_overextended_is_rejected(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        # Gap is ~7.41%. Should fail with tight 5% cap, pass with 8.5% cap
        rejected = evaluate(SYMBOL, rows, {"enabled": True, "max_candle_sma20_gap_pct": 0.05}, session)
        self.assertIsNone(rejected)
        accepted = evaluate(SYMBOL, rows, {"enabled": True, "max_candle_sma20_gap_pct": 0.085}, session)
        self.assertIsNotNone(accepted)
        self.assertIn("candle_sma20_gap_pct", accepted.evidence)

    def test_consecutive_bullish_alignment_filter(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        # 3 bars required passes on healthy trend
        res = evaluate(SYMBOL, rows, {"enabled": True, "min_consec_bull_bars": 3}, session)
        self.assertIsNotNone(res)
        self.assertGreaterEqual(res.evidence["consec_bull_bars"], 3)
        # 100 bars required fails closed
        failed = evaluate(SYMBOL, rows, {"enabled": True, "min_consec_bull_bars": 100}, session)
        self.assertIsNone(failed)

    def test_signal_change_sweet_spot_filter(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        # Signal change is ~2.78% (108 -> 111).
        too_small = evaluate(SYMBOL, rows, {"enabled": True, "min_signal_change_pct": 0.05}, session)
        self.assertIsNone(too_small)
        too_large = evaluate(SYMBOL, rows, {"enabled": True, "max_signal_change_pct": 0.02}, session)
        self.assertIsNone(too_large)
        sweet_spot = evaluate(SYMBOL, rows, {"enabled": True, "min_signal_change_pct": 0.02, "max_signal_change_pct": 0.05}, session)
        self.assertIsNotNone(sweet_spot)
        self.assertAlmostEqual(2.78, sweet_spot.evidence["signal_change_pct"], places=1)

    def test_volume_dry_down_ratio_filter(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        # Peak volume is 30,000, base volume is 8,000 -> ratio is 8,000/30,000 = 0.267
        strict_dry = evaluate(SYMBOL, rows, {"enabled": True, "max_vol_dry_ratio": 0.20}, session)
        self.assertIsNone(strict_dry)
        normal_dry = evaluate(SYMBOL, rows, {"enabled": True, "max_vol_dry_ratio": 0.35}, session)
        self.assertIsNotNone(normal_dry)
        self.assertAlmostEqual(0.267, normal_dry.evidence["vol_dry_ratio"], places=2)

    def test_invalid_new_filter_settings_fail_closed(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)
        invalid_settings = (
            {"max_candle_sma20_gap_pct": float("nan")},
            {"min_signal_change_pct": -0.01},
            {"max_signal_change_pct": float("inf")},
            {"max_vol_dry_ratio": "invalid"},
            {"max_vol_dry_ratio": True},
            {"min_consec_bull_bars": -1},
            {"min_consec_bull_bars": True},
            {"min_consec_bull_bars": 0.5},
            {"min_signal_change_pct": 0.10, "max_signal_change_pct": 0.05},
        )
        for limits in invalid_settings:
            with self.subTest(limits=limits):
                self.assertIsNone(evaluate(SYMBOL, rows, {"enabled": True, **limits}, session))


if __name__ == "__main__":
    unittest.main()

