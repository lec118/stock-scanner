import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from stock_scanner.cli import make_scan_once
from stock_scanner.models import Symbol
from stock_scanner.signals import render_summary


class ScanBriefingTests(unittest.TestCase):
    def test_zero_valid_data_is_reported_as_failure_not_market_wait(self):
        message = render_summary("US", 200, 0, 0)
        self.assertIn("미국주식", message)
        self.assertIn("시세 데이터 수집·검증 실패", message)
        self.assertNotIn("시장 관망", message)

    def test_us_provider_failure_sends_one_daily_diagnostic(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = {
                "scanner": {"database": "state/scanner.sqlite",
                            "symbols_file": "data/reference/symbols.csv"},
                "scanner_us": {"enabled": True,
                               "symbols_file": "data/reference/symbols_us.csv"},
                "telegram": {"enabled": True, "heartbeat_enabled": True},
            }
            symbols_path = root / "data/reference/symbols_us.csv"
            symbols_path.parent.mkdir(parents=True)
            symbols_path.write_text("code,name,market,security_type,enabled\n", encoding="utf-8")
            symbols = [Symbol("AAPL.O", "Apple", "NASDAQ", "COMMON")]
            messages = []
            sender = SimpleNamespace(send=lambda message: (
                messages.append(message) or SimpleNamespace(ok=True, detail="")))
            import io
            from contextlib import redirect_stdout
            with (patch("stock_scanner.cli.us_provider_from"),
                  patch("stock_scanner.cli.load_symbols", return_value=symbols),
                  patch("stock_scanner.cli.scan_symbol", side_effect=RuntimeError("provider down")),
                  patch("stock_scanner.cli.TelegramSender", return_value=sender),
                  patch("stock_scanner.cli.env", return_value="test"),
                  redirect_stdout(io.StringIO())):
                scan_once, store, tracker = make_scan_once(root, settings, market="us")
                try:
                    self.assertFalse(scan_once())
                    self.assertFalse(scan_once())
                finally:
                    tracker.close()
                    store.close()
            self.assertEqual(len(messages), 1)
            self.assertIn("스캔 점검 필요", messages[0])
            self.assertIn("시세 데이터 수집·검증 실패", messages[0])


if __name__ == "__main__":
    unittest.main()
