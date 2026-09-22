import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stock_scanner.storage import Store
from stock_scanner.telegram import TelegramSender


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


if __name__ == "__main__":
    unittest.main()
