import unittest
from datetime import date, datetime, timedelta, timezone

from stock_scanner.models import Bar, Symbol
from stock_scanner.scanner import _select_daily_signal
from stock_scanner.signals import render_telegram
from stock_scanner.strategies import daily_spring

KST = timezone(timedelta(hours=9))


def spring_fixture_bars() -> list[Bar]:
    """Synthetic bars forming an uptrend, a shakeout dip below SMA20, and a reclaim."""
    start = datetime(2026, 5, 1, tzinfo=KST)
    bars: list[Bar] = []
    
    # 80 base bars trending upward to establish SMA20 and moving averages
    for i in range(80):
        c = 10_000.0 + i * 50.0
        bars.append(Bar(
            "033790", "1d", start + timedelta(days=i),
            c - 20, c + 80, c - 80, c, 100_000,
            estimated_traded_value=c * 100_000, is_complete=True,
        ))
    
    curr_c = bars[-1].close
    # Rally up to range high ~15,800
    for i in range(7):
        curr_c += 260.0
        bars.append(Bar(
            "033790", "1d", start + timedelta(days=80 + i),
            curr_c - 50, curr_c + 150, curr_c - 100, curr_c, 120_000,
            estimated_traded_value=curr_c * 120_000, is_complete=True,
        ))
        
    # Pull back toward SMA20
    for i in range(3):
        curr_c -= 380.0
        bars.append(Bar(
            "033790", "1d", start + timedelta(days=87 + i),
            curr_c + 50, curr_c + 100, curr_c - 50, curr_c, 80_000,
            estimated_traded_value=curr_c * 80_000, is_complete=True,
        ))
        
    # Dip below SMA20 (Shakeout / Spring Bar)
    dip_low = 14_000.0
    dip_close = 14_100.0
    bars.append(Bar(
        "033790", "1d", start + timedelta(days=90),
        14_300.0, 14_350.0, dip_low, dip_close, 70_000,
        estimated_traded_value=dip_close * 70_000, is_complete=True,
    ))
    
    # Reclaim Bar (Signal Bar)
    reclaim_open = 14_150.0
    reclaim_close = 14_550.0
    bars.append(Bar(
        "033790", "1d", start + timedelta(days=91),
        reclaim_open, 14_600.0, 14_100.0, reclaim_close, 250_000,
        estimated_traded_value=reclaim_close * 250_000, is_complete=True,
    ))
    
    return bars


class DailySpringTests(unittest.TestCase):
    def test_spring_detected_with_tight_stop_and_rr(self):
        bars = spring_fixture_bars()
        cfg = {
            "enabled": True,
            "require_175m_ma_alignment": False,  # tested separately
            "spring_lookback_bars": 4,
            "minimum_signal_value_ratio": 1.25,
            "minimum_signal_body_share": 0.40,
            "minimum_signal_close_location": 0.50,
            "minimum_rr": 1.50,
        }
        res = daily_spring.evaluate(
            Symbol("033790", "피노", "KOSDAQ"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(res)
        self.assertEqual("DAILY_SPRING", res.stage)
        self.assertIn("스프링", res.strategy)
        self.assertIn("spring_low", res.evidence)
        self.assertTrue(res.trigger > res.invalidation)
        self.assertGreaterEqual(res.rr, 1.50)

    def test_no_spring_when_no_shakeout_dip(self):
        bars = spring_fixture_bars()
        # Overwrite the dip bar to stay well above support
        bars[-2] = Bar(
            "033790", "1d", bars[-2].timestamp,
            bars[-1].close - 20, bars[-1].close + 100, bars[-1].close - 30, bars[-1].close - 10,
            100_000, estimated_traded_value=1_000_000_000, is_complete=True,
        )
        cfg = {"enabled": True, "require_175m_ma_alignment": False}
        res = daily_spring.evaluate(
            Symbol("033790", "피노", "KOSDAQ"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNone(res)

    def test_reclaim_failed_if_signal_bar_bearish(self):
        bars = spring_fixture_bars()
        # Make the last bar bearish
        bars[-1] = Bar(
            "033790", "1d", bars[-1].timestamp,
            bars[-1].close + 200, bars[-1].close + 300, bars[-1].close - 50, bars[-1].close,
            250_000, estimated_traded_value=1_000_000_000, is_complete=True,
        )
        cfg = {"enabled": True, "require_175m_ma_alignment": False}
        res = daily_spring.evaluate(
            Symbol("033790", "피노", "KOSDAQ"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNone(res)

    def test_telegram_render_spring(self):
        bars = spring_fixture_bars()
        cfg = {"enabled": True, "require_175m_ma_alignment": False}
        res = daily_spring.evaluate(
            Symbol("033790", "피노", "KOSDAQ"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(res)
        msg = render_telegram(res)
        self.assertIn("와이코프 스프링", msg)
        self.assertIn("스프링 저점", msg)
        self.assertIn("재탈환 지지선", msg)

    def test_select_daily_signal_prefers_s_grade_spring(self):
        bars = spring_fixture_bars()
        cfg = {"enabled": True, "require_175m_ma_alignment": False}
        spring_res = daily_spring.evaluate(
            Symbol("033790", "피노", "KOSDAQ"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNotNone(spring_res)
        
        # Test 2-arg compatibility
        selected_2 = _select_daily_signal(None, None)
        self.assertEqual([], selected_2)
        
        # Test 3-arg selection
        selected_3 = _select_daily_signal(None, None, spring_res)
        self.assertEqual(1, len(selected_3))
        self.assertEqual("DAILY_SPRING", selected_3[0].stage)

    def test_spring_respects_175m_filter(self):
        bars = spring_fixture_bars()
        # In spring_fixture_bars, 175m alignment is not satisfied due to recent dip
        cfg = {"enabled": True, "require_175m_ma_alignment": True}
        res = daily_spring.evaluate(
            Symbol("033790", "피노", "KOSDAQ"),
            bars,
            cfg,
            session_date=bars[-1].timestamp.date() + timedelta(days=1),
        )
        self.assertIsNone(res)


if __name__ == "__main__":
    unittest.main()
