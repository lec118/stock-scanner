from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch, Mock

from stock_scanner.data.closed_hourly import (KST, expected_session, full_hour_starts,
                                            market_zone, naver_hourly, yahoo_hourly, session_bounds)
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.models import Bar, Symbol
from stock_scanner.strategies import daily_recovery as rule
from stock_scanner.scanner import scan_symbol
from stock_scanner.storage import Store
from stock_scanner.signals import render_telegram

KR = Symbol('123456', '테스트<&>', 'KOSDAQ')
US = Symbol('TEST.O', 'Test', 'NASDAQ')
DAY = date(2026, 11, 10)


def daily(symbol=KR):
    days=[]; d=DAY
    while len(days)<220:
        if d.weekday()<5:days.append(d)
        d-=timedelta(days=1)
    rows=[]
    for i, d in enumerate(reversed(days)):
        c=100+i*.02
        rows.append(Bar(symbol.code,'1d',datetime.combine(d,datetime.min.time(),market_zone(symbol)),
                        c,c+1,c-1,c,1_000_000))
    rows[-8]=replace(rows[-8],open=102,high=105,low=100,close=102)
    rows[-1]=replace(rows[-1],open=101,high=104,low=99,close=103)
    return rows


def hourly(symbol=KR, data=None, rising=True):
    data=data or daily(symbol)
    stamps=[s for d in data[-12:] for s in full_hour_starts(symbol,d.timestamp.date())]
    return [Bar(symbol.code,'60m',s,103+(i-len(stamps)+1)*(.001 if rising else -.001),
                104,99,103+(i-len(stamps)+1)*(.001 if rising else -.001),1000)
            for i,s in enumerate(stamps)]


def now(symbol=KR):
    return session_bounds(symbol,DAY)[1]+timedelta(minutes=20)


