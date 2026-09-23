import unittest
from datetime import datetime, timedelta, timezone

from stock_scanner.data.resample import completed_normal_bars, resample_session
from stock_scanner.models import Bar

KST = timezone(timedelta(hours=9), name="KST")


class ResampleTests(unittest.TestCase):
    def test_close_record_is_part_of_final_short_hour(self):
        start = datetime(2026, 9, 18, 9, 0, tzinfo=KST)
        rows = [Bar("005930", "1m", start + timedelta(minutes=i), 100, 101, 99, 100, 1,
                    estimated_traded_value=100, value_quality="estimated") for i in range(391)]
        hourly = resample_session(rows, 60, now=datetime(2026, 9, 18, 16, 0, tzinfo=KST))
        self.assertEqual(7, len(hourly))
        self.assertEqual("15:00", hourly[-1].timestamp.strftime("%H:%M"))
        self.assertTrue(hourly[-1].is_short_session_bar)
        self.assertTrue(hourly[-1].contains_closing_auction)
        self.assertEqual(6, len(completed_normal_bars(hourly)))

    def test_incomplete_bar_is_excluded(self):
        start = datetime(2026, 9, 18, 9, 0, tzinfo=KST)
        rows = [Bar("005930", "1m", start + timedelta(minutes=i), 100, 101, 99, 100, 1) for i in range(7)]
        bars = resample_session(rows, 15, now=start + timedelta(minutes=7))
        self.assertFalse(bars[0].is_complete)
        self.assertEqual([], completed_normal_bars(bars))

    def test_closing_auction_gap_is_complete_when_close_record_exists(self):
        start = datetime(2026, 9, 18, 15, 15, tzinfo=KST)
        rows = [Bar("005930", "1m", start + timedelta(minutes=i), 100, 101, 99, 100, 1) for i in range(5)]
        rows.append(Bar("005930", "1m", start.replace(hour=15, minute=30), 100, 101, 99, 100, 1))
        bars = resample_session(rows, 15, now=start.replace(hour=16, minute=0))
        self.assertTrue(bars[0].is_complete)
    def test_120m_resample(self):
        start = datetime(2026, 9, 18, 9, 0, tzinfo=KST)
        rows = [Bar("005930", "1m", start + timedelta(minutes=i), 100, 101, 99, 100, 1) for i in range(391)]
        bars_120m = resample_session(rows, 120, now=datetime(2026, 9, 18, 16, 0, tzinfo=KST))
        # 09:00, 11:00, 13:00, 15:00 -> total 4 buckets
        self.assertEqual(4, len(bars_120m))
        self.assertEqual("09:00", bars_120m[0].timestamp.strftime("%H:%M"))
        self.assertEqual("11:00", bars_120m[1].timestamp.strftime("%H:%M"))
        self.assertEqual("13:00", bars_120m[2].timestamp.strftime("%H:%M"))
        self.assertEqual("15:00", bars_120m[3].timestamp.strftime("%H:%M"))
        self.assertTrue(bars_120m[3].is_short_session_bar)
        self.assertEqual(3, len(completed_normal_bars(bars_120m)))


if __name__ == "__main__":
    unittest.main()

