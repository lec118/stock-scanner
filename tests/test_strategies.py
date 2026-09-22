import unittest
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from stock_scanner.models import Bar, Symbol
from stock_scanner.signals import render_telegram
from stock_scanner.strategies import trend_pullback, w_reversal

KST = timezone(timedelta(hours=9), name="KST")


def bar(stamp, opened, high, low, close, value=1_000_000):
    return Bar("000001", "60m", stamp, opened, high, low, close, 1000,
               estimated_traded_value=value, value_quality="estimated", is_complete=True)


class StrategyTests(unittest.TestCase):
    def trend_fixture(self):
        start = datetime(2026, 9, 1, 9, 0, tzinfo=KST)
        hourly = [bar(start + timedelta(hours=i), 98+i*.1, 98.4+i*.1,
                      97.8+i*.1, 98.2+i*.1, 1_000_000) for i in range(59)]
        for i, close in enumerate((104,105,106,107,108,109), start=59):
            hourly.append(bar(start+timedelta(hours=i),close-.5,close+.3,close-.7,
                              close,1_400_000))
        hourly.append(bar(start+timedelta(hours=65),109,110,108.8,109.5,2_000_000))
        hourly.extend([
            bar(start+timedelta(hours=66),109,109.8,108.0,108.2,700_000),
            bar(start+timedelta(hours=67),108.2,108.4,107.2,107.5,600_000),
            bar(start+timedelta(hours=68),107.5,108.0,107.3,107.8,500_000),
            bar(start+timedelta(hours=69),107.8,108.6,107.7,108.4,550_000),
        ])
        quarter_start = hourly[67].timestamp - timedelta(hours=5)
        fifteen = [
            Bar("000001","15m",quarter_start+timedelta(minutes=15*i),
                107.45,107.65,107.25,107.5,100,
                estimated_traded_value=1_000_000,value_quality="estimated")
            for i in range(27)
        ]
        fifteen[20] = replace(fifteen[20],open=107.6,high=107.7,low=107.2,close=107.3,
                              estimated_traded_value=700_000)
        fifteen[21] = replace(fifteen[21],open=107.3,high=107.55,low=107.1,close=107.4,
                              estimated_traded_value=650_000)
        for i in range(22,26):
            fifteen[i]=replace(fifteen[i],open=107.4,high=107.8,low=107.3,
                                close=107.6,estimated_traded_value=800_000)
        fifteen[-1]=replace(fifteen[-1],open=107.7,high=108.3,low=107.7,close=108.25,
                            estimated_traded_value=2_000_000)
        config = {"minimum_rr": 1.0,"contraction_max_ratio":.9,
                  "bounce_min_value_ratio":1.3,"max_recovery_fraction":.8,
                  "trend_slope_bars":3,"stop_atr_buffer":.1,
                  "maximum_ema9_extension_atr":1.5}
        return hourly,fifteen,config

    def test_trend_pullback_does_not_require_sma20_touch(self):
        hourly,fifteen,config=self.trend_fixture()
        result = trend_pullback.evaluate(Symbol("000001", "TEST", "KOSPI"), hourly, fifteen, config)
        self.assertIsNotNone(result)
        self.assertEqual("ENTRY_CONFIRMED", result.stage)
        self.assertIn(result.evidence["nearest_ma"], {"EMA9","SMA20","EMA50"})
        self.assertGreater(
            abs(result.evidence["pullback_low"]-result.evidence["sma20"])
            / result.evidence["sma20"], .005,
        )
        self.assertGreater(result.evidence["bounce_value_ratio"],1.3)
        self.assertGreater(result.evidence["pullback_low"],result.evidence["impulse_low"])
        self.assertLess(result.invalidation,result.evidence["pullback_low"])
        json.dumps(result.as_dict(),ensure_ascii=False)
        message=render_telegram(result)
        self.assertIn("구조",message)
        self.assertIn("최근접 이평선",message)

    def test_rebound_below_hourly_ema9_remains_candidate(self):
        hourly,fifteen,config=self.trend_fixture()
        fifteen[-1]=replace(fifteen[-1],open=107.2,high=107.6,low=107.15,close=107.5)
        result=trend_pullback.evaluate(Symbol("000001","TEST","KOSPI"),hourly,fifteen,config)
        self.assertIsNotNone(result)
        self.assertEqual("CANDIDATE",result.stage)

    def test_strong_resistance_attack_has_narrow_rr_exception(self):
        hourly,fifteen,config=self.trend_fixture()
        config.update(minimum_rr=2.0,strong_attack_minimum_rr=1.0,
                      strong_attack_min_value_ratio=1.8,
                      strong_attack_min_body_share=.85)
        result=trend_pullback.evaluate(Symbol("000001","TEST","KOSPI"),hourly,fifteen,config)
        self.assertIsNotNone(result)
        self.assertTrue(result.evidence["strong_resistance_attack"])
        self.assertEqual(1.0,result.evidence["required_rr"])
        config["strong_attack_min_value_ratio"]=2.1
        self.assertIsNone(
            trend_pullback.evaluate(Symbol("000001","TEST","KOSPI"),hourly,fifteen,config)
        )

    def test_prior_confirmed_rebound_cannot_be_reused(self):
        hourly,fifteen,config=self.trend_fixture()
        fifteen[-2]=replace(fifteen[-2],open=107.5,high=108.15,low=107.45,
                            close=108.1,estimated_traded_value=2_000_000)
        self.assertIsNone(
            trend_pullback.evaluate(Symbol("000001","TEST","KOSPI"),hourly,fifteen,config)
        )

    def test_missing_turnover_never_reaches_alert_rendering(self):
        hourly,fifteen,config=self.trend_fixture()
        fifteen[-1]=replace(fifteen[-1],estimated_traded_value=None)
        self.assertIsNone(
            trend_pullback.evaluate(Symbol("000001","TEST","KOSPI"),hourly,fifteen,config)
        )

    def test_closing_auction_cannot_be_entry_confirmation(self):
        hourly,fifteen,config=self.trend_fixture()
        fifteen[-1]=replace(fifteen[-1],contains_closing_auction=True)
        result=trend_pullback.evaluate(Symbol("000001","TEST","KOSPI"),hourly,fifteen,config)
        self.assertTrue(result is None or result.stage != "ENTRY_CONFIRMED")

    def test_w_sweep_reclaim_gets_s_grade(self):
        start = datetime(2026, 8, 1, 9, 0, tzinfo=KST)
        hourly = []
        for i in range(90):
            price = 130 - min(i, 74) * .45
            hourly.append(bar(start + timedelta(hours=i), price + .2, price + .8, price - .6, price, 1_000_000))
        hourly[74] = bar(hourly[74].timestamp, 97, 98, 94, 95, 1_500_000)
        hourly[75] = bar(hourly[75].timestamp, 95, 95.5, 90, 91, 1_500_000)
        for i, close in enumerate([92, 93, 94, 95, 96, 95, 94, 93, 92, 91], start=76):
            hourly[i] = bar(hourly[i].timestamp, close - .2, close + .5, close - .5, close, 1_000_000)
        hourly[86] = bar(hourly[86].timestamp, 91.0, 91.3, 89.8, 90.1, 700_000)
        hourly[87] = bar(hourly[87].timestamp, 90.0, 92.0, 89.9, 91.5, 2_000_000)
        hourly[88] = bar(hourly[88].timestamp, 91.5, 92.4, 91.3, 92.2, 1_200_000)
        hourly[89] = bar(hourly[89].timestamp, 92.2, 92.7, 92.0, 92.5, 1_100_000)
        fifteen = [Bar("000001", "15m", start + timedelta(days=4, minutes=15 * i),
                       91.8 + i * .08, 92.0 + i * .08, 91.7 + i * .08, 91.9 + i * .08, 100,
                       estimated_traded_value=1_000_000, value_quality="estimated") for i in range(8)]
        config = {"minimum_l1_l2_bars": 6, "maximum_l1_l2_bars": 36,
                  "prior_decline_min_bars": 72, "prior_decline_max_bars": 168,
                  "minimum_neckline_atr": .5, "maximum_l2_distance_atr": 1.25,
                  "minimum_rr": 0, "stop_atr_buffer": .1, "s_volume_ratio": 1.2,
                  "a_volume_ratio": 1.0, "maximum_chase_pct": .01}
        result = w_reversal.evaluate(Symbol("000001", "TEST", "KOSPI"), hourly, fifteen, config)
        self.assertIsNotNone(result)
        self.assertEqual("S", result.grade)


if __name__ == "__main__":
    unittest.main()
