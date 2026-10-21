from __future__ import annotations

import re
import unittest

from stock_scanner.models import Symbol
from stock_scanner.morning_briefing import (
    build_morning_briefing_from_metrics,
    compute_stock_metrics_from_raw,
    enrich_and_score_stock,
    normalize_sector,
    parse_integration_payload,
    render_morning_briefing,
)


class MorningBriefingTests(unittest.TestCase):
    def _make_bars(self, start_price: float, end_price: float, days: int = 210) -> list[tuple[str, float, float, float, float, float]]:
        bars: list[tuple[str, float, float, float, float, float]] = []
        for i in range(days):
            # Mild base for first 195 days, then turn-up in last 15 days
            if i < days - 15:
                p = start_price
            else:
                progress = (i - (days - 15)) / 14.0
                p = start_price + (end_price - start_price) * progress
            date_str = f"202601{(i % 28) + 1:02d}"
            bars.append((date_str, p * 0.99, p * 1.01, p * 0.98, p, 100_000.0))
        bars[-1] = ("20261019", end_price * 0.99, end_price * 1.01, end_price * 0.98, end_price, 150_000.0)
        return bars

    def test_normalize_sector_maps_bio_and_consumer_bellwethers(self):
        self.assertEqual("제약/바이오/헬스케어", normalize_sector("생물공학", "씨젠"))
        self.assertEqual("화장품/음식료/소비재", normalize_sector("식품", "오리온"))
        self.assertEqual("2차전지/전고체", normalize_sector("전자장비와기기", "롯데에너지머티리얼즈"))

    def test_institutional_unilateral_accumulation_with_low_per_scores_high_without_foreign_buying(self):
        """Orion (271560) case: Foreigners net sell, but Institutions accumulate 5 days in a row + PER 9.6x."""
        sym = Symbol("271560", "오리온", "KOSPI")
        bars = self._make_bars(104_000.0, 113_400.0)
        trends = [
            {"bizdate": f"2026101{9 - i}", "closePrice": "110,000", "foreignerPureBuyQuant": "-18,000", "organPureBuyQuant": "+35,000", "foreignerHoldRatio": "38.85%"}
            for i in range(6)
        ]
        m = compute_stock_metrics_from_raw(sym, bars, trends, raw_sector="식품")
        self.assertIsNotNone(m)
        assert m is not None
        self.assertTrue(m.is_turnup)
        self.assertLess(m.for_5d_krw, 0)
        self.assertGreater(m.inst_5d_krw, 0)
        self.assertEqual("기관 집중매집", m.flow_badge)

        fin = parse_integration_payload({
            "totalInfos": [
                {"code": "per", "value": "10.70배"},
                {"code": "cnsPer", "value": "9.61배"},
                {"code": "pbr", "value": "1.10배"},
                {"code": "eps", "value": "10,602원"},
                {"code": "cnsEps", "value": "11,806원"},
                {"code": "dividendYieldRatio", "value": "3.09%"},
            ],
            "consensusInfo": {"priceTargetMean": "177,667"},
        })
        enriched = enrich_and_score_stock(m, fin)
        self.assertTrue(enriched.is_undervalued)
        self.assertIsNotNone(enriched.eps_growth_pct)
        self.assertGreater(enriched.eps_growth_pct or 0.0, 10.0)
        self.assertEqual("💰 저평가·기관매집", enriched.pick_tag)
        self.assertGreater(enriched.flow_score, 25.0)
        self.assertGreater(enriched.value_score, 40.0)

    def test_high_per_stock_is_not_falsely_labeled_undervalued(self):
        sym = Symbol("000100", "유한양행", "KOSPI")
        bars = self._make_bars(82_000.0, 87_000.0)
        trends = [
            {"bizdate": f"2026101{9 - i}", "closePrice": "86,000", "foreignerPureBuyQuant": "+50,000", "organPureBuyQuant": "+60,000", "foreignerHoldRatio": "18.5%"}
            for i in range(6)
        ]
        m = compute_stock_metrics_from_raw(sym, bars, trends, raw_sector="제약")
        assert m is not None
        enriched = enrich_and_score_stock(m, {
            "per": 45.0,
            "cns_per": 41.2,
            "pbr": 2.72,
            "div_yield_pct": 0.5,
            "target_price": 120_882.0,
        })
        self.assertFalse(enriched.is_undervalued)
        self.assertEqual("🔥 외인·기관 양매수", enriched.pick_tag)

    def test_render_morning_briefing_fits_iphone_16_pro_line_width(self):
        stocks = []
        for idx, (code, name, sec) in enumerate([
            ("068270", "셀트리온", "제약"),
            ("000100", "유한양행", "제약"),
            ("086450", "동국제약", "제약"),
            ("096530", "씨젠", "제약"),
            ("271560", "오리온", "식품"),
            ("097950", "CJ제일제당", "식품"),
            ("383220", "F&F", "섬유,의류"),
            ("003230", "삼양식품", "식품"),
        ]):
            base_p = 50_000.0 + idx * 1000
            bars = self._make_bars(base_p, base_p * 1.02)
            # Inject a pre-accumulation test spike (+12% high, 3.5x vol) at D-12 and tight VDU base at 20MA
            sp_p = bars[-12][4]
            bars[-12] = ("20261007", sp_p, sp_p * 1.12, sp_p * 0.99, sp_p * 1.04, 350_000.0)
            for k in range(-11, 0):
                bp = base_p * 1.015
                vol = 52_000.0 if k >= -2 else 85_000.0
                bars[k] = (bars[k][0], bp * 0.995, bp * 1.002, bp * 0.990, bp, vol)
            bars[-1] = ("20261019", base_p * 1.012, base_p * 1.020, base_p * 1.008, base_p * 1.018, 50_000.0)
            trends = [
                {"bizdate": f"202610{19 - d:02d}", "closePrice": "51,000", "foreignerPureBuyQuant": "+20,000", "organPureBuyQuant": "+30,000", "foreignerHoldRatio": "22.0%"}
                for d in range(10)
            ]
            m = compute_stock_metrics_from_raw(Symbol(code, name, "KOSPI"), bars, trends, raw_sector=sec)
            assert m is not None
            self.assertTrue(m.is_vdu_setup)
            self.assertGreaterEqual(m.vdu_rr_ratio, 1.8)
            self.assertGreaterEqual(m.vdu_upside_pct, 6.5)
            stocks.append(m)

        report = build_morning_briefing_from_metrics(
            stocks,
            integration_fetcher=lambda _c: {
                "per": 10.5,
                "cns_per": 9.2,
                "pbr": 0.85,
                "eps": 5000.0,
                "cns_eps": 5800.0,
                "div_yield_pct": 2.8,
                "target_price": 75_000.0,
            },
            top_sectors_count=2,
            picks_per_sector=2,
            as_of_date="2026-10-20",
        )
        msg = render_morning_briefing(report)
        self.assertIn("08:50 폭풍전야(VDU) 포착", msg)
        self.assertIn("매집봉", msg)
        self.assertIn("거래량", msg)
        self.assertIn("RS ", msg)
        self.assertIn("분배봉0건", msg)
        self.assertIn("손익비", msg)
        self.assertIn("https://m.stock.naver.com/domestic/stock/", msg)
        for line in msg.splitlines():
            plain = re.sub(r"<[^>]+>", "", line).replace("&amp;", "&").replace("&gt;", ">").replace("&lt;", "<")
            display_width = sum(2 if ord(ch) > 127 else 1 for ch in plain)
            self.assertLessEqual(display_width, 40, f"Line too wide for iPhone 16 Pro ({display_width}): {plain}")

    def test_vdu_and_breakout_metrics_and_iphone_width(self):
        # Build a 215-day series with a pre-accumulation spike, VDU contraction, and breakout
        bars: list[tuple[str, float, float, float, float, float]] = []
        for i in range(206):
            p = 40_000.0 + i * 50.0
            bars.append((f"202601{(i % 28) + 1:02d}", p - 50, p + 100, p - 100, p, 100_000.0))
        # Pre-accumulation test spike at 20261007 (3.4x volume, +10.9% high to 55,500)
        bars[-5] = ("20261007", 50_000.0, 55_500.0, 49_900.0, 51_200.0, 340_000.0)
        # 8-day VCP/VDU base around 50,300 with volume dry-up to 52,000 (15% of spike) and tight upper-half closes
        vcp_days = [
            ("20261008", 50_100.0, 50_300.0, 49_500.0, 50_200.0, 110_000.0),
            ("20261009", 50_200.0, 50_300.0, 49_600.0, 50_150.0, 105_000.0),
            ("20261012", 50_150.0, 50_350.0, 49_700.0, 50_250.0, 100_000.0),
            ("20261013", 50_250.0, 50_380.0, 49_800.0, 50_300.0, 95_000.0),
            ("20261014", 50_200.0, 50_360.0, 50_000.0, 50_320.0, 72_000.0),
            ("20261015", 50_250.0, 50_390.0, 50_080.0, 50_350.0, 68_000.0),
            ("20261016", 50_280.0, 50_420.0, 50_150.0, 50_380.0, 55_000.0),
            ("20261019", 50_300.0, 50_440.0, 50_200.0, 50_400.0, 52_000.0),
            ("20261020", 50_350.0, 50_600.0, 50_280.0, 50_550.0, 62_000.0),
            # Append a 08:50 pre-open zero-volume placeholder bar to ensure it is safely stripped
            ("20261021", 0.0, 0.0, 0.0, 50_550.0, 0.0),
        ]
        bars.extend(vcp_days)
        trends = [
            {"bizdate": f"202610{20 - d:02d}", "closePrice": "50,550", "foreignerPureBuyQuant": "+25,000", "organPureBuyQuant": "+35,000", "foreignerHoldRatio": "25.0%"}
            for d in range(10)
        ]
        m = compute_stock_metrics_from_raw(Symbol("096530", "씨젠", "KOSDAQ"), bars, trends, raw_sector="제약")
        self.assertIsNotNone(m)
        assert m is not None
        self.assertEqual("20261020", m.basis_date)
        self.assertTrue(m.is_vdu_setup)
        self.assertEqual("20261007", m.vdu_spike_date)
        self.assertLessEqual(m.vdu_vs_spike_pct, 20.0)
        self.assertGreaterEqual(m.vdu_rr_ratio, 1.8)
        self.assertEqual(0.0, m.vdu_trigger_pivot % 100.0)
        self.assertEqual(0.0, m.vdu_stop_price % 50.0)

        peer_bars = self._make_bars(50_000.0, 50_500.0)
        peers = [
            compute_stock_metrics_from_raw(Symbol(f"0000{i}0", f"비교종목{i}", "KOSPI"), peer_bars, trends, raw_sector="제약")
            for i in range(1, 5)
        ]
        all_stocks = [m] + [p for p in peers if p is not None]
        from stock_scanner.strategies.common import evaluate_intraday_30m_60m_vdu
        fake_30m = [(f"20261020{9 + (i // 2):02d}{(i % 2) * 30:02d}00", 50_000.0 + i * 20, 50_100.0 + i * 20, 49_980.0 + i * 20, 50_080.0 + i * 20, 4_000.0) for i in range(24)]
        fake_60m = [(f"20261020{9 + (i % 7):02d}0000", 50_000.0 + i * 20, 50_120.0 + i * 20, 49_980.0 + i * 20, 50_090.0 + i * 20, 8_000.0) for i in range(24)]
        intra_eval = evaluate_intraday_30m_60m_vdu(fake_30m, fake_60m)
        self.assertTrue(intra_eval["is_30m_aligned"])
        self.assertTrue(intra_eval["is_60m_aligned"])

        report = build_morning_briefing_from_metrics(
            all_stocks,
            as_of_date="2026-10-20",
            intraday_fetcher=lambda _code, _dt: intra_eval,
        )
        self.assertEqual(1, len(report.vdu_picks))
        self.assertEqual("096530", report.vdu_picks[0].symbol.code)
        msg = render_morning_briefing(report)
        self.assertIn("[08:50 폭풍전야(VDU) 포착]", msg)
        self.assertIn("10/07 매집봉", msg)
        self.assertIn("• 분봉", msg)
        self.assertIn("30m·1h 정배열", msg)
        self.assertIn("• 타점", msg)
        self.assertIn("손익비", msg)
        for line in msg.splitlines():
            plain = re.sub(r"<[^>]+>", "", line).replace("&amp;", "&").replace("&gt;", ">").replace("&lt;", "<")
            display_width = sum(2 if ord(ch) > 127 else 1 for ch in plain)
            self.assertLessEqual(display_width, 40, f"Line too wide for iPhone 16 Pro ({display_width}): {plain}")

    def test_overextended_or_poor_rr_setup_is_rejected_and_krx_ticks_rounded(self):
        """Regression test: setups right below spike high (poor R/R like HMM 10/21) or extended >20MA+4.5% must be rejected."""
        from stock_scanner.strategies.common import round_krx_tick
        self.assertEqual(22_150.0, round_krx_tick(22_135.0, "nearest"))
        self.assertEqual(35_100.0, round_krx_tick(35_148.0, "down"))
        self.assertEqual(15_710.0, round_krx_tick(15_704.0, "up"))

        bars = self._make_bars(20_000.0, 23_300.0)
        # Spike high at 24,250, current close already extended at 23,300 (+2% below ceiling, poor R/R < 1.0R)
        bars[-6] = ("20261014", 22_000.0, 24_250.0, 21_900.0, 23_500.0, 670_000.0)
        bars[-1] = ("20261020", 23_100.0, 23_600.0, 23_000.0, 23_300.0, 147_000.0)
        trends = [
            {"bizdate": f"202610{20 - d:02d}", "closePrice": "23,300", "foreignerPureBuyQuant": "+50,000", "organPureBuyQuant": "+50,000", "foreignerHoldRatio": "15.0%"}
            for d in range(10)
        ]
        m = compute_stock_metrics_from_raw(Symbol("011200", "HMM", "KOSPI"), bars, trends, raw_sector="해운")
        assert m is not None
        self.assertFalse(m.is_vdu_setup)

    def test_krx_tick_rounding_never_crosses_input_and_reprice_caps_trigger(self):
        from stock_scanner.strategies.common import VDU_SPIKE_LOOKBACK_DAYS, reprice_vdu_trigger, round_krx_tick
        # 'up' must never land below the input, 'down' never above (old int-round-first bug)
        self.assertEqual(15_710.0, round_krx_tick(15_700.4, "up"))
        self.assertEqual(35_100.0, round_krx_tick(35_149.6, "down"))
        self.assertEqual(15_700.0, round_krx_tick(15_700.0, "up"))
        # Micro-pivot far above close is capped at close +2.0% (tick-rounded up)
        trigger, risk, upside, rr = reprice_vdu_trigger(36_100.0, 36_850.0, 35_150.0, 40_450.0, 39_000.0)
        self.assertEqual(36_850.0, trigger)
        self.assertAlmostEqual((36_850.0 - 35_150.0) / 36_850.0 * 100.0, risk)
        self.assertAlmostEqual(upside / risk, rr)
        # Validated study window
        self.assertEqual(35, VDU_SPIKE_LOOKBACK_DAYS)

    def test_render_never_falls_back_to_ungated_sector_picks(self):
        from stock_scanner.morning_briefing import MorningBriefingReport
        bars = self._make_bars(50_000.0, 51_000.0)
        m = compute_stock_metrics_from_raw(Symbol("096530", "씨젠", "KOSDAQ"), bars, [], raw_sector="제약")
        assert m is not None
        from dataclasses import replace as dc_replace
        ungated = dc_replace(m, is_vdu_setup=True)
        report = MorningBriefingReport(
            as_of_date="2026-10-21", market_regime="", regime_desc="", total_scanned=1,
            universe_sma20_breadth_pct=0.0, universe_ema45_breadth_pct=0.0,
            universe_avg_sma20_slope_pct=0.0, universe_avg_ema45_slope_pct=0.0,
            leading_sectors=[], lagging_sectors=[], selected_picks=[ungated], vdu_picks=[],
        )
        msg = render_morning_briefing(report)
        self.assertIn("조건 부합 종목 없음", msg)
        self.assertNotIn("씨젠", msg)

    def test_bearish_plunge_candle_is_never_marked_turnup_or_zero_distribution(self):
        """Regression test: -4%~-6% red candle after a 1-day volume spike must be flagged as distribution and not turn-up."""
        bars = self._make_bars(400_000.0, 440_000.0)
        # Day -2: huge 2.6x spike (to test that vs_peak_ratio < 0.70 does not bypass distribution check)
        bars[-2] = ("20261019", 415_000.0, 455_000.0, 412_000.0, 450_000.0, 260_000.0)
        # Day -1: -6.0% bearish red candle on 1.8x median volume
        bars[-1] = ("20261020", 448_000.0, 449_000.0, 420_000.0, 423_000.0, 180_000.0)
        trends = [
            {"bizdate": "20261020", "closePrice": "423,000", "foreignerPureBuyQuant": "-50,000", "organPureBuyQuant": "+60,000", "foreignerHoldRatio": "20.0%"}
            for _ in range(5)
        ]
        m = compute_stock_metrics_from_raw(Symbol("006400", "삼성SDI", "KOSPI"), bars, trends, raw_sector="2차전지")
        self.assertIsNotNone(m)
        assert m is not None
        self.assertTrue(m.has_distribution_day)
        self.assertFalse(m.is_turnup)
        self.assertFalse(m.vol_dry_turnup)


if __name__ == "__main__":
    unittest.main()