class DailyRecoveryTests(unittest.TestCase):
    def test_level_is_inside_lower_wick_for_krx_and_us_not_body(self):
        for symbol in (KR,US):
            for opening,close in ((101,103),(103,101),(101,101)):
                rows=daily(symbol); rows[-1]=replace(rows[-1],open=opening,close=close)
                self.assertIn(rule.RECOVERY,[r.stage for r in rule.structures(symbol,rows,{})[0]])
            for opening in (99.5,100):
                rows=daily(symbol); rows[-1]=replace(rows[-1],open=opening)
                self.assertEqual(rule.structures(symbol,rows,{})[1][rule.RECOVERY],
                                 'NO_SWING_WICK_SWEEP')

    def test_trading_bars_not_calendar_days_and_confirmed_anchor(self):
        rows=daily()
        found,reasons=rule.structures(KR,rows,{})
        event=next(r for r in found if r.stage==rule.RECOVERY)
        self.assertEqual(event.evidence['support'],100)
        self.assertEqual(event.evidence['support_date'],rows[-8].timestamp.date().isoformat())
        self.assertEqual(reasons[rule.RECOVERY],'QUALIFIED')
        self.assertEqual(event.evidence['lookback_bars'],24)
        self.assertEqual(event.evidence['window_end'],rows[-5].timestamp.date().isoformat())
        self.assertEqual(event.evidence['window_start'],rows[-25].timestamp.date().isoformat())
        self.assertLess(event.evidence['signal_low'],event.evidence['support'])

    def test_recent_sweep_consumes_old_level(self):
        rows=daily();rows[-2]=replace(rows[-2],low=99.5)
        self.assertNotIn(rule.RECOVERY,[x.stage for x in rule.structures(KR,rows,{})[0]])

    def test_recent_deeper_low_cannot_be_ignored_miko_shape(self):
        for symbol in (KR,US):
            rows=daily(symbol)
            rows=[replace(r,open=r.open*200,high=r.high*200,low=r.low*200,close=r.close*200) for r in rows]
            rows[-8]=replace(rows[-8],low=19400)
            rows[-3]=replace(rows[-3],low=17500)
            rows[-1]=replace(rows[-1],open=20150,high=20400,low=19320,close=19570)
            found,reasons=rule.structures(symbol,rows,{})
            self.assertEqual(reasons[rule.RECOVERY],'NO_INTACT_SWING')
            self.assertNotIn(rule.RECOVERY,[r.stage for r in found])

    def test_strict_recovery_boundaries_no_stack_required(self):
        rows=daily(); rows[-1]=replace(rows[-1],close=101)
        found,_=rule.structures(KR,rows,{})
        self.assertTrue(any(r.stage==rule.RECOVERY for r in found))
        self.assertLess(rows[-1].close,sum(r.close for r in rows[-200:])/200)
        for change in ({'low':100}, {'open':100,'close':100}):
            r=daily();r[-1]=replace(r[-1],**change)
            self.assertNotIn(rule.RECOVERY,[x.stage for x in rule.structures(KR,r,{})[0]])

    def test_flat_or_falling_sma200_rejected(self):
        for c in (103,104):
            rows=daily();rows[-201]=replace(rows[-201],open=c,high=c+1,low=c-1,close=c)
            self.assertEqual(rule.structures(KR,rows,{})[1][rule.RECOVERY],'SMA200_NOT_RISING')

    def test_unfinished_stale_duplicate_and_nan_daily_rejected(self):
        r=daily(); good=rule.closed_daily(KR,r,DAY,now())
        self.assertEqual(good,r)
        for bad in (r[:-1],r+[r[-1]],r[-200:],r[:-1]+[replace(r[-1],close=float('nan'))],
                    r[:-1]+[replace(r[-1],is_complete=False)]):
            with self.assertRaises(DataUnavailable):rule.closed_daily(KR,bad,DAY,now())
        with self.assertRaises(DataUnavailable):rule.closed_daily(KR,r,DAY,now()-timedelta(minutes=21))
        future=replace(r[-1],timestamp=r[-1].timestamp+timedelta(days=1),close=999,high=1000)
        self.assertEqual(rule.closed_daily(KR,r+[future],DAY,now()),r)

    def bounce(self,symbol=US):
        r=daily(symbol)
        r[-3]=replace(r[-3],open=104,high=105,low=102,close=104)
        r[-2]=replace(r[-2],open=104,high=105,low=103,close=103.1)
        r[-1]=replace(r[-1],open=103.1,high=105,low=103,close=104.5)
        return r

    def test_bounce_requires_real_bearish_body_engulf_and_close_above_200(self):
        r=self.bounce()
        self.assertIn(rule.BOUNCE,[x.stage for x in rule.structures(US,r,{})[0]])
        for change in ({'open':103.11}, {'close':103.99}, {'open':105,'close':104.5}):
            b=r[:-1]+[replace(r[-1],**change)]
            self.assertNotIn(rule.BOUNCE,[x.stage for x in rule.structures(US,b,{})[0]])

    def test_touch_expires_after_three_bars_and_near_is_configurable(self):
        r=self.bounce();r[-3]=replace(r[-3],low=103.1)
        # SMA200 approximately 102.4: no contact when proximity disabled.
        self.assertEqual(rule.structures(US,r,{'near_sma200_fraction':0})[1][rule.BOUNCE],'NO_SMA200_TOUCH')
        r[-4]=replace(r[-4],low=101)
        self.assertEqual(rule.structures(US,r,{'near_sma200_fraction':0})[1][rule.BOUNCE],'NO_SMA200_TOUCH')

    def test_us_tick_unknown_is_strict_krx_reuses_tick_ladder(self):
        r=self.bounce(KR);r[-1]=replace(r[-1],open=103.5)
        self.assertIn(rule.BOUNCE,[x.stage for x in rule.structures(KR,r,{})[0]])
        r=self.bounce();r[-1]=replace(r[-1],open=103.11)
        self.assertNotIn(rule.BOUNCE,[x.stage for x in rule.structures(US,r,{})[0]])
        self.assertIn(rule.BOUNCE,[x.stage for x in rule.structures(US,r,{'us_tick_size':.01})[0]])


