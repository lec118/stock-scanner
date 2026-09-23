"""Unit tests for AI Market Regime Governor.

Verifies deterministic fallback evaluation, state validation and expiration,
and risk gate integration in the scanner without making any live network calls.
"""
from __future__ import annotations

import tempfile
import time
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.ai_governor import (
    MAX_STATE_AGE_MS,
    collect_macro_metrics,
    evaluate_with_openai,
    fallback_rule_evaluation,
    validate_regime_state,
)
from stock_scanner.models import Symbol
from stock_scanner.scanner import scan_symbol
from stock_scanner.storage import Store
from test_daily_compression import example_bars

KST = timezone(timedelta(hours=9), name="KST")
SYMBOL = Symbol("123456", "TEST", "KOSPI")
VALID_PARAMS = {
    "allow_new_entries": True,
    "only_s_grade_in_chop": False,
    "min_vol_ratio": 1.8,
    "max_comp_atr": 3.5,
    "trend_min_rr": 1.5,
}


class AIGovernorTests(unittest.TestCase):
    def test_fallback_rule_evaluation_bull(self):
        metrics = {
            "timestamp": "2026-09-23 09:00:00 KST",
            "kospi": {"price": 7000.0, "sma20": 6800.0, "sma60": 6500.0, "above_sma20": True, "above_sma60": True},
            "kosdaq": {"price": 850.0, "sma20": 820.0, "above_sma20": True},
            "usdkrw": {"rate": 1350.0, "change_ratio": -0.2},
            "nasdaq": {"price": 27000.0, "change_ratio": 0.5},
            "leading_sectors": [{"sector": "반도체", "change_ratio": 3.2}],
        }
        res = fallback_rule_evaluation(metrics)
        self.assertEqual("BULL", res["regime"])
        self.assertTrue(res["dynamic_params"]["allow_new_entries"])
        self.assertFalse(res["dynamic_params"]["only_s_grade_in_chop"])
        self.assertIn("BULL", res["telegram_briefing"])
        self.assertIn("반도체", res["telegram_briefing"])

    def test_fallback_rule_evaluation_bear(self):
        metrics = {
            "timestamp": "2026-09-23 09:00:00 KST",
            "kospi": {"price": 6200.0, "sma20": 6500.0, "sma60": 6700.0, "above_sma20": False, "above_sma60": False, "change_pct": -2.1},
            "kosdaq": {"price": 750.0, "sma20": 800.0, "above_sma20": False},
            "usdkrw": {"rate": 1420.0, "change_ratio": 1.5},
            "nasdaq": {"price": 25000.0, "change_ratio": -2.0},
            "leading_sectors": [],
        }
        res = fallback_rule_evaluation(metrics)
        self.assertEqual("BEAR", res["regime"])
        self.assertFalse(res["dynamic_params"]["allow_new_entries"])
        self.assertTrue(res["dynamic_params"]["only_s_grade_in_chop"])
        self.assertIn("BEAR", res["telegram_briefing"])
        self.assertIn("전면 차단", res["telegram_briefing"])

    def test_fallback_rule_evaluation_chop(self):
        metrics = {
            "timestamp": "2026-09-23 09:00:00 KST",
            "kospi": {"price": 6600.0, "sma20": 6700.0, "sma60": 6500.0, "above_sma20": False, "above_sma60": True, "change_pct": -0.3},
            "kosdaq": {"price": 810.0, "sma20": 820.0, "above_sma20": False},
            "usdkrw": {"rate": 1360.0, "change_ratio": 0.1},
            "nasdaq": {"price": 26800.0, "change_ratio": -0.2},
            "leading_sectors": [{"sector": "조선", "change_ratio": 1.5}],
        }
        res = fallback_rule_evaluation(metrics)
        self.assertEqual("CHOP", res["regime"])
        self.assertTrue(res["dynamic_params"]["allow_new_entries"])
        self.assertTrue(res["dynamic_params"]["only_s_grade_in_chop"])
        self.assertIn("CHOP", res["telegram_briefing"])

    def test_missing_nasdaq_quote_does_not_imply_stable_us_market(self):
        metrics = {
            "timestamp": "2026-09-23 09:00:00 KST",
            "kospi": {"price": 7000.0, "sma20": 6800.0, "sma60": 6500.0,
                      "above_sma20": True, "above_sma60": True},
            "kosdaq": {"price": 810.0, "change_pct": -0.2, "sma20": 820.0,
                       "above_sma20": False},
            "usdkrw": {"rate": 0.0, "change_ratio": 0.0},
            "nasdaq": {"price": 0.0, "change_ratio": 0.0},
        }
        self.assertEqual("CHOP", fallback_rule_evaluation(metrics)["regime"])

    def test_validate_regime_state_and_expiration(self):
        now_ms = int(time.time() * 1000)
        valid_payload = {
            "regime": "BULL",
            "generated_at_ms": now_ms - 1000,
            "dynamic_params": VALID_PARAMS,
        }
        validated = validate_regime_state(valid_payload, now_ms)
        self.assertTrue(validated["control_enabled"])
        self.assertTrue(validate_regime_state({
            **valid_payload, "generated_at_ms": now_ms - 22 * 60 * 60 * 1000,
        }, now_ms)["control_enabled"])

        # Stale state (> 24h)
        stale_payload = {
            "regime": "BULL",
            "generated_at_ms": now_ms - (MAX_STATE_AGE_MS + 1000),
            "dynamic_params": VALID_PARAMS,
        }
        with self.assertRaises(ValueError):
            validate_regime_state(stale_payload, now_ms)
        for invalid in (
            {**VALID_PARAMS, "min_vol_ratio": float("nan")},
            {**VALID_PARAMS, "only_s_grade_in_chop": "false"},
        ):
            with self.assertRaises(ValueError):
                validate_regime_state({**valid_payload, "dynamic_params": invalid}, now_ms)
        with self.assertRaises(ValueError):
            validate_regime_state({**valid_payload, "control_enabled": False}, now_ms)

    def test_missing_index_data_cannot_produce_bull_control(self):
        with patch("stock_scanner.ai_governor.fetch_krx_index_daily", return_value=[]), \
             patch("stock_scanner.ai_governor.fetch_usdkrw_exchange", return_value=None), \
             patch("stock_scanner.ai_governor.fetch_us_index_basic", return_value=None), \
             patch("stock_scanner.ai_governor.fetch_top_sectors", return_value=[]):
            metrics = collect_macro_metrics()
        self.assertFalse(metrics["index_data_valid"])
        decision = fallback_rule_evaluation(metrics)
        self.assertEqual("UNKNOWN", decision["regime"])
        self.assertFalse(decision["control_enabled"])

    def test_current_krx_session_is_excluded_from_morning_regime(self):
        morning = datetime(2026, 9, 23, 8, 50, tzinfo=KST)
        today = morning.date()
        rows = [(today - timedelta(days=60 - i), 100.0) for i in range(60)]
        rows.append((today, 1000.0))
        with patch("stock_scanner.ai_governor.fetch_krx_index_daily", return_value=rows), \
             patch("stock_scanner.ai_governor.fetch_usdkrw_exchange", return_value=None), \
             patch("stock_scanner.ai_governor.fetch_us_index_basic", return_value=None), \
             patch("stock_scanner.ai_governor.fetch_top_sectors", return_value=[]):
            metrics = collect_macro_metrics(morning)
        self.assertTrue(metrics["index_data_valid"])
        self.assertEqual(100.0, metrics["kospi"]["price"])

    def test_api_key_alone_never_starts_paid_request(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test-key",
                                    "STOCK_SCANNER_PAID_API": "0"}), \
             patch("stock_scanner.ai_governor.urllib.request.urlopen") as request:
            self.assertIsNone(evaluate_with_openai({}))
            request.assert_not_called()

    def test_scanner_regime_filtering_bear_blocks_entries(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)

        class MockProvider:
            def daily_bars(self, symbol, count):
                return rows

            def intraday_minutes(self, symbol, session_date):
                return []

        config = {
            "scanner": {"daily_only": True, "minimum_daily_value_krw": 0},
            "daily_watch": {"enabled": False},
            "daily_compression": {"enabled": True},
            "ai_governor": {"enabled": True, "bear_market_action": "block"},
            "_regime_state": {"regime": "BEAR", "control_enabled": True,
                              "dynamic_params": {**VALID_PARAMS, "allow_new_entries": False}},
        }

        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "scanner.sqlite")
            try:
                results = scan_symbol(SYMBOL, MockProvider(), store, config, session)
            finally:
                store.close()

        # In BEAR, scan_symbol must block alerts
        self.assertEqual([], results)

    def test_scanner_regime_filtering_bull_allows_and_tags_regime(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)

        class MockProvider:
            def daily_bars(self, symbol, count):
                return rows

            def intraday_minutes(self, symbol, session_date):
                return []

        config = {
            "scanner": {"daily_only": True, "minimum_daily_value_krw": 0},
            "daily_watch": {"enabled": False},
            "daily_compression": {"enabled": True},
            "ai_governor": {"enabled": True, "bear_market_action": "block"},
            "_regime_state": {"regime": "BULL", "control_enabled": True,
                              "dynamic_params": VALID_PARAMS},
        }

        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "scanner.sqlite")
            try:
                results = scan_symbol(SYMBOL, MockProvider(), store, config, session)
            finally:
                store.close()

        # In BULL, alert is allowed and tagged
        self.assertEqual(1, len(results))
        self.assertEqual("BULL", results[0].evidence["market_regime"])

    def test_only_valid_regime_controls_reach_strategy_evaluators(self):
        rows = example_bars()
        session = rows[-1].timestamp.date() + timedelta(days=1)

        class MockProvider:
            def daily_bars(self, symbol, count):
                return rows

        settings = {
            "scanner": {"daily_only": True, "minimum_daily_value_krw": 0},
            "daily_watch": {"minimum_rr": 1.5},
            "daily_compression": {"minimum_signal_value_ratio": 1.8},
            "ai_governor": {"enabled": True},
            "_regime_state": {"regime": "CHOP", "control_enabled": True,
                              "dynamic_params": {**VALID_PARAMS, "only_s_grade_in_chop": True,
                                                 "min_vol_ratio": 2.0, "max_comp_atr": 2.8,
                                                 "trend_min_rr": 1.8}},
        }
        with tempfile.TemporaryDirectory() as folder, \
             patch("stock_scanner.scanner.daily_watch.evaluate", return_value=None) as watch, \
             patch("stock_scanner.scanner.daily_compression.evaluate", return_value=None) as compression:
            store = Store(Path(folder) / "scanner.sqlite")
            try:
                scan_symbol(SYMBOL, MockProvider(), store, settings, session)
                self.assertEqual(1.8, watch.call_args.args[2]["minimum_rr"])
                self.assertEqual(2.0, compression.call_args.args[2]["minimum_signal_value_ratio"])
                self.assertEqual(2.8, compression.call_args.args[2]["maximum_compression_range_atr"])
                settings["daily_compression"] = {
                    "minimum_signal_value_ratio": 2.3,
                    "maximum_compression_range_atr": 2.5,
                }
                scan_symbol(SYMBOL, MockProvider(), store, settings, session)
                self.assertEqual(2.3, compression.call_args.args[2]["minimum_signal_value_ratio"])
                self.assertEqual(2.5, compression.call_args.args[2]["maximum_compression_range_atr"])
                settings["_regime_state"]["control_enabled"] = False
                scan_symbol(SYMBOL, MockProvider(), store, settings, session)
                self.assertEqual(1.5, watch.call_args.args[2]["minimum_rr"])
                self.assertEqual(2.3, compression.call_args.args[2]["minimum_signal_value_ratio"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
