from datetime import date, datetime, timezone
from contextlib import redirect_stdout
import io
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from stock_scanner.data.closed_hourly import KST
from stock_scanner.models import Bar, Symbol
from stock_scanner.scanner import scan_monthly_sma10_symbol
from stock_scanner.signals import render_candidate_batch, render_telegram
from stock_scanner.storage import Store
from stock_scanner.strategies import monthly_sma10 as rule

KR = Symbol('005930', '삼성전자', 'KOSPI')
US = Symbol('NVDA.O', 'NVIDIA', 'NASDAQ')

GOOD_FIN = dict(mcap_eok=12000.0, opm=12.5, rev_growth=25.0, pbr=2.1, frg=18.0)


def make_monthly(symbol, closes, *, vol=1_000_000.0, start_year=2021, start_month=1):
    bars = []
    y, m = start_year, start_month
    for c in closes:
        bars.append(
            Bar(
                symbol.code, '1M', datetime(y, m, 1, tzinfo=KST),
                c, c * 1.05, c * 0.95, c, vol, is_complete=True,
            )
        )
        m += 1
        if m > 12:
            m = 1
            y += 1
    return bars


def pf5_up_closes():
    """60+ month synthetic series with 3 strong winning cycles (PF >> 5) ending in a fresh UP breakout."""
    c = [100.0] * 12
    # Cycle 1: enter ~115, rally to 260, exit ~200 (+74%)
    c += [115.0, 140.0, 175.0, 215.0, 260.0, 250.0, 240.0, 200.0, 180.0, 180.0]
    # Cycle 2: enter ~220, rally to 460, exit ~360 (+64%)
    c += [220.0, 270.0, 330.0, 400.0, 460.0, 440.0, 420.0, 360.0, 330.0, 330.0]
    # Cycle 3: enter ~400, rally to 820, exit ~650 (+62%)
    c += [400.0, 490.0, 600.0, 720.0, 820.0, 780.0, 750.0, 650.0, 600.0, 600.0]
    # Fresh UP breakout above SMA10 * 1.03 on the last completed month
    c += [600.0, 600.0, 780.0]
    return c


class MonthlySma10Tests(unittest.TestCase):
    def test_up_transition_requires_pf5_liquidity_and_krx_financials(self):
        bars = make_monthly(KR, pf5_up_closes(), vol=1_000_000_000.0)
        cfg = {'min_pf': 5.0, 'min_trades': 3, 'band': 0.03, 'financial_filter_krx': True}
        ev, reason = rule.evaluate(KR, bars, cfg, financial_fetcher=lambda _: GOOD_FIN)
        self.assertEqual(reason, 'QUALIFIED')
        self.assertIsNotNone(ev)
        self.assertEqual(ev.stage, rule.STAGE_UP)
        self.assertGreaterEqual(ev.evidence['hist_pf'], 5.0)
        self.assertGreaterEqual(ev.evidence['hist_trades'], 3)

        # Low PBR trap fails KRX financial gate
        bad_fin = dict(GOOD_FIN, pbr=0.65)
        ev2, r2 = rule.evaluate(KR, bars, cfg, financial_fetcher=lambda _: bad_fin)
        self.assertIsNone(ev2)
        self.assertEqual(r2, 'LOW_PBR_TRAP')

        # Unprofitable company fails
        ev3, r3 = rule.evaluate(KR, bars, cfg, financial_fetcher=lambda _: dict(GOOD_FIN, opm=-2.0))
        self.assertIsNone(ev3)
        self.assertEqual(r3, 'NOT_PROFITABLE')

        # Low liquidity fails
        thin = make_monthly(KR, pf5_up_closes(), vol=100.0)
        ev4, r4 = rule.evaluate(KR, thin, cfg, financial_fetcher=lambda _: GOOD_FIN)
        self.assertIsNone(ev4)
        self.assertEqual(r4, 'LOW_MONTHLY_LIQUIDITY')

    def test_down_transition_and_no_transition_stay_clean(self):
        c = pf5_up_closes() + [820.0, 860.0]  # stays UP -> no transition
        bars = make_monthly(US, c, vol=2_000_000.0)
        ev, reason = rule.evaluate(US, bars, {'min_pf': 5.0, 'min_trades': 3})
        self.assertIsNone(ev)
        self.assertEqual(reason, 'NO_TRANSITION')

        # Now breaks below SMA10 * 0.97 -> STAGE_DOWN
        bars_dn = make_monthly(US, c + [650.0], vol=2_000_000.0)
        ev_dn, r_dn = rule.evaluate(US, bars_dn, {'min_pf': 5.0, 'min_trades': 3})
        self.assertEqual(r_dn, 'QUALIFIED')
        self.assertEqual(ev_dn.stage, rule.STAGE_DOWN)

    def test_scan_monthly_sma10_ignores_unfinished_current_month(self):
        bars = make_monthly(US, pf5_up_closes(), vol=2_000_000.0, start_year=2023, start_month=9)
        last = bars[-1]
        # Add an unfinished next month that would flip back down if not excluded
        next_m = last.timestamp.month + 1 if last.timestamp.month < 12 else 1
        next_y = last.timestamp.year + (1 if last.timestamp.month == 12 else 0)
        unfinished = Bar(US.code, '1M', datetime(next_y, next_m, 1, tzinfo=KST), 100, 105, 95, 100, 2_000_000, is_complete=False)
        provider = SimpleNamespace(monthly_bars=Mock(return_value=bars + [unfinished]))
        now = datetime(next_y, next_m, 15, 10, 0, tzinfo=KST)
        cfg = {'monthly_sma10': {'enabled': True, 'min_pf': 5.0, 'min_trades': 3}}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            store = Store(Path(tmp) / 'test.sqlite')
            try:
                events = scan_monthly_sma10_symbol(US, provider, store, cfg, now)
                self.assertEqual([e.stage for e in events], [rule.STAGE_UP])
            finally:
                store.close()

    def test_rendering_is_valid_telegram_html_with_no_bare_angle_brackets(self):
        bars_up = make_monthly(KR, pf5_up_closes(), vol=1_000_000_000.0)
        ev_up, _ = rule.evaluate(KR, bars_up, {'min_pf': 5.0, 'min_trades': 3}, financial_fetcher=lambda _: GOOD_FIN)
        bars_dn = make_monthly(US, pf5_up_closes() + [820.0, 860.0, 650.0], vol=2_000_000.0)
        ev_dn, _ = rule.evaluate(US, bars_dn, {'min_pf': 5.0, 'min_trades': 3})

        pages = render_candidate_batch('KRX', '2026-12', [ev_up, ev_dn], 100, 100)
        self.assertEqual(len(pages), 1)
        for text in (pages[0], render_telegram(ev_up), render_telegram(ev_dn)):
            self.assertIn('월봉 SMA10', text)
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
        import json
        from stock_scanner.data.yahoo import YahooProvider
        from stock_scanner.data.naver_us import ET_ZONE
        # 2026-11-01 00:00 UTC and 2026-12-01 00:00 UTC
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
        _, rsn = rule.evaluate(KR, make_monthly(KR, pf5_up_closes()), {'min_pf': True})
        self.assertEqual(rsn, 'INVALID_PARAMETERS')


if __name__ == '__main__':
    unittest.main()
