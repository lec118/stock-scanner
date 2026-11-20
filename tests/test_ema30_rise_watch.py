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
from stock_scanner.indicators import ema
from stock_scanner.models import Bar, Symbol
from stock_scanner.scanner import scan_symbol
from stock_scanner.signals import render_candidate_batch, render_telegram
from stock_scanner.storage import Store
from stock_scanner.strategies import ema30_rise_watch as watch

KR = Symbol('096530', '씨젠', 'KOSDAQ')
DAY = date(2026, 11, 20)

# Exact same synthetic trajectories as 트봇/tests/test_ema30_rise_watch.py
FALL = [200.0 - 0.1 * i for i in range(180)]
RISE = FALL + [FALL[-1] + 0.3 * (k + 1) for k in range(40)]
CROSS = RISE[:194]
GLUED = [100.0 + 0.01 * i for i in range(220)]
DIP = CROSS[:-3] + [CROSS[-4] - 2.0, CROSS[-4] - 2.5, CROSS[-4] - 3.0]


def bars_from_closes(symbol, closes, *, last_gain=None):
    days = []
    d = DAY
    while len(days) < len(closes):
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    series = list(closes)
    if last_gain is not None:
        series[-1] = series[-2] * (1.0 + last_gain)
    rows = []
    for day, c in zip(reversed(days), series):
        rows.append(
            Bar(
                symbol.code,
                '1d',
                datetime.combine(day, datetime.min.time(), market_zone(symbol)),
                c,
                c * 1.005,
                c * 0.995,
                c,
                1_000_000,
            )
        )
    return rows


def cross_sequence():
    """220-bar sequence whose bar [-1] is right at the EMA30/EMA50 cross when bumped +3~7%."""
    base = [200.0 - 0.1 * i for i in range(206)]
    rise = base + [base[-1] + 0.3 * (k + 1) for k in range(13)]
    return rise + [rise[-1]]


class Ema30RiseWatchTests(unittest.TestCase):
    def test_qualifies_when_ema30_comes_up_from_under_ema50_to_meet_it(self):
        spread = lambda c: ema(c, 30)[-1] / ema(c, 50)[-1] - 1
        hits = [j for j in range(180, len(RISE)) if watch.qualifies(RISE[:j + 1])]
        self.assertGreater(len(hits), 0)
        self.assertTrue(all(abs(spread(RISE[:j + 1])) <= watch.MAX_SPREAD for j in hits))
        self.assertLess(spread(RISE[:hits[0]]), -watch.MAX_SPREAD)  # still apart the bar before
        self.assertFalse(watch.qualifies(GLUED))                    # glued sideways: never came from under
        self.assertFalse(watch.qualifies(DIP))                      # EMA30 turning down
        self.assertFalse(watch.qualifies(FALL + [FALL[-1] + 2.7] * 3))  # both up, but still apart

    def test_evaluate_day_change_3_to_7_pct_and_gap_cap(self):
        padded = cross_sequence()
        event, reason = watch.evaluate(KR, bars_from_closes(KR, padded, last_gain=0.033))
        self.assertEqual(reason, 'QUALIFIED')
        self.assertIsNotNone(event)
        self.assertEqual(event.stage, watch.STAGE)
        self.assertEqual(event.evidence['policy'], watch.POLICY)

        for bad_gain in (0.029, 0.071, -0.01):
            ev, rsn = watch.evaluate(KR, bars_from_closes(KR, padded, last_gain=bad_gain))
            self.assertIsNone(ev)
            self.assertEqual(rsn, 'DAY_CHANGE_OUT_OF_RANGE')

        ev, rsn = watch.evaluate(KR, bars_from_closes(KR, GLUED, last_gain=0.05))
        self.assertIsNone(ev)
        self.assertIn(rsn, ('EMA30_NOT_FROM_UNDER', 'EMA30_EMA50_NOT_MEETING'))

        # Stretched close > +5% over EMA30 rejected when max_gap is tightened
        ev, rsn = watch.evaluate(KR, bars_from_closes(KR, padded, last_gain=0.05), {'max_gap': 0.005})
        self.assertIsNone(ev)
        self.assertEqual(rsn, 'PRICE_STRETCHED_OVER_EMA30')

    def test_scan_symbol_emits_ema30_rise_without_hourly_fetch(self):
        padded = cross_sequence()
        rows = bars_from_closes(KR, padded, last_gain=0.042)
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
                self.assertIn('+4.2%', text)
            finally:
                store.close()

    def test_batch_renders_ema30_sorted_biggest_first_and_combined(self):
        padded = cross_sequence()
        ev_a, _ = watch.evaluate(KR, bars_from_closes(KR, padded, last_gain=0.033))
        sym_b = Symbol('005930', '삼성전자', 'KOSPI')
        ev_b, _ = watch.evaluate(sym_b, bars_from_closes(sym_b, padded, last_gain=0.042))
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