class HourlyConfirmationTests(unittest.TestCase):
    def test_krx_and_us_last_full_hour_excludes_closing_partial(self):
        for symbol in (KR,US):
            rows=hourly(symbol); data=daily(symbol)
            result=rule.hourly_confirmation(symbol,rows,data)
            self.assertTrue(result['qualified'])
            last=datetime.fromisoformat(result['bar_start'])
            self.assertEqual((last.hour,last.minute),(14,30) if symbol==US else (14,0))
            partial=replace(rows[-1],timestamp=last+timedelta(hours=1),close=1,low=1,is_short_session_bar=True)
            self.assertEqual(result,rule.hourly_confirmation(symbol,rows+[partial],data))

    def test_flat_below_missing_and_duplicate_hourly_rejected(self):
        data=daily();rows=hourly()
        self.assertFalse(rule.hourly_confirmation(KR,hourly(rising=False),data)['qualified'])
        flat=[replace(r,open=103,close=103) for r in rows]
        self.assertFalse(rule.hourly_confirmation(KR,flat,data)['qualified'])
        for bad in (rows[:-1],rows[-29:],rows[:50]+rows[51:],rows+[rows[-1]],
                    rows[:-1]+[replace(rows[-1],close=float('nan'))]):
            with self.assertRaises(DataUnavailable):rule.hourly_confirmation(KR,bad,data)

    def test_hourly_sma20_must_be_strictly_rising_even_when_close_above_ema9(self):
        data=daily()
        # Last close bounces above EMA9, but the bar 20 hours ago was higher (falling SMA20) or equal (flat SMA20).
        for old_close in (103.5, 102.5):
            rows=hourly()
            rows=[replace(r,open=102.0,close=102.0,high=104.0,low=99.0) for r in rows]
            rows[-21]=replace(rows[-21],open=old_close,close=old_close)
            rows[-1]=replace(rows[-1],open=102.0,close=102.5)
            res=rule.hourly_confirmation(KR,rows,data)
            self.assertGreater(res['close'],res['ema9'])
            self.assertFalse(res['qualified'])
            self.assertEqual(res['reason'],'SMA20_NOT_RISING')
        # Strictly above the close 20 hours ago passes.
        rows=[replace(r,open=102.0,close=102.0,high=104.0,low=99.0) for r in hourly()]
        rows[-1]=replace(rows[-1],open=102.0,close=102.5)
        res=rule.hourly_confirmation(KR,rows,data)
        self.assertTrue(res['qualified'])
        self.assertEqual(res['reason'],'QUALIFIED')
        self.assertGreater(res['sma20_slope'],0)

    def test_zero_hourly_volume_does_not_change_price_only_ema_gate(self):
        rows = hourly()
        self.assertEqual(rule.hourly_confirmation(KR, rows, daily()),
                         rule.hourly_confirmation(KR, [replace(r, volume=0) for r in rows], daily()))

    def test_next_day_hour_never_revives_failed_filter(self):
        rows=hourly(rising=False)
        future=replace(rows[-1],timestamp=rows[-1].timestamp+timedelta(days=1),open=110,high=111,low=109,close=110)
        self.assertFalse(rule.hourly_confirmation(KR,rows+[future],daily())['qualified'])

    def test_wrong_vendor_price_scale_rejected(self):
        rows=hourly();rows[-1]=replace(rows[-1],high=1000)
        with self.assertRaisesRegex(DataUnavailable,'PRICE_MISMATCH'):
            rule.hourly_confirmation(KR,rows,daily())

    def test_dst_and_weekend_session_selection(self):
        summer=Symbol('A.O','A','NASDAQ')
        self.assertEqual(session_bounds(summer,date(2026,7,1))[0].utcoffset(),timedelta(hours=-4))
        self.assertEqual(session_bounds(summer,date(2026,11,10))[0].utcoffset(),timedelta(hours=-5))
        monday=datetime(2026,11,9,10,tzinfo=KST)
        self.assertEqual(expected_session(KR,monday),date(2026,11,6))


