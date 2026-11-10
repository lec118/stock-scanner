import tempfile
import json
import unittest
from pathlib import Path
from unittest.mock import patch, Mock, MagicMock

from stock_scanner.storage import Store
from stock_scanner.telegram import TelegramSender, Delivery, send_once


class StateTests(unittest.TestCase):
    def test_duplicate_alert_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state.sqlite")
            self.assertFalse(store.alert_exists("x"))
            store.record_alert("x", "stdout")
            self.assertTrue(store.alert_exists("x"))
            store.close()

    def test_failed_alert_can_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "state.sqlite")
            store.record_alert("x", "failed", "temporary")
            self.assertFalse(store.alert_exists("x"))
            store.record_alert("x", "sent", "ok")
            self.assertTrue(store.alert_exists("x"))
            store.close()

    def test_telegram_is_send_only(self):
        sender = TelegramSender("secret", "123")
        self.assertTrue(sender.endpoint.endswith("/sendMessage"))
        self.assertNotIn("getUpdates", sender.endpoint)

    def test_telegram_error_redacts_token(self):
        sender = TelegramSender("top-secret-token", "123")
        with patch(
            "stock_scanner.telegram.urllib.request.urlopen",
            side_effect=RuntimeError("failed top-secret-token"),
        ):
            delivery = sender.send("test")
        self.assertFalse(delivery.ok)
        self.assertNotIn("top-secret-token", delivery.detail)

    def test_two_processes_cannot_send_same_alert_concurrently(self):
        with tempfile.TemporaryDirectory() as folder:
            first = Store(Path(folder)/'state.sqlite')
            second = Store(Path(folder)/'state.sqlite')
            peer = Mock()
            def deliver(message):
                self.assertEqual(send_once(second, peer, 'x', message), 'busy')
                return Delivery(True, 'ok')
            sender = Mock(send=Mock(side_effect=deliver))
            try:
                self.assertEqual(send_once(first, sender, 'x', 'message'), 'sent')
                self.assertEqual(send_once(second, peer, 'x', 'message'), 'already_sent')
                peer.send.assert_not_called()
                self.assertEqual(sender.send.call_count, 1)
            finally:
                first.close(); second.close()

    def test_crash_lease_expires_and_late_owner_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite')
            try:
                old = store.claim_alert('x', now=1000)
                self.assertIsNone(store.claim_alert('x', now=1299))
                new = store.claim_alert('x', now=1300)
                self.assertIsNotNone(new)
                self.assertFalse(store.finish_alert('x', old, 'sent'))
                self.assertTrue(store.finish_alert('x', new, 'sent'))
                self.assertIsNone(store.claim_alert('x', now=1601))
            finally: store.close()

    def test_failed_sender_releases_claim_and_does_not_log_secret_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite')
            sender = Mock(send=Mock(side_effect=RuntimeError('secret-url')))
            try:
                self.assertEqual(send_once(store, sender, 'x', 'message'), 'failed')
                detail = store.connection.execute('SELECT detail FROM alerts').fetchone()[0]
                self.assertNotIn('secret-url', detail)
                sender.send.side_effect = None
                sender.send.return_value = Delivery(True, 'ok')
                self.assertEqual(send_once(store, sender, 'x', 'message'), 'sent')
            finally: store.close()

    def test_bad_telegram_payload_is_failure_and_api_error_redacts_token(self):
        sender = TelegramSender('secret-token', '123')
        for payload in (None, [], {'ok':'false'}, {'ok':1}, {'ok':False,'description':'secret-token'}):
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
            with patch('stock_scanner.telegram.urllib.request.urlopen', return_value=response):
                result = sender.send('test')
            self.assertFalse(result.ok)
            self.assertNotIn('secret-token', result.detail)


if __name__ == "__main__":
    unittest.main()
