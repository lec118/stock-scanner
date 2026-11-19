from dataclasses import replace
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
from stock_scanner.strategies import ema30_rise_watch as watch

KR = Symbol('096530', '씨젠', 'KOSDAQ')
US = Symbol('NVDA.O', 'NVIDIA', 'NASDAQ')
DAY = date(2026, 11, 20)


def make_daily(symbol=KR, *, last_gain=0.055, uptrend=True):
    days = []
    d = DAY
    while len(days) < 220:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    rows = []
    for i, day in enumerate(reversed(days)):
        if uptrend:
            c = 100.0 + i * 0.2
        else:
            c = 200.0 - i * 0.2
        rows.append(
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
        )
    prev_close = rows[-2].close
    new_close = round(prev_close * (1.0 + last_gain), 4)
    rows[-1] = replace(
        rows[-1],
        open=prev_close,
        high=max(prev_close, new_close) * 1.005,
        low=min(prev_close, new_close) * 0.995,
        close=new_close,
    )
    return rows


class Ema30RiseWatchTests(unittest.TestCase):
    def test_rising_matches_tbot_three_bar_rule(self):
        up = [100.0 + 0.1 * i for i in range(150)]
        dip = up[:-3] + [up[-4] - 2.0, up[-4] - 2.5, up[-4] - 3.0]
        self.assertTrue(watch.rising(up))
        self.assertFalse(watch.rising(dip))

    def test_evaluate_day_change_band_and_ema30_slope(self):
        event, reason = watch.evaluate(KR, make_daily(KR, last_gain=0.055, uptrend=True))
        self.assertEqual(reason, 'QUALIFIED')
        self.assertIsNotNone(event)
        self.assertEqual(event.stage, watch.STAGE)
        self.assertAlmostEqual(event.evidence['day_change'], 0.055, places=3)

        for bad_gain in (0.039, 0.071, -0.02):
            ev, rsn = watch.evaluate(KR, make_daily(KR, last_gain=bad_gain, uptrend=True))
            self.assertIsNone(ev)
            self.assertEqual(rsn, 'DAY_CHANGE_OUT_OF_RANGE')

        ev, rsn = watch.evaluate(KR, make_daily(KR, last_gain=0.055, uptrend=False))
        self.assertIsNone(ev)
        self.assertEqual(rsn, 'EMA30_NOT_RISING')

    def test_scan_symbol_emits_ema30_rise_without_hourly_fetch(self):
        rows = make_daily(KR, last_gain=0.052, uptrend=True)
        provider = SimpleNamespace(
            daily_bars=Mock(return_value=rows),
            hourly_bars=Mock(side_effect=AssertionError('hourly not needed for ema30 rise alone')),
        )
        now = session_bounds(KR, DAY)[1] + timedelta(minutes=20)
        cfg = {'daily_recovery': {'enabled': True}, 'ema30_rise': {'enabled': True}}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            store = Store(Path(tmp) / 'test.sqlite')
            try:
                events = scan_symbol(KR, provider, store, cfg, DAY, now=now)
                self.assertEqual([e.stage for e in events], [watch.STAGE])
                text = render_telegram(events[0])
                self.assertIn('EMA30 우상향', text)
                self.assertIn('+5.2%', text)
            finally:
                store.close()

    def test_batch_renders_ema30_sorted_biggest_first_and_combined(self):
        ev_a, _ = watch.evaluate(KR, make_daily(KR, last_gain=0.045, uptrend=True))
        ev_b, _ = watch.evaluate(Symbol('005930', '삼성전자', 'KOSPI'),
                                 make_daily(Symbol('005930', '삼성전자', 'KOSPI'), last_gain=0.068, uptrend=True))
        pages = render_candidate_batch('KRX', '2026-11-20', [ev_a, ev_b], 100, 100)
        self.assertEqual(len(pages), 1)
        self.assertIn('EMA30 우상향', pages[0])
        self.assertLess(pages[0].index('삼성전자'), pages[0].index('씨젠'))

        liq = SimpleNamespace(
            symbol=Symbol('000660', 'SK하이닉스', 'KOSPI'),
            stage='DAILY_RECOVERY',
            evidence={'support_date': '2026-11-10'},
        )
        combined = render_candidate_batch('KRX', '2026-11-20', [ev_a, liq], 100, 100)
        self.assertEqual(len(combined), 1)
        self.assertIn('🔵 유동성', combined[0])
        self.assertIn('📈 EMA30 우상향', combined[0])


if __name__ == '__main__':
    unittest.main()
