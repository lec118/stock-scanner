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
            bars = self._make_bars(50_000.0 + idx * 1000, 54_000.0 + idx * 1000)
            trends = [
                {"bizdate": "20261019", "closePrice": "54,000", "foreignerPureBuyQuant": "+20,000", "organPureBuyQuant": "+30,000", "foreignerHoldRatio": "22.0%"}
                for _ in range(5)
            ]
            m = compute_stock_metrics_from_raw(Symbol(code, name, "KOSPI"), bars, trends, raw_sector=sec)
            assert m is not None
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
        self.assertIn("08:50 주도섹터 모닝브리핑", msg)
        self.assertIn("주도섹터 핵심 추천픽", msg)
        self.assertIn("RS ", msg)
        self.assertIn("분배봉0건", msg)
        self.assertIn("https://m.stock.naver.com/domestic/stock/", msg)
        for line in msg.splitlines():
            plain = re.sub(r"<[^>]+>", "", line).replace("&amp;", "&").replace("&gt;", ">").replace("&lt;", "<")
            display_width = sum(2 if ord(ch) > 127 else 1 for ch in plain)
            self.assertLessEqual(display_width, 40, f"Line too wide for iPhone 16 Pro ({display_width}): {plain}")


if __name__ == "__main__":
    unittest.main()
