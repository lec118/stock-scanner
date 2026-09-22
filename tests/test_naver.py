import unittest
from datetime import date

from stock_scanner.data.naver import NaverProvider
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.models import Symbol


class FakeNaver(NaverProvider):
    def __init__(self, payload: bytes):
        super().__init__()
        self.payload = payload

    def _get(self, base, params):
        return self.payload


class NaverTests(unittest.TestCase):
    def test_daily_xml(self):
        xml = b'''<?xml version="1.0"?><protocol><chartdata><item data="20260917|100|110|90|105|123" /></chartdata></protocol>'''
        bars = FakeNaver(xml).daily_bars(Symbol("000000", "TEST", "KOSPI"))
        self.assertEqual(105, bars[0].close)
        self.assertIsNone(bars[0].traded_value)

    def test_historical_intraday_date_mismatch_fails_closed(self):
        payload = b'[{"localDateTime":"20260918090000","currentPrice":100,"openPrice":100,"highPrice":101,"lowPrice":99,"accumulatedTradingVolume":10}]'
        with self.assertRaises(DataUnavailable):
            FakeNaver(payload).intraday_minutes(Symbol("000000", "TEST", "KOSPI"), date(2026, 9, 17))


if __name__ == "__main__":
    unittest.main()

