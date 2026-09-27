import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from stock_scanner.models import Bar, Symbol
from stock_scanner.strategies.daily_watch import _visible_resistance, evaluate


KST = timezone(timedelta(hours=9))


def justem_like_bars() -> list[Bar]:
    """Frozen behavioural reference; no live network or symbol exception."""
    start = datetime(2026, 5, 25, tzinfo=KST)
    bars = []
    for index in range(61):
        close = 8_500 + index * 42
        bars.append(Bar(
            "417840", "1d", start + timedelta(days=index),
            close - 80, close + 180, close - 180, close, 350_000,
        ))
    rows = [
        (11370,12180,10900,12090,399705),
        (12000,12330,11770,12190,236709),
        (12460,12770,12030,12720,368526),
        (12820,13400,12820,13320,593647),
        (12900,14050,12400,13900,664835),
        (14160,14180,13530,14110,546122),
        (13770,15400,13700,15030,1540863),
        (15290,16070,14570,14970,1507329),
        (15070,15240,14560,15110,631034),
        (15480,15480,13940,14080,1295815),
        (14080,14430,13890,13890,729115),
        (13890,14200,13710,13890,757292),
        (13890,15060,13790,14790,1443224),
        (14250,16500,14250,15720,2875484),
        (15310,15410,14480,14690,730077),
        (14710,15220,14280,14580,653448),
        (14460,14800,14170,14570,466809),
        (14670,14860,14200,14470,478546),
        (14710,15240,14490,14770,590183),
    ]
    dates = (
        "2026-08-25", "2026-08-26", "2026-08-27", "2026-08-28", "2026-08-31",
        "2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-07",
        "2026-09-08", "2026-09-09", "2026-09-10", "2026-09-11", "2026-09-14",
        "2026-09-15", "2026-09-16", "2026-09-17", "2026-09-18",
    )
    for stamp_text, (opened, high, low, close, volume) in zip(dates, rows):
        bars.append(Bar(
            "417840", "1d", datetime.fromisoformat(stamp_text).replace(tzinfo=KST),
            opened, high, low, close, volume,
        ))
    return bars


def config() -> dict:
    return {
        "enabled": True,
        "trend_slope_bars": 5,
        "minimum_pullback_bars": 2,
        "maximum_pullback_bars": 6,
        "breakout_lookback_bars": 10,
        "volume_lookback_bars": 20,
        "minimum_impulse_pct": .05,
        "maximum_impulse_pct": .35,
        "minimum_impulse_value_ratio": 1.5,
        "minimum_impulse_body_share": .45,
        "maximum_pullback_pct": .12,
        "maximum_pullback_value_ratio": .65,
        "maximum_pullback_range_ratio": .75,
        "sma20_support_buffer_atr": .25,
        "minimum_signal_close_location": .35,
        "minimum_signal_value_ratio": 1.0,
        "maximum_ema9_extension_atr": .75,
        "minimum_rr": 1.5,
        "stop_atr_buffer": .15,
        "maximum_stop_distance_pct": .08,
        "maximum_chase_atr": .5,
        "s_grade_impulse_value_ratio": 2.0,
        "s_grade_contraction_ratio": .40,
        "s_grade_minimum_rr": 2.0,
    }


class DailyWatchTests(unittest.TestCase):
    def test_open_air_breakout_has_no_fabricated_rr_target(self):
        bars = justem_like_bars()
        signal = replace(bars[-1], high=20_000, close=19_000)
        self.assertIsNone(_visible_resistance(bars[:-1], signal, bars[-6], True))
        self.assertEqual(bars[-6].high, _visible_resistance(bars[:-1], signal, bars[-6], False))

    def test_breakout_resistance_must_be_above_signal_high(self):
        bars = justem_like_bars()
        signal = replace(bars[-1], high=15_500, close=15_200)
        impulse = replace(bars[-6], high=15_000)
        resistance = _visible_resistance(bars[:-1], signal, impulse, True)
        self.assertTrue(resistance is None or resistance > signal.high)

    def test_intraday_wick_without_close_break_is_still_impulse_resistance(self):
        bars = justem_like_bars()
        impulse = replace(bars[-6], high=15_000)
        signal = replace(bars[-1], high=15_500, close=14_900)
        self.assertEqual(impulse.high, _visible_resistance(bars[:-1], signal, impulse, True))

    def test_justem_daily_first_pullback_is_selected(self):
        result = evaluate(
            Symbol("417840", "저스템", "KOSDAQ"),
            justem_like_bars(), config(), date(2026, 9, 21),
        )
        self.assertIsNotNone(result)
        self.assertEqual("DAILY_WATCH", result.stage)
        self.assertEqual("2026-09-18", result.evidence["daily_basis_date"])
        self.assertEqual("2026-09-11", result.evidence["impulse_date"])
        self.assertEqual(4, result.evidence["pullback_bars"])
        self.assertLess(result.evidence["contraction_ratio"], .40)
        self.assertGreaterEqual(result.rr, 1.5)
        self.assertEqual(14_770, result.trigger)
        self.assertGreaterEqual(result.chase_limit, result.trigger)

    def test_current_session_daily_bar_is_never_used(self):
        bars = justem_like_bars()
        baseline = evaluate(
            Symbol("417840", "저스템", "KOSDAQ"), bars, config(),
            date(2026, 9, 21),
        )
        bars.append(replace(
            bars[-1], timestamp=datetime(2026, 9, 21, tzinfo=KST),
            open=20_000, high=25_000, low=5_000, close=6_000,
        ))
        replay = evaluate(
            Symbol("417840", "저스템", "KOSDAQ"), bars, config(),
            date(2026, 9, 21),
        )
        self.assertEqual(baseline.identity(), replay.identity())

    def test_high_volume_support_break_is_rejected(self):
        bars = justem_like_bars()
        bars[-3] = replace(bars[-3], low=12_000, close=12_100, volume=4_000_000)
        self.assertIsNone(evaluate(
            Symbol("417840", "저스템", "KOSDAQ"), bars, config(),
            date(2026, 9, 21),
        ))

    def test_zero_activity_pullback_fails_closed_without_crashing(self):
        bars = justem_like_bars()
        for index in range(-5, -1):
            bars[index] = replace(bars[index], volume=0)
        self.assertIsNone(evaluate(
            Symbol("417840", "저스템", "KOSDAQ"), bars, config(),
            date(2026, 9, 21),
        ))

    def test_invalid_slope_window_fails_closed(self):
        settings = config()
        settings["trend_slope_bars"] = 500
        self.assertIsNone(evaluate(
            Symbol("417840", "저스템", "KOSDAQ"), justem_like_bars(), settings,
            date(2026, 9, 21),
        ))


if __name__ == "__main__":
    unittest.main()
