"""Unit tests for AI Market Regime Governor.

Verifies deterministic fallback evaluation, state validation and expiration,
and risk gate integration in the scanner without making any live network calls.
"""
from __future__ import annotations

import tempfile
import time
import unittest
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.ai_governor import (
    MAX_STATE_AGE_MS,
    _claim_daily_briefing,
    _previous_briefing_today,
    collect_macro_metrics,
    evaluate_with_openai,
    fallback_rule_evaluation,
    run_governor_cycle,
    validate_regime_state,
)
from stock_scanner.telegram import Delivery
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
    def test_morning_briefing_claim_is_atomic_across_workers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            today = date(2026, 10, 2)
            with ThreadPoolExecutor(max_workers=8) as pool:
                claims = list(pool.map(lambda _: _claim_daily_briefing(root, today), range(8)))
            self.assertEqual(claims.count(True), 1)
            self.assertFalse(_claim_daily_briefing(root, today))
            self.assertTrue(_claim_daily_briefing(root, date(2026, 10, 3)))

    def test_upgrade_respects_briefing_already_generated_by_old_release(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            state_path = Path(temp_dir) / 'regime_state.json'
            local = datetime.now(KST).replace(hour=8, minute=50, second=0, microsecond=0)
            legacy = dict(generated_at_ms=int(local.timestamp() * 1000),
                          telegram_briefing='<b>BULL</b>')
            state_path.write_text(json.dumps(legacy), encoding='utf-8')
            self.assertTrue(_previous_briefing_today(state_path, local.date()))
            state_path.write_text(json.dumps(dict(legacy, briefing_claim_version=1)), encoding='utf-8')
            self.assertFalse(_previous_briefing_today(state_path, local.date()))

    def test_upgrade_suppression_survives_another_restart(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            local = datetime.now(KST).replace(hour=8, minute=50, second=0, microsecond=0)
            state_path = root / 'state' / 'regime_state.json'
            state_path.parent.mkdir()
            state_path.write_text(json.dumps(dict(
                generated_at_ms=int(local.timestamp() * 1000),
                telegram_briefing='<b>BULL</b>')), encoding='utf-8')
            fallback = dict(regime='BULL', dynamic_params=dict(VALID_PARAMS),
                            telegram_briefing='<b>BULL</b>')
            with (patch('stock_scanner.ai_governor.load_env_file'),
                  patch('stock_scanner.ai_governor.collect_macro_metrics', return_value={}),
                  patch('stock_scanner.ai_governor.fallback_rule_evaluation',
                        side_effect=lambda _: dict(fallback)),
                  patch('stock_scanner.ai_governor.evaluate_with_openai', return_value=None),
                  patch('stock_scanner.ai_governor.env', return_value='configured'),
                  patch('stock_scanner.ai_governor.TelegramSender') as sender):
                run_governor_cycle(root)
                run_governor_cycle(root)
                sender.return_value.send.assert_not_called()

    def test_morning_briefing_is_not_resent_after_restart_or_uncertain_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            fallback = dict(regime='BULL', dynamic_params=dict(VALID_PARAMS),
                            telegram_briefing='<b>BULL</b>')
            with (patch('stock_scanner.ai_governor.load_env_file'),
                  patch('stock_scanner.ai_governor.collect_macro_metrics', return_value={}),
                  patch('stock_scanner.ai_governor.fallback_rule_evaluation',
                        side_effect=lambda _: dict(fallback)),
                  patch('stock_scanner.ai_governor.evaluate_with_openai', return_value=None),
                  patch('stock_scanner.ai_governor.env', return_value='configured'),
                  patch('stock_scanner.ai_governor.TelegramSender') as sender):
                sender.return_value.send.return_value = Delivery(False, 'timeout')
                run_governor_cycle(root)
                run_governor_cycle(root)
                self.assertEqual(sender.return_value.send.call_count, 1)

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

    def test_secular_macro_regime_classification(self):
        # 1. Secular Bull: KOSPI > 200MA, S&P 500 > 200MA, USD/KRW stable
        metrics_bull = {
            "timestamp": "2026-10-08 08:50:00 KST",
            "kospi": {"price": 6800.0, "sma20": 6700.0, "sma60": 6500.0, "sma200": 6300.0, "above_sma20": True, "above_sma60": True, "above_sma200": True},
            "kosdaq": {"price": 850.0, "sma20": 820.0, "above_sma20": True},
            "sp500": {"price": 7800.0, "sma200": 7200.0, "above_sma200": True},
            "usdkrw": {"rate": 1340.0, "change_ratio": -0.1},
            "nasdaq": {"price": 27000.0, "change_ratio": 0.5},
            "leading_sectors": [{"sector": "반도체와반도체장비", "change_ratio": 2.5}],
        }
        res_bull = fallback_rule_evaluation(metrics_bull)
        self.assertEqual("SECULAR_BULL", res_bull["secular_macro"]["trend"])
        self.assertIn("매크로 거시 대세: 대세 상승", res_bull["telegram_briefing"])
        self.assertIn("반도체와반도체장비", res_bull["telegram_briefing"])

        # 2. Secular Bear: KOSPI < 200MA, High FX rate
        metrics_bear = {
            "timestamp": "2026-10-08 08:50:00 KST",
            "kospi": {"price": 5900.0, "sma20": 6100.0, "sma60": 6300.0, "sma200": 6400.0, "above_sma20": False, "above_sma60": False, "above_sma200": False, "change_pct": -2.0},
            "kosdaq": {"price": 750.0, "sma20": 800.0, "above_sma20": False},
            "sp500": {"price": 6800.0, "sma200": 7200.0, "above_sma200": False},
            "usdkrw": {"rate": 1430.0, "change_ratio": 1.2},
            "nasdaq": {"price": 24000.0, "change_ratio": -2.5},
            "leading_sectors": [],
        }
        res_bear = fallback_rule_evaluation(metrics_bear)
        self.assertEqual("SECULAR_BEAR", res_bear["secular_macro"]["trend"])
        self.assertIn("매크로 거시 대세: 대세 하락", res_bear["telegram_briefing"])

    def test_stock_sector_lookup_and_leading_badge_rendering(self):
        from stock_scanner.universe import get_stock_sector, load_stock_sectors
        from stock_scanner.signals import render_telegram
        from stock_scanner.models import Evaluation, Symbol

        # Check universe stock sectors mapping
        sectors = load_stock_sectors()
        self.assertGreater(len(sectors), 200)
        self.assertEqual("반도체와반도체장비", get_stock_sector("000660"))

        # Render evaluation with leading sector
        sym = Symbol("000660", "SK하이닉스", "KOSPI")
        now_dt = datetime(2026, 10, 8, 9, 30, tzinfo=KST)
        ev_leading = Evaluation(
            symbol=sym, strategy="#2", stage="DAILY_WATCH", signal_time=now_dt,
            trigger=180000.0, chase_limit=185000.0, invalidation=175000.0,
            nearest_resistance=195000.0, rr=3.0, grade="S",
            evidence={
                "daily_basis_date": "2026-10-07",
                "daily_close": 180000.0,
                "sector": "반도체와반도체장비",
                "is_leading_sector": True,
                "market_regime": "BULL",
            }
        )
        msg_leading = render_telegram(ev_leading)
        self.assertIn("주도 섹터 프리미엄: 반도체와반도체장비", msg_leading)
        self.assertIn("업종: <code>반도체와반도체장비</code> 🔥", msg_leading)
        self.assertIn("장세: <code>BULL 🟢</code>", msg_leading)

        # Render non-leading sector
        ev_normal = Evaluation(
            symbol=sym, strategy="#2", stage="DAILY_WATCH", signal_time=now_dt,
            trigger=180000.0, chase_limit=185000.0, invalidation=175000.0,
            nearest_resistance=195000.0, rr=2.0, grade="A",
            evidence={
                "daily_basis_date": "2026-10-07",
                "daily_close": 180000.0,
                "sector": "반도체와반도체장비",
                "is_leading_sector": False,
                "market_regime": "CHOP",
            }
        )
        msg_normal = render_telegram(ev_normal)
        self.assertNotIn("주도 섹터 프리미엄", msg_normal)
        self.assertIn("업종: <code>반도체와반도체장비</code>", msg_normal)
        self.assertNotIn("업종: <code>반도체와반도체장비</code> 🔥", msg_normal)


class MacroReviewRegressionTests(unittest.TestCase):
    def test_secular_trend_missing_data_never_confirms_bull_or_bear(self):
        from stock_scanner.ai_governor import classify_secular_trend as classify
        self.assertEqual("SECULAR_BULL", classify(True, True, 1340.0))
        self.assertEqual("SECULAR_BULL", classify(True, True, 0.0))  # FX unknown is not stress
        self.assertEqual("RANGE_BOUND", classify(True, True, 1400.0))
        self.assertEqual("SECULAR_BEAR", classify(False, False, 1340.0))
        self.assertEqual("SECULAR_BEAR", classify(False, True, 1400.0))
        self.assertEqual("RANGE_BOUND", classify(False, True, 1340.0))
        self.assertEqual("RANGE_BOUND", classify(None, True, 1340.0))
        self.assertEqual("RANGE_BOUND", classify(True, None, 1340.0))
        self.assertEqual("RANGE_BOUND", classify(False, None, 1340.0))

    def test_short_history_yields_unknown_200ma_not_bullish(self):
        from stock_scanner.ai_governor import _index_snapshot
        rows = [(date(2026, 1, 1) + timedelta(days=i), 100.0 + i) for i in range(70)]
        snap = _index_snapshot(rows)
        self.assertIsNone(snap["sma200"])
        self.assertIsNone(snap["above_sma200"])
        self.assertTrue(_index_snapshot(rows * 3)["sma200"])

    def test_history_failure_keeps_us_quote(self):
        quote = {"name": "S&P 500", "price": 7800.0, "change_ratio": -0.2}
        rows = [(date(2026, 9, 1) + timedelta(days=i), 100.0) for i in range(70)]
        with patch("stock_scanner.ai_governor.fetch_krx_index_daily", return_value=rows), \
             patch("stock_scanner.ai_governor.fetch_usdkrw_exchange", return_value=None), \
             patch("stock_scanner.ai_governor.fetch_us_index_basic", return_value=dict(quote)), \
             patch("stock_scanner.ai_governor.fetch_us_index_sma200", return_value=None), \
             patch("stock_scanner.ai_governor.fetch_top_sectors", return_value=[]):
            metrics = collect_macro_metrics(datetime(2026, 11, 20, 8, 50, tzinfo=KST))
        self.assertEqual(7800.0, metrics["sp500"]["price"])
        self.assertIsNone(metrics["sp500"]["above_sma200"])

    def test_us_sma200_needs_full_window_and_uses_newest_closes(self):
        from stock_scanner.ai_governor import fetch_us_index_sma200
        page = [{"closePrice": "1,000.00"}] * 60
        with patch("stock_scanner.ai_governor._get_json", return_value=page):
            self.assertEqual(1000.0, fetch_us_index_sma200(".INX"))
        with patch("stock_scanner.ai_governor._get_json", side_effect=[page, []]):
            self.assertIsNone(fetch_us_index_sma200(".INX"))  # only 60 closes
        with patch("stock_scanner.ai_governor._get_json", side_effect=OSError("down")):
            self.assertIsNone(fetch_us_index_sma200(".INX"))

    def test_top_sectors_ranks_only_universe_industries_with_real_membership(self):
        from stock_scanner.ai_governor import fetch_top_sectors
        groups = {"groups": [
            {"name": "도로와철도운송", "totalCount": 8, "changeRate": "2.9"},
            {"name": "전기제품", "totalCount": 68, "changeRate": "3.3"},
            {"name": "화학", "totalCount": 122, "changeRate": "1.1"},
            {"name": "문구류", "totalCount": 1, "changeRate": "11.4"},
            {"name": "깨진행", "totalCount": "x", "changeRate": "1"},
        ]}
        with patch("stock_scanner.ai_governor._get_json", return_value=groups):
            ranked = fetch_top_sectors({"전기제품", "화학", "문구류"})
            everything = fetch_top_sectors()
        self.assertEqual(["전기제품", "화학"], [s["sector"] for s in ranked])
        self.assertEqual(["전기제품", "도로와철도운송", "화학"], [s["sector"] for s in everything])

    def test_sector_map_is_read_once(self):
        from stock_scanner import universe
        universe._read_sector_map.cache_clear()
        for _ in range(50):
            universe.get_stock_sector("000660")
        info = universe._read_sector_map.cache_info()
        self.assertEqual(1, info.misses)
        self.assertEqual(49, info.hits)

    def test_leading_flag_is_soft_and_applies_to_all_timeframes(self):
        from stock_scanner.scanner import _annotate_sector, _leading_sector_names
        state = {"_regime_state": {"leading_sector_names": ["반도체와반도체장비", 7, None]}}
        leading = _leading_sector_names(state)
        self.assertEqual({"반도체와반도체장비"}, leading)
        self.assertEqual(set(), _leading_sector_names({}))
        self.assertEqual(set(), _leading_sector_names({"_regime_state": {"leading_sector_names": "x"}}))

        class Result:
            def __init__(self):
                self.evidence = {}
        hit, miss, unknown = Result(), Result(), Result()
        _annotate_sector([hit], Symbol("000660", "SK하이닉스", "KOSPI"), leading)
        _annotate_sector([miss], Symbol("005380", "현대차", "KOSPI"), leading)
        _annotate_sector([unknown], Symbol("AAPL.O", "Apple", "NASDAQ"), leading)
        self.assertTrue(hit.evidence["is_leading_sector"])
        self.assertEqual("자동차", miss.evidence["sector"])
        self.assertNotIn("is_leading_sector", miss.evidence)
        self.assertEqual({}, unknown.evidence)


if __name__ == "__main__":
    unittest.main()