class ProviderTests(unittest.TestCase):
    def test_naver_parses_start_labels_without_inventing_history(self):
        raw=[dict(localDateTime=f'20261110{h:02d}0000',openPrice=100,highPrice=102,lowPrice=99,
                  currentPrice=101,accumulatedTradingVolume=1000) for h in range(9,16)]
        provider=SimpleNamespace(_get=Mock(return_value=json.dumps(raw).encode()))
        rows=naver_hourly(provider,KR,DAY)
        self.assertEqual(len(rows),6)
        self.assertEqual(rows[-1].timestamp.hour,14)
        self.assertIn('endDateTime',provider._get.call_args.args[1])

    def test_yahoo_excludes_premarket_partial_and_future(self):
        stamps=[session_bounds(US,DAY)[0]+timedelta(hours=h) for h in range(-1,8)]
        data={'chart':{'result':[{'meta':{'exchangeTimezoneName':'America/New_York'},
            'timestamp':[int(s.timestamp()) for s in stamps],
            'indicators':{'quote':[dict(open=[100]*9,high=[102]*9,low=[99]*9,close=[101]*9,volume=[100]*9)]}}]}}
        provider=SimpleNamespace(CHART_URL='https://example.test/{ticker}',_get=Mock(return_value=json.dumps(data).encode()))
        rows=yahoo_hourly(provider,US,DAY)
        self.assertEqual(len(rows),6)
        self.assertEqual(rows[-1].timestamp.hour,14)
        self.assertEqual(provider._get.call_args.args[1]['includePrePost'],'false')


