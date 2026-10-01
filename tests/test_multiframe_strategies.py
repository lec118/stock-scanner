import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.scanner import scan_monthly_symbol, scan_weekly_symbol
from stock_scanner.signals import render_summary, render_telegram
from stock_scanner.storage import Store
from stock_scanner.strategies import (
    monthly_compression,
    monthly_watch,
    weekly_compression,
    weekly_watch,
)

KST = timezone(timedelta(hours=9))


def make_bar_series(count: int, start_price: float = 10000.0, step: float = 100.0, timeframe: str = "1w") -> list[Bar]:
    base_date = datetime(2025, 1, 3, tzinfo=KST)
    bars = []
    price = start_price
    for i in range(count):
        stamp = base_date + timedelta(days=i * (7 if timeframe == "1w" else 30))
        bars.append(
            Bar(
                symbol="005930",
                timeframe=timeframe,
                timestamp=stamp,
                open=price,
                high=price + 500,
                low=price - 300,
                close=price + 200,
                volume=1_000_000,
                traded_value=(price + 200) * 1_000_000,
                is_complete=True,
            )
        )
        price += step
    return bars


class TestMultiframeStrategies(unittest.TestCase):
    def setUp(self):
        self.symbol = Symbol("005930", "삼성전자", "KOSPI")
        self.session_date = date(2026, 10, 1)

    def test_weekly_scan_excludes_current_week_until_weekend(self):
        monday = datetime(2026, 9, 28, tzinfo=KST)
        bars = [Bar(self.symbol.code, "1w", monday - timedelta(weeks=50 - i),
                    100, 105, 95, 101, 1000) for i in range(51)]
        provider = SimpleNamespace(weekly_bars=lambda *_args, **_kwargs: bars)
        store = MagicMock()
        with patch.object(weekly_watch, "evaluate", return_value=None) as watch, \
             patch.object(weekly_compression, "evaluate", return_value=None):
            scan_weekly_symbol(self.symbol, provider, store, {}, date(2026, 10, 1))
            self.assertEqual(len(watch.call_args.args[1]), 50)
            scan_weekly_symbol(self.symbol, provider, store, {}, date(2026, 10, 3))
            self.assertEqual(len(watch.call_args.args[1]), 51)

    def test_monthly_scan_excludes_current_month_and_surfaces_provider_error(self):
        bars = []
        for i in range(31):
            month_index = 4 + i - 1
            stamp = datetime(2024 + month_index // 12,
                             month_index % 12 + 1, 1, tzinfo=KST)
            bars.append(Bar(self.symbol.code, "1m", stamp, 100, 105, 95, 101, 1000))
        provider = SimpleNamespace(monthly_bars=lambda *_args, **_kwargs: bars)
        store = MagicMock()
        with patch.object(monthly_watch, "evaluate", return_value=None) as watch, \
             patch.object(monthly_compression, "evaluate", return_value=None):
            scan_monthly_symbol(self.symbol, provider, store, {}, date(2026, 10, 15))
            self.assertEqual(len(watch.call_args.args[1]), 30)
        provider.monthly_bars = MagicMock(side_effect=RuntimeError("provider down"))
        with self.assertRaisesRegex(RuntimeError, "provider down"):
            scan_monthly_symbol(self.symbol, provider, store, {}, date(2026, 10, 15))

    def test_weekly_watch_insufficient_bars_returns_none(self):
        bars = make_bar_series(20, timeframe="1w")
        res = weekly_watch.evaluate(self.symbol, bars, {"enabled": True}, self.session_date)
        self.assertIsNone(res)

    def test_weekly_compression_insufficient_bars_returns_none(self):
        bars = make_bar_series(25, timeframe="1w")
        res = weekly_compression.evaluate(self.symbol, bars, {"enabled": True}, self.session_date)
        self.assertIsNone(res)

    def test_monthly_watch_insufficient_bars_returns_none(self):
        bars = make_bar_series(15, timeframe="1m")
        res = monthly_watch.evaluate(self.symbol, bars, {"enabled": True}, self.session_date)
        self.assertIsNone(res)

    def test_monthly_compression_insufficient_bars_returns_none(self):
        bars = make_bar_series(18, timeframe="1m")
        res = monthly_compression.evaluate(self.symbol, bars, {"enabled": True}, self.session_date)
        self.assertIsNone(res)

    def test_render_telegram_weekly_watch(self):
        ev = Evaluation(
            symbol=self.symbol,
            strategy="#1_Weekly_Watch",
            stage="WEEKLY_WATCH",
            grade="S",
            signal_time=datetime(2026, 9, 25, tzinfo=KST),
            trigger=50000.0,
            chase_limit=51500.0,
            invalidation=46000.0,
            nearest_resistance=75000.0,
            rr=3.0,
            reasons=["주봉 주도봉 후 눌림목 확인"],
            evidence={
                "weekly_basis_date": "2026-09-25",
                "weekly_close": 50000.0,
                "ema9w": 48000.0,
                "sma20w": 45000.0,
                "ema50w": 40000.0,
                "impulse_date": "2026-09-11",
                "impulse_gain_pct": 25.5,
                "impulse_vol_ratio": 2.5,
                "pullback_weeks": 2,
                "pullback_low": 46000.0,
                "volume_dry_ratio": 0.45,
                "holding_target": "1개월 ~ 6개월",
                "trailing_rule": "주봉 9주선 이탈 시 트레일링",
            },
        )
        msg = render_telegram(ev)
        self.assertIn("🌊", msg)
        self.assertIn("중기 주봉 추세", msg)
        self.assertIn("주봉 첫 눌림목", msg)
        self.assertIn("삼성전자", msg)
        self.assertIn("9주/20주/50주선", msg)
        self.assertIn("1개월 ~ 6개월", msg)

    def test_render_telegram_monthly_compression(self):
        ev = Evaluation(
            symbol=self.symbol,
            strategy="#4_Monthly_Compression",
            stage="MONTHLY_COMPRESSION",
            grade="A",
            signal_time=datetime(2026, 9, 30, tzinfo=KST),
            trigger=60000.0,
            chase_limit=63000.0,
            invalidation=52000.0,
            nearest_resistance=120000.0,
            rr=4.0,
            reasons=["월봉 다년간의 박스권 수축 후 재점화"],
            evidence={
                "monthly_basis_date": "2026-09-30",
                "monthly_close": 60000.0,
                "ema9m": 54000.0,
                "sma20m": 50000.0,
                "base_months": 5,
                "base_range_pct": 14.5,
                "base_high": 58000.0,
                "base_low": 52000.0,
                "ignition_vol_ratio": 2.1,
                "holding_target": "6개월 ~ 2년 (텐배거 파동)",
                "trailing_rule": "월봉 9월선 이탈 시 최종 졸업",
            },
        )
        msg = render_telegram(ev)
        self.assertIn("🏛️", msg)
        self.assertIn("장기 월봉 슈퍼사이클", msg)
        self.assertIn("월봉 장기 박스 돌파", msg)
        self.assertIn("삼성전자", msg)
        self.assertIn("9개월/20개월선", msg)
        self.assertIn("텐배거 파동", msg)

    def test_render_summary_timeframes(self):
        weekly_summary = render_summary("KRX", 100, 100, 2, timeframe="weekly")
        self.assertIn("🌊", weekly_summary)
        self.assertIn("주봉 중기", weekly_summary)
        self.assertIn("추천 종목 2건 포착", weekly_summary)

        monthly_summary = render_summary("KRX", 100, 100, 0, timeframe="monthly")
        self.assertIn("🏛️", monthly_summary)
        self.assertIn("월봉 장기", monthly_summary)
        self.assertIn("조건 부합 종목 0건", monthly_summary)

    def test_us_weekly_scan_and_rendering(self):
        us_sym = Symbol("WBD.O", "Warner Bros Discovery", "NASDAQ")
        bars = make_bar_series(60, timeframe="1w")
        provider = SimpleNamespace(weekly_bars=lambda *_args, **_kwargs: bars)
        store = MagicMock()
        with patch.object(weekly_watch, "evaluate", return_value=None), \
             patch.object(weekly_compression, "evaluate", return_value=None):
            results = scan_weekly_symbol(us_sym, provider, store, {}, date(2026, 10, 1))
            self.assertEqual(results, [])

        ev = Evaluation(
            symbol=us_sym,
            strategy="#4_Weekly_Compression",
            stage="WEEKLY_COMPRESSION",
            grade="S",
            signal_time=datetime(2026, 9, 21, tzinfo=KST),
            trigger=30.86,
            chase_limit=31.79,
            invalidation=26.60,
            nearest_resistance=None,
            rr=None,
            reasons=["주봉 6주간 변동성 수축 후 대량 거래대금 상방 돌파"],
            evidence={
                "timeframe": "1w",
                "weekly_basis_date": "2026-09-21",
                "weekly_close": 30.86,
                "ema9w": 28.37,
                "sma20w": 27.31,
                "ema50w": 25.22,
                "base_weeks": 6,
                "base_range_pct": 9.0,
                "base_high": 28.99,
                "base_low": 26.60,
                "ignition_vol_ratio": 6.31,
                "stop_distance_pct": 13.8,
                "holding_target": "1개월 ~ 6개월 (중기 추세)",
                "trailing_rule": "주봉 9주선(EMA9W) 하향 이탈 시 트레일링 익절",
            },
        )
        msg = render_telegram(ev)
        self.assertIn("🇺🇸 미국주식", msg)
        self.assertIn("🌊 중기 주봉 추세", msg)
        self.assertIn("Warner Bros Discovery", msg)
        self.assertIn("$30.86", msg)
        self.assertIn("$28.37", msg)


if __name__ == "__main__":
    unittest.main()
