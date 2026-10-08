import unittest
from datetime import datetime, timedelta, timezone

from stock_scanner.models import Bar, Symbol, Evaluation
from stock_scanner.signals import render_telegram
from stock_scanner.strategies.common import check_175m_ma_alignment
from stock_scanner.strategies.daily_watch import evaluate as evaluate_daily_watch
from test_daily_watch import justem_like_bars, config as base_watch_config

KST = timezone(timedelta(hours=9))


class Test175mAlignment(unittest.TestCase):
    def test_check_175m_ma_alignment_true(self):
        # Monotonically increasing closes ensure E4 > S9 > E23 > S90
        closes = [100.0 + i * 2.0 for i in range(120)]
        self.assertTrue(check_175m_ma_alignment(closes))

    def test_check_175m_ma_alignment_false_downtrend(self):
        # Monotonically decreasing closes ensure inverted cascade
        closes = [500.0 - i * 2.0 for i in range(120)]
        self.assertFalse(check_175m_ma_alignment(closes))

    def test_check_175m_ma_alignment_short_history(self):
        # Less than 23 bars should return False
        closes = [100.0 + i for i in range(15)]
        self.assertFalse(check_175m_ma_alignment(closes))

    def test_daily_watch_respects_175m_config(self):
        bars = justem_like_bars()
        cfg = base_watch_config()
        cfg["require_175m_ma_alignment"] = True
        
        # JUSTEM fixture is bullishly cascaded
        res = evaluate_daily_watch(Symbol("417840", "저스템", "KOSDAQ"), bars, cfg, session_date=bars[-1].timestamp.date() + timedelta(days=1))
        self.assertIsNotNone(res)
        self.assertTrue(res.evidence.get("is_175m_aligned"))
        self.assertIn("175분봉 슈퍼 정배열(EMA9>SMA20>EMA50>SMA200) 지지", res.reasons[-1])

    def test_telegram_renders_175m_badge(self):
        res = Evaluation(
            symbol=Symbol("033790", "피노", "KOSDAQ"),
            strategy="#2 일봉 주도봉 첫 눌림",
            stage="DAILY_WATCH",
            grade="S",
            signal_time=datetime(2026, 10, 8, 15, 30, tzinfo=KST),
            trigger=11420.0,
            chase_limit=11800.0,
            invalidation=10500.0,
            nearest_resistance=13000.0,
            rr=2.5,
            reasons=["EMA9 지지 반등", "175분봉 슈퍼 정배열"],
            evidence={
                "daily_basis_date": "2026-10-08",
                "daily_close": 11420.0,
                "is_175m_aligned": True,
            },
        )
        rendered = render_telegram(res)
        self.assertIn("175분봉 슈퍼 정배열", rendered)
        self.assertIn("EMA9 > SMA20 > EMA50 > SMA200 확정", rendered)


if __name__ == "__main__":
    unittest.main()
