from datetime import datetime, timezone
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from stock_scanner.data.closed_hourly import KST
from stock_scanner.data.naver_us import ET_ZONE
from stock_scanner.data.yahoo import YahooProvider
from stock_scanner.models import Bar, Symbol
from stock_scanner.scanner import scan_monthly_sma10_symbol
from stock_scanner.signals import render_candidate_batch, render_telegram
from stock_scanner.storage import Store
from stock_scanner.strategies import monthly_sma10 as rule

KR = Symbol('005930', '삼성전자', 'KOSPI')
US = Symbol('NVDA.O', 'NVIDIA', 'NASDAQ')

GOOD_FIN = dict(mcap_eok=12000.0, opm=12.5, rev_growth=25.0, pbr=2.1, frg=18.0)


def make_samsung_2506_bars(symbol=KR, *, vol=3_000_000_000.0, start_year=2024, start_month=1):
    """25-month series: 10m uptrend -> 10m below SMA10 -> clean bullish piercing candle on month 25."""
    closes = [80.0] * 14 + [74.0, 62.0, 59.0, 54.0, 53.0, 52.0, 54.5, 57.5, 55.5, 56.2, 60.0]
    bars = []
    y, m = start_year, start_month
    for idx, c in enumerate(closes):
        if idx == len(closes) - 1:
            # Piercing candle: opens at 56.3 (<= SMA10 ~56.4), closes at 60.0 (+6.6% body, 68% range)
            o, h, l = 56.3, 61.6, 56.2
        else:
            o, h, l = c, c * 1.02, c * 0.98
        bars.append(Bar(symbol.code, '1M', datetime(y, m, 1, tzinfo=KST), o, h, l, c, vol, is_complete=True))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return bars


def make_samsung_2610_down_bars(symbol=US, *, vol=2_000_000.0):
    """25-month series: 10m downtrend -> 10m above SMA10 -> bearish piercing candle on month 25."""
    closes = [50.0] * 14 + [60.0, 72.0, 84.0, 96.0, 108.0, 118.0, 128.0, 136.0, 140.0, 142.0, 108.0]
    bars = []
    y, m = 2024, 1
    for idx, c in enumerate(closes):
        if idx == len(closes) - 1:
            o, h, l = 138.0, 140.0, 105.0
        else:
            o, h, l = c, c * 1.02, c * 0.98
        bars.append(Bar(symbol.code, '1M', datetime(y, m, 1, tzinfo=KST), o, h, l, c, vol, is_complete=True))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return bars