class PipelineTests(unittest.TestCase):
    def test_signal_and_batch_show_anchor_trading_day_not_signal_day(self):
        from stock_scanner.signals import render_candidate_batch
        events,_=rule.structures(KR,daily(),{})
        event=next(e for e in events if e.stage==rule.RECOVERY)
        event.evidence['hourly']=rule.hourly_confirmation(KR,hourly(),daily())
        anchor=daily()[-8].timestamp.date().isoformat()
        for text in (render_telegram(event),render_candidate_batch('KRX','2026-11-11',[event],1,1)[0]):
            self.assertIn('스윕 저점 '+anchor,text)
            self.assertNotIn('24거래일 최저가',text)
        self.assertNotIn('anchor_ms',event.evidence['liquidity_level'])

    def test_data_and_delivery_retry_cache_and_restart_deduplication(self):
        from stock_scanner.cli import make_scan_once
        provider = SimpleNamespace(daily_bars=Mock(return_value=daily()),
            hourly_bars=Mock(side_effect=[DataUnavailable('retry'), hourly(), hourly()]))
        sender = Mock()
        sender.send.side_effect = [SimpleNamespace(ok=False, detail='temporary failure'),
                                   SimpleNamespace(ok=True, detail='sent')]
        cfg = {'scanner': {'symbols_file': 'symbols.csv', 'database': 'state.sqlite'},
               'daily_recovery': {'enabled': True},
               'telegram': {'enabled': True, 'candidate_alerts': True, 'heartbeat_enabled': False}}
        with tempfile.TemporaryDirectory() as folder, redirect_stdout(io.StringIO()), \
             patch('stock_scanner.cli.provider_from', return_value=provider), \
             patch('stock_scanner.cli.load_symbols', return_value=[KR]), \
             patch('stock_scanner.cli.datetime') as clock, \
             patch('stock_scanner.cli.env', return_value='test-not-a-credential'), \
             patch('stock_scanner.cli.TelegramSender', return_value=sender), \
             patch('stock_scanner.tracker.PerformanceTracker') as tracking:
            root = Path(folder)
            (root/'symbols.csv').touch()
            clock.now.return_value = now()
            run, store, tracker = make_scan_once(root, cfg)
            try:
                self.assertFalse(run())  # unavailable hourly data is not cached
                sender.send.assert_not_called()
                self.assertFalse(run())  # first delivery failed
                self.assertTrue(run())   # retry delivery using same closed data
                cfg['telegram']['heartbeat_enabled'] = True
                self.assertTrue(run())   # do not send again
                self.assertEqual(provider.hourly_bars.call_count, 2)
                self.assertEqual(sender.send.call_count, 2)
                tracking.return_value.record_recommendation.assert_not_called()
            finally:
                store.close(); tracker.close()
            restarted, store, tracker = make_scan_once(root, cfg)
            try:
                self.assertTrue(restarted())
                self.assertEqual(sender.send.call_count, 2)  # persisted identity
            finally:
                store.close(); tracker.close()

    def test_profile_bypasses_old_filters_and_records_only_confirmed_events(self):
        p=SimpleNamespace(daily_bars=Mock(return_value=daily()),hourly_bars=Mock(return_value=hourly()))
        cfg={'daily_recovery':{'enabled':True},'daily_medium_swing':{'enabled':True},'scanner':{'daily_only':True}}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
             patch('stock_scanner.scanner.daily_medium_swing.evaluate',side_effect=AssertionError('retired')):
            store=Store(Path(tmp)/'test.sqlite')
            try:
                events=scan_symbol(KR,p,store,cfg,DAY,now=now())
                self.assertEqual([e.stage for e in events],[rule.RECOVERY])
                text=render_telegram(events[0])
                self.assertIn('↗️ 회복 · 일봉',text)
                self.assertIn('확정 1시간 종가 > EMA9 ✅',text)
                self.assertIn('&lt;&amp;&gt;',text)
                self.assertNotIn('175분',text);self.assertNotIn('익절',text)
                self.assertIsNone(events[0].trigger);self.assertIsNone(events[0].invalidation)
                self.assertEqual(scan_symbol(KR,p,store,cfg,DAY,now=now())[0].identity(),events[0].identity())
                p.hourly_bars.return_value=hourly(rising=False)
                self.assertEqual(scan_symbol(KR,p,store,cfg,DAY,now=now()),[])
                p.hourly_bars.side_effect=DataUnavailable('unavailable')
                with self.assertRaises(DataUnavailable):scan_symbol(KR,p,store,cfg,DAY,now=now())
            finally:store.close()

    def test_no_pattern_means_no_hourly_request(self):
        r=daily();r[-1]=replace(r[-1],low=101)
        p=SimpleNamespace(daily_bars=Mock(return_value=r),hourly_bars=Mock(side_effect=AssertionError('unnecessary')))
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            store=Store(Path(tmp)/'test.sqlite')
            try:self.assertEqual(scan_symbol(KR,p,store,{'daily_recovery':{'enabled':True}},DAY,now=now()),[])
            finally:store.close()

    def test_only_daily_jobs_even_when_stale_old_flags_enabled(self):
        from stock_scanner.cli import command_run
        cfg={'daily_recovery':{'enabled':True},'scanner':{'vdu_only':True},
             'scanner_us':{'enabled':True},'morning_briefing':{'enabled':True}}
        resource=SimpleNamespace(close=Mock())
        with patch('stock_scanner.cli.make_scan_once',return_value=(Mock(),resource,resource)), \
             patch('stock_scanner.cli.make_morning_briefing_once',side_effect=AssertionError('retired')), \
             patch('stock_scanner.cli.run_daily_jobs') as run, redirect_stdout(io.StringIO()):
            self.assertEqual(command_run(SimpleNamespace(market='all',timeframe='daily',once=False),Path('.'),cfg),0)
        self.assertEqual([j.name for j in run.call_args.args[0]],['KRX_DAILY','US_DAILY'])


if __name__=='__main__':unittest.main()
