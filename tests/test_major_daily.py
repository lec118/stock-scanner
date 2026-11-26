from datetime import date, datetime, timedelta
from contextlib import redirect_stdout
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from stock_scanner.data.closed_hourly import market_zone, session_bounds
from stock_scanner.models import Bar, Symbol
from stock_scanner.scanner import scan_symbol
from stock_scanner.signals import render_candidate_batch, render_telegram
from stock_scanner.storage import Store
from stock_scanner.strategies import major_daily as rule

KR = Symbol('005930', '삼성전자', 'KOSPI')
US = Symbol('NVDA.O', 'NVIDIA', 'NASDAQ')
DAY = date(2026, 11, 26)


def make_daily(symbol=KR, *, closes=None, uptrend=True):
    if closes is None:
        closes = [100.0 + i * (0.2 if uptrend else -0.2) for i in range(220)]
    days = []
    d = DAY
    while len(days) < len(closes):
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return [
        Bar(
            symbol.code,
            '1d',
            datetime.combine(day, datetime.min.time(), market_zone(symbol)),
            c,
            c * 1.01,
            c * 0.99,
            c,
            1_000_000,
        )
        for day, c in zip(reversed(days), closes)
    ]


class MajorDailyTests(unittest.TestCase):
    def test_rsi2_triggers_on_sharp_pullback_above_sma200_only(self):
        closes = [100.0 + i * 0.2 for i in range(217)] + [142.0, 138.0, 133.0]
        found, reasons = rule.evaluate_all(KR, make_daily(KR, closes=closes))
        self.assertEqual(reasons[rule.STAGE_RSI2], 'QUALIFIED')
        self.assertEqual(reasons[rule.STAGE_TURTLE], 'NO_20D_BREAKOUT')
        self.assertEqual([e.stage for e in found], [rule.STAGE_RSI2])
        self.assertLess(found[0].evidence['rsi2'], 10.0)
        self.assertGreater(found[0].evidence['daily_close'], found[0].evidence['sma200'])
        self.assertGreater(found[0].evidence['sma5'], found[0].evidence['daily_close'])

        # Below SMA200 must never trigger RSI(2)
        down_closes = [200.0 - i * 0.2 for i in range(217)] + [155.0, 150.0, 145.0]
        found_dn, reasons_dn = rule.evaluate_all(KR, make_daily(KR, closes=down_closes))
        self.assertEqual(reasons_dn[rule.STAGE_RSI2], 'BELOW_SMA200')
        self.assertEqual(found_dn, [])

    def test_turtle_triggers_on_20d_high_breakout_above_sma200_only(self):
        closes = [100.0 + i * 0.2 for i in range(219)] + [150.0]
        found, reasons = rule.evaluate_all(US, make_daily(US, closes=closes))
        self.assertEqual(reasons[rule.STAGE_TURTLE], 'QUALIFIED')
        self.assertEqual(reasons[rule.STAGE_RSI2], 'RSI2_NOT_OVERSOLD')
        self.assertEqual([e.stage for e in found], [rule.STAGE_TURTLE])
        self.assertGreater(found[0].evidence['daily_close'], found[0].evidence['breakout_high'])
        self.assertLess(found[0].evidence['exit_low'], found[0].evidence['daily_close'])

    def test_scan_symbol_runs_major_daily_only_without_hourly_fetch(self):
        closes = [100.0 + i * 0.2 for i in range(217)] + [142.0, 138.0, 133.0]
        rows = make_daily(KR, closes=closes)
        provider = SimpleNamespace(
            daily_bars=Mock(return_value=rows),
            hourly_bars=Mock(side_effect=AssertionError('hourly not needed for major_daily')),
        )
        now = session_bounds(KR, DAY)[1] + timedelta(minutes=20)
        cfg = {
            'daily_recovery': {'enabled': True, 'liquidity_enabled': False},
            'ema30_rise': {'enabled': False},
            'major_daily': {'enabled': True, 'rsi2_enabled': True, 'turtle_enabled': True},
        }
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            store = Store(Path(tmp) / 'test.sqlite')
            try:
                events = scan_symbol(KR, provider, store, cfg, DAY, now=now)
                self.assertEqual([e.stage for e in events], [rule.STAGE_RSI2])
                text = render_telegram(events[0])
                self.assertIn('RSI(2) 눌림목', text)
                self.assertIn('SMA5', text)
            finally:
                store.close()

    def test_batch_renders_rsi2_and_turtle_with_exit_rules(self):
        ev_a = rule.evaluate_all(KR, make_daily(KR, closes=[100.0 + i * 0.2 for i in range(217)] + [142.0, 138.0, 133.0]))[0][0]
        ev_b = rule.evaluate_all(US, make_daily(US, closes=[100.0 + i * 0.2 for i in range(219)] + [150.0]))[0][0]
        pages = render_candidate_batch('KRX', '2026-11-26', [ev_a, ev_b], 100, 100)
        self.assertEqual(len(pages), 1)
        self.assertIn('📉 RSI(2) 눌림목', pages[0])
        self.assertIn('🐢 터틀 20일 돌파', pages[0])
        self.assertIn('청산 SMA5', pages[0])
        self.assertIn('청산 10일저점', pages[0])
        self.assertIn('일봉 종가 SMA5 위 회복', pages[0])
        self.assertIn('직전 10거래일 저점', pages[0])
        # Telegram HTML parse_mode rejects any bare '<' or '>' outside valid tags.
        import re
        stripped = re.sub(r'</?(?:b|a(?:\s+href="[^"]*")?)>', '', pages[0])
        self.assertNotIn('<', stripped)
        self.assertNotIn('>', stripped)

    def test_edge_cases_flat_rsi_invalid_params_and_nan_sort_safety(self):
        # Completely flat price should produce neutral RSI 50 (not false oversold < 10)
        flat = [100.0] * 220
        self.assertEqual(rule.wilder_rsi(flat, 2)[-1], 50.0)
        found, reasons = rule.evaluate_all(KR, make_daily(KR, closes=flat))
        self.assertEqual(found, [])
        self.assertEqual(reasons[rule.STAGE_RSI2], 'BELOW_SMA200')

        # Bool / invalid parameters fail closed
        _, bad = rule.evaluate_all(KR, make_daily(KR), {'rsi2_threshold': True})
        self.assertEqual(bad[rule.STAGE_RSI2], 'INVALID_PARAMETERS')
        _, bad2 = rule.evaluate_all(KR, make_daily(KR), {'sma5_period': 0})
        self.assertEqual(bad2[rule.STAGE_RSI2], 'INVALID_PARAMETERS')

        # NaN/bool in evidence never crashes batch sorting or renders 'nan'
        corrupt = SimpleNamespace(
            symbol=KR,
            stage=rule.STAGE_RSI2,
            evidence={'daily_close': 100, 'rsi2': float('nan'), 'sma5': 105},
        )
        pages = render_candidate_batch('KRX', '2026-11-26', [corrupt], 1, 1)
        self.assertEqual(len(pages), 1)
        self.assertNotIn('nan', pages[0].lower())
        self.assertIn('RSI(2) -', pages[0])

    def test_major_daily_works_standalone_when_daily_recovery_disabled(self):
        closes = [100.0 + i * 0.2 for i in range(217)] + [142.0, 138.0, 133.0]
        provider = SimpleNamespace(
            daily_bars=Mock(return_value=make_daily(KR, closes=closes)),
            hourly_bars=Mock(side_effect=AssertionError('hourly must not be fetched')),
        )
        now = session_bounds(KR, DAY)[1] + timedelta(minutes=20)
        cfg = {'daily_recovery': {'enabled': False}, 'major_daily': {'enabled': True}}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            store = Store(Path(tmp) / 'test.sqlite')
            try:
                events = scan_symbol(KR, provider, store, cfg, DAY, now=now)
                self.assertEqual([e.stage for e in events], [rule.STAGE_RSI2])
            finally:
                store.close()

    def test_batch_curates_top_3_per_strategy_by_rsi2_and_volume_ratio(self):
        turtles = [
            SimpleNamespace(symbol=Symbol(f'00000{i}', f'종목{i}', 'KOSPI'),
                            stage=rule.STAGE_TURTLE,
                            evidence={'daily_close': 10000, 'breakout_high': 9900, 'exit_low': 9000,
                                      'vol_ratio': float(i), 'avg20_value': 1e10})
            for i in range(1, 6)
        ]
        pages = render_candidate_batch('KRX', '2026-11-26', turtles, 100, 100, max_per_strategy=3)
        self.assertEqual(len(pages), 1)
        self.assertIn('상위 3/5', pages[0])
        self.assertEqual(pages[0].count('<a href='), 3)
        # Highest vol_ratio (종목5, 종목4, 종목3) kept; 종목1, 종목2 trimmed
        self.assertIn('종목5', pages[0])
        self.assertIn('종목3', pages[0])
        self.assertNotIn('종목2', pages[0])
        self.assertLess(pages[0].index('종목5'), pages[0].index('종목4'))


if __name__ == '__main__':
    unittest.main()
