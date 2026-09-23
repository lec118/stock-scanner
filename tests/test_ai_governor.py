"""Unit tests for AI Market Regime Governor.

Verifies deterministic fallback evaluation, state validation and expiration,
and risk gate integration in the scanner without making any live network calls.
"""
from __future__ import annotations

import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.ai_governor import (
    MAX_STATE_AGE_MS,
    fallback_rule_evaluation,
    load_current_regime_state,
    validate_regime_state,
)
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.scanner import scan_symbol
from stock_scanner.storage import Store
from tests.test_daily_compression import example_bars

KST = timezone(timedelta(hours=9), name="KST")
SYMBOL = Symbol("123456", "TEST", "KOSPI")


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

    def test_validate_regime_state_and_expiration(self):
        now_ms = int(time.time() * 1000)
        valid_payload = {
            "regime": "BULL",
            "generated_at_ms": now_ms - 1000,
            "dynamic_params": {"allow_new_entries": True},
        }
        validated = validate_regime_state(valid_payload, now_ms)
        self.assertTrue(validated["control_enabled"])

        # Stale state (> 18h)
        stale_payload = {
            "regime": "BULL",
            "generated_at_ms": now_ms - (MAX_STATE_AGE_MS + 1000),
            "dynamic_params": {"allow_new_entries": True},
        }
        with self.assertRaises(ValueError):
            validate_regime_state(stale_payload, now_ms)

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
            "_regime_state": {"regime": "BEAR", "dynamic_params": {"allow_new_entries": False}},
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
            "_regime_state": {"regime": "BULL", "dynamic_params": {"allow_new_entries": True}},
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


if __name__ == "__main__":
    unittest.main()
