"""Opening-session scheduling and no-candidate reporting; fully offline."""
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
import io
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from stock_scanner.cli import KST, command_run, make_scan_once
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.models import Symbol


class OpeningTests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack()
        self.addCleanup(self.stack.close)
        self.root=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        (self.root/'symbols.csv').touch()
        self.cfg={
            'scanner':{'symbols_file':'symbols.csv','database':'test.sqlite'},
            'scanner_us':{'enabled':True,'symbols_file':'symbols.csv'},
            'daily_recovery':{'enabled':True},
            'opening_alerts':{'enabled':True,'max_data_attempts':3},
            'telegram':{'enabled':True,'heartbeat_enabled':True,'candidate_alerts':True},
        }
        self.symbol=Symbol('TEST','Test','KOSPI')
        self.sender=Mock()
        self.sender.send.return_value=SimpleNamespace(ok=True,detail='ok')
        self.clock=self.stack.enter_context(patch('stock_scanner.cli.datetime'))
        self.clock.now.return_value=datetime(2026,11,11,9,0,tzinfo=KST)
        self.stack.enter_context(patch('stock_scanner.cli.load_symbols',return_value=[self.symbol]))
        self.stack.enter_context(patch('stock_scanner.cli.provider_from',return_value=Mock()))
        self.stack.enter_context(patch('stock_scanner.cli.us_provider_from',return_value=Mock()))
        self.stack.enter_context(patch('stock_scanner.cli.env',return_value='test-only'))
        self.stack.enter_context(patch('stock_scanner.cli.TelegramSender',return_value=self.sender))
        self.stack.enter_context(patch('stock_scanner.tracker.PerformanceTracker'))
        self.evaluate=self.stack.enter_context(patch('stock_scanner.cli.scan_symbol',return_value=[]))
        self.output=io.StringIO()
        self.stack.enter_context(redirect_stdout(self.output))

    def runner(self,market='krx'):
        run,store,tracker=make_scan_once(self.root,self.cfg,market)
        self.stack.callback(store.close)
        self.stack.callback(tracker.close)
        return run

    def test_zero_candidates_sends_once_including_restart(self):
        run=self.runner()
        self.assertTrue(run());self.assertTrue(run())
        self.assertTrue(self.runner()())
        self.assertEqual(self.sender.send.call_count,1)
        message=self.sender.send.call_args.args[0]
        self.assertIn('조건 부합 종목 0건',message)
        self.assertIn('전 거래일 확정봉 기준',message)

    def test_old_policy_batch_is_not_replayed_after_rule_correction(self):
        from stock_scanner.storage import Store
        store=Store(self.root/'test.sqlite')
        try:
            store.prepare_alert_batch('OPENING_BATCH_V1:KRX:2026-11-11',['STALE_CANDIDATE'])
        finally:
            store.close()
        self.assertTrue(self.runner()())
        self.assertTrue(self.runner()())
        self.assertEqual(self.sender.send.call_count,1)
        self.assertNotIn('STALE_CANDIDATE',self.sender.send.call_args.args[0])

    def test_failed_summary_is_retried_not_marked_sent(self):
        self.sender.send.side_effect=[SimpleNamespace(ok=False,detail='timeout'),
                                      SimpleNamespace(ok=True,detail='ok')]
        run=self.runner()
        self.assertFalse(run());self.assertTrue(run());self.assertTrue(run())
        self.assertEqual(self.sender.send.call_count,2)

    def test_missing_data_retries_bounded_and_never_calls_it_no_candidate(self):
        self.evaluate.side_effect=DataUnavailable('INVALID_OR_SHORT_DAILY_DATA')
        run=self.runner()
        self.assertFalse(run());self.sender.send.assert_not_called()
        self.assertFalse(run());self.sender.send.assert_not_called()
        self.assertTrue(run())
        self.assertEqual(self.evaluate.call_count,3)
        self.assertEqual(self.sender.send.call_count,1)
        self.assertIn('시세 데이터 수집·검증 실패',self.sender.send.call_args.args[0])
        self.assertIn('"data_retry_exhausted": true',self.output.getvalue())

    def test_data_recovery_sends_only_final_summary(self):
        self.evaluate.side_effect=[DataUnavailable('temporary'),[]]
        run=self.runner()
        self.assertFalse(run());self.sender.send.assert_not_called()
        self.assertTrue(run());self.assertTrue(run())
        self.assertEqual(self.sender.send.call_count,1)
        self.assertIn('조건 부합 종목 0건',self.sender.send.call_args.args[0])

    def test_us_report_identity_survives_kst_midnight(self):
        self.clock.now.return_value=datetime(2026,11,11,23,30,tzinfo=KST)
        run=self.runner('us');self.assertTrue(run())
        self.clock.now.return_value=datetime(2026,11,12,0,30,tzinfo=KST)
        self.assertTrue(run())
        self.assertEqual(self.sender.send.call_count,1)

    def test_existing_candidate_still_gets_opening_summary_without_resending(self):
        result=SimpleNamespace(stage='DAILY_RECOVERY',identity=lambda:'fixture:recovery',symbol=self.symbol)
        self.evaluate.return_value=[result]
        with patch('stock_scanner.cli.render_telegram',return_value='candidate'):
            run=self.runner()
            self.assertTrue(run());self.assertTrue(run())
            self.assertTrue(self.runner()())
        self.assertEqual(self.sender.send.call_count,1)  # one bundled report only
        message=self.sender.send.call_args.args[0]
        self.assertIn('회복 · 1건',message)
        self.assertIn('Test (TEST)',message)
        self.assertIn('"already_sent": 1',self.output.getvalue())

    def test_many_candidates_wait_for_scan_completion_and_send_together(self):
        candidates=[SimpleNamespace(stage='DAILY_RECOVERY',symbol=Symbol(str(i),'종목'+str(i),'KOSPI'),
                                    identity=lambda i=i:'fixture:'+str(i)) for i in range(9)]
        self.evaluate.return_value=candidates
        with patch('stock_scanner.cli.render_telegram',side_effect=AssertionError('No individual sends')):
            self.assertTrue(self.runner()())
        self.sender.send.assert_called_once()
        message=self.sender.send.call_args.args[0]
        for i in range(9):self.assertIn('종목'+str(i),message)

    def test_open_uses_previous_complete_session_in_both_markets(self):
        from stock_scanner.data.closed_hourly import expected_session
        from datetime import date
        self.assertEqual(expected_session(self.symbol,datetime(2026,11,9,9,0,tzinfo=KST)),date(2026,11,6))
        us=Symbol('TEST','Test','NYSE')
        self.assertEqual(expected_session(us,datetime(2026,11,9,23,30,tzinfo=KST)),date(2026,11,6))

    def test_partial_data_is_not_reported_as_complete_empty_scan(self):
        from stock_scanner.signals import render_summary
        message=render_summary('US',120,118,0,timeframe='daily-recovery')
        self.assertIn('전체 판단은 미완료',message)

    def test_opening_jobs_override_old_close_times(self):
        resource=SimpleNamespace(close=Mock())
        with patch('stock_scanner.cli.make_scan_once',return_value=(Mock(),resource,resource)), \
             patch('stock_scanner.cli.run_daily_jobs') as start:
            self.assertEqual(command_run(SimpleNamespace(market='all',timeframe='daily',once=False),
                                         self.root,self.cfg),0)
        kr,us=start.call_args.args[0]
        self.assertEqual((kr.hour,kr.minute,kr.timezone_name),(9,0,'Asia/Seoul'))
        self.assertEqual((us.hour,us.minute,us.timezone_name),(9,30,'America/New_York'))
        self.assertEqual(us.weekdays,frozenset(range(5)))


if __name__=='__main__':unittest.main()