class MonthlySma10Tests(unittest.TestCase):
    def test_samsung_2506_piercing_up_and_dna_gates(self):
        bars = make_samsung_2506_bars(KR)
        cfg = {'band': 0.03, 'min_prior_months': 6, 'financial_filter_krx': True}
        ev, reason = rule.evaluate(KR, bars, cfg, financial_fetcher=lambda _: GOOD_FIN)
        self.assertEqual(reason, 'QUALIFIED')
        self.assertIsNotNone(ev)
        self.assertEqual(ev.stage, rule.STAGE_UP)
        self.assertGreaterEqual(ev.evidence['prior_months'], 6)
        self.assertGreaterEqual(ev.evidence['body_pct'], 0.04)

        # Weak upper-wick doji (small body ratio) rejected
        doji_bars = bars[:-1] + [Bar(KR.code, '1M', bars[-1].timestamp, 59.5, 68.0, 56.0, 60.0, 1e9, is_complete=True)]
        ev_d, r_d = rule.evaluate(KR, doji_bars, cfg, financial_fetcher=lambda _: GOOD_FIN)
        self.assertIsNone(ev_d)
        self.assertEqual(r_d, 'NO_PIERCE_BREAKOUT')

        # Low PBR trap fails KRX financial DNA gate
        ev2, r2 = rule.evaluate(KR, bars, cfg, financial_fetcher=lambda _: dict(GOOD_FIN, pbr=0.65))
        self.assertIsNone(ev2)
        self.assertEqual(r2, 'LOW_PBR_TRAP')

        # Unprofitable company fails
        ev3, r3 = rule.evaluate(KR, bars, cfg, financial_fetcher=lambda _: dict(GOOD_FIN, opm=-2.0))
        self.assertIsNone(ev3)
        self.assertEqual(r3, 'NOT_PROFITABLE')

    def test_samsung_2610_piercing_down_and_short_whipsaw_rejected(self):
        bars_dn = make_samsung_2610_down_bars(US)
        ev_dn, r_dn = rule.evaluate(US, bars_dn, {'min_prior_months': 6})
        self.assertEqual(r_dn, 'QUALIFIED')
        self.assertEqual(ev_dn.stage, rule.STAGE_DOWN)
        self.assertGreaterEqual(ev_dn.evidence['prior_months'], 6)

        # Whipsaw (only 2 months below SMA10 before breakout) rejected
        whipsaw = make_samsung_2506_bars(US, vol=2_000_000.0)
        whipsaw[-4] = Bar(US.code, '1M', whipsaw[-4].timestamp, 70.0, 72.0, 68.0, 70.0, 2e6, is_complete=True)
        ev_w, r_w = rule.evaluate(US, whipsaw, {'min_prior_months': 6})
        self.assertIsNone(ev_w)
        self.assertEqual(r_w, 'NO_PIERCE_BREAKOUT')

    def test_scan_monthly_sma10_ignores_unfinished_current_month(self):
        bars = make_samsung_2506_bars(US, vol=2_000_000.0, start_year=2024, start_month=11)
        last = bars[-1]
        next_m = last.timestamp.month + 1 if last.timestamp.month < 12 else 1
        next_y = last.timestamp.year + (1 if last.timestamp.month == 12 else 0)
        unfinished = Bar(US.code, '1M', datetime(next_y, next_m, 1, tzinfo=KST), 50, 52, 48, 50, 2_000_000, is_complete=False)
        provider = SimpleNamespace(monthly_bars=Mock(return_value=bars + [unfinished]))
        now = datetime(next_y, next_m, 15, 10, 0, tzinfo=KST)
        cfg = {'monthly_sma10': {'enabled': True}}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            store = Store(Path(tmp) / 'test.sqlite')
            try:
                events = scan_monthly_sma10_symbol(US, provider, store, cfg, now)
                self.assertEqual([e.stage for e in events], [rule.STAGE_UP])
            finally:
                store.close()

    def test_rendering_shows_pierce_candle_dna_and_valid_telegram_html(self):
        ev_up, _ = rule.evaluate(KR, make_samsung_2506_bars(KR), {'band': 0.03}, financial_fetcher=lambda _: GOOD_FIN)
        ev_dn, _ = rule.evaluate(US, make_samsung_2610_down_bars(US), {'band': 0.03})

        pages = render_candidate_batch('KRX', '2026-12', [ev_up, ev_dn], 100, 100)
        self.assertEqual(len(pages), 1)
        self.assertIn('🟢 월마감 추천', pages[0])
        self.assertIn('🔴 월마감 경고', pages[0])
        self.assertIn('삼성전자 (005930)', pages[0])
        self.assertNotIn('시총', pages[0])
        self.assertNotIn('SMA10', pages[0])
        for text in (pages[0], render_telegram(ev_up), render_telegram(ev_dn)):
            self.assertIn('월마감', text)
            stripped = re.sub(r'</?(?:b|a(?:\s+href="[^"]*")?)>', '', text)
            self.assertNotIn('<', stripped)
            self.assertNotIn('>', stripped)

    def test_cli_registers_only_monthly_sma10_jobs_when_enabled(self):
        from stock_scanner.cli import command_run
        cfg = {
            'daily_recovery': {'enabled': False},
            'major_daily': {'enabled': False},
            'monthly_sma10': {'enabled': True},
            'scanner_us': {'enabled': True},
        }
        resource = SimpleNamespace(close=Mock())
        with patch('stock_scanner.cli.make_scan_once', return_value=(Mock(), resource, resource)), \
             patch('stock_scanner.cli.run_daily_jobs') as run, redirect_stdout(io.StringIO()):
            self.assertEqual(command_run(SimpleNamespace(market='all', timeframe='daily', once=False), Path('.'), cfg), 0)
        jobs = run.call_args.args[0]
        self.assertEqual([j.name for j in jobs], ['KRX_MONTHLY_SMA10', 'US_MONTHLY_SMA10'])
        self.assertTrue(all(j.cadence == 'monthly' for j in jobs))

    def test_yahoo_monthly_utc_midnight_does_not_roll_into_prior_month(self):
        ts_nov = int(datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc).timestamp())
        ts_dec = int(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc).timestamp())
        payload = json.dumps({
            'chart': {'result': [{
                'timestamp': [ts_nov, ts_dec],
                'indicators': {'quote': [{'open': [100, 110], 'high': [115, 120],
                                          'low': [95, 105], 'close': [110, 118], 'volume': [1000, 1200]}]},
            }]}
        }).encode()
        prov = YahooProvider(now_fn=lambda: datetime(2026, 12, 15, 10, 0, tzinfo=ET_ZONE))
        with patch.object(prov, '_get', return_value=payload):
            bars = prov.monthly_bars(US, count=12)
        self.assertEqual([(b.timestamp.year, b.timestamp.month, b.is_complete) for b in bars],
                         [(2026, 11, True), (2026, 12, False)])

    def test_security_and_bool_param_guards(self):
        self.assertIsNone(rule.fetch_krx_financials('../evil'))
        _, rsn = rule.evaluate(KR, make_samsung_2506_bars(KR), {'band': True})
        self.assertEqual(rsn, 'INVALID_PARAMETERS')


if __name__ == '__main__':
    unittest.main()
