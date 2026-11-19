"""Compact report and durable failed-page retry, with no real Telegram IO."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from stock_scanner.models import Symbol
from stock_scanner.signals import render_candidate_batch
from stock_scanner.storage import Store
from stock_scanner.telegram import Delivery, send_batch


class BatchTests(unittest.TestCase):
    def test_malformed_report_pages_never_send_or_overwrite(self):
        import json
        with TemporaryDirectory() as folder:
            store=Store(Path(folder)/'state.sqlite')
            sender=Mock()
            try:
                for bad in ('text', {'page':'text'}, [], [None], ['   ']):
                    with self.assertRaises(ValueError):
                        send_batch(store,sender,'new',bad)
                    self.assertIsNone(store.get_alert_batch('new'))
                    with store.connection:
                        store.connection.execute('INSERT OR REPLACE INTO alert_batches VALUES (?,?)',
                                                 ('saved',json.dumps(bad)))
                    with self.assertRaises(ValueError):
                        send_batch(store,sender,'saved',['replacement'])
                sender.send.assert_not_called()
            finally:
                store.close()

    def rows(self,count):
        return [SimpleNamespace(symbol=Symbol(f'TEST{i}',f'종목{i}','NYSE'),
                                stage='DAILY_200_BOUNCE' if i%2 else 'DAILY_RECOVERY') for i in range(count)]

    def test_normal_list_is_one_message_with_liquidity_only(self):
        pages=render_candidate_batch('US','2026-11-11',self.rows(9),120,118)
        self.assertEqual(len(pages),1)
        self.assertIn('유동성',pages[0])
        self.assertNotIn('200반등',pages[0])  # hidden, like the crypto bot
        self.assertEqual(pages[0].count('<a href='),5)
        self.assertIn('일부 종목 데이터 미확인',pages[0])

    def test_large_list_splits_without_cutting_links_or_dropping_candidates(self):
        pages=render_candidate_batch('US','2026-11-11',self.rows(120),120,120)
        self.assertGreater(len(pages),1)
        self.assertEqual(sum(page.count('<a href=') for page in pages),60)
        for page in pages:
            self.assertLess(len(page.encode('utf-16-le'))//2,4096)
            self.assertEqual(page.count('<a href='),page.count('</a>'))

    def test_html_in_symbol_name_is_escaped(self):
        rows=[SimpleNamespace(symbol=Symbol('SAFE','<script>&','NYSE'),stage='DAILY_RECOVERY')]
        message=render_candidate_batch('US','2026-11-11',rows,1,1)[0]
        self.assertNotIn('<script>',message)
        self.assertIn('&lt;script&gt;&amp;',message)

    def test_empty_success_missing_data_and_disabled_alerts_are_distinct(self):
        self.assertIn('0건',render_candidate_batch('KRX','2026-11-11',[],10,10)[0])
        self.assertIn('검증 실패',render_candidate_batch('KRX','2026-11-11',[],10,0)[0])
        self.assertIn('비활성화',render_candidate_batch('KRX','2026-11-11',[],10,10,filtered=2)[0])

    def test_failed_page_retry_survives_restart_and_frozen_pages_cannot_change(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/'state.sqlite'
            sender=Mock()
            sender.send.side_effect=[Delivery(True,'ok'),Delivery(False,'timeout')]
            store=Store(path)
            try:
                result=send_batch(store,sender,'day',['first','second'])
                self.assertEqual(result['status'],'failed')
                self.assertFalse(store.alert_exists('day:PAGE:2'))
            finally:store.close()
            store=Store(path)
            sender=Mock();sender.send.return_value=Delivery(True,'ok')
            try:
                result=send_batch(store,sender,'day',['changed'])
                self.assertEqual(result['already_sent'],1)
                sender.send.assert_called_once_with('second')
                self.assertEqual(send_batch(store,sender,'day',['changed'])['status'],'already_sent')
                self.assertEqual(sender.send.call_count,1)
            finally:store.close()


if __name__=='__main__':unittest.main()
