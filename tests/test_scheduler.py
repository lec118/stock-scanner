from __future__ import annotations

import unittest
from datetime import datetime

from stock_scanner.scheduler import DailyJob, KST, run_daily_cycle


class MultiMarketSchedulerTests(unittest.TestCase):
    def test_us_open_tracks_dst_and_never_runs_before_open(self):
        for day,hour in ((datetime(2026,7,6,tzinfo=KST),22),
                         (datetime(2026,11,9,tzinfo=KST),23)):
            with self.subTest(day=day):
                calls=[]; completed={}
                job=DailyJob('US',lambda:calls.append('US') or True,9,30,
                             frozenset(range(5)),timezone_name='America/New_York',end_time=(16,0))
                run_daily_cycle([job],completed,day.replace(hour=hour,minute=29))
                self.assertEqual(calls,[])
                run_daily_cycle([job],completed,day.replace(hour=hour,minute=30))
                run_daily_cycle([job],completed,day.replace(hour=hour,minute=31))
                self.assertEqual(calls,['US'])

    def test_us_midnight_kst_keeps_same_session_and_after_close_is_skipped(self):
        calls=[]; completed={}
        job=DailyJob('US',lambda:calls.append('US') or True,9,30,
                     frozenset(range(5)),timezone_name='America/New_York',end_time=(16,0))
        run_daily_cycle([job],completed,datetime(2026,11,9,23,30,tzinfo=KST))
        run_daily_cycle([job],completed,datetime(2026,11,10,0,30,tzinfo=KST))
        self.assertEqual(calls,['US'])
        # A restart after close must not create yesterday's opening report.
        run_daily_cycle([job],{},datetime(2026,11,10,6,0,tzinfo=KST))
        run_daily_cycle([job],{},datetime(2026,11,14,23,30,tzinfo=KST))
        self.assertEqual(calls,['US'])

    def test_krx_open_is_nine_and_has_regular_session_window(self):
        calls=[]; completed={}
        job=DailyJob('KRX',lambda:calls.append('KRX') or True,9,0,
                     frozenset(range(5)),end_time=(15,30))
        for hour,minute in ((8,59),(9,0),(9,1),(15,30)):
            run_daily_cycle([job],completed,datetime(2026,11,11,hour,minute,tzinfo=KST))
        self.assertEqual(calls,['KRX'])
        run_daily_cycle([job],{},datetime(2026,11,11,15,30,tzinfo=KST))
        self.assertEqual(calls,['KRX'])

    def test_monthly_job_runs_once_per_month(self):
        calls: list[str] = []
        job = DailyJob("KRX_MONTHLY", lambda: calls.append("monthly") or True,
                       16, 30, frozenset({0, 1, 2, 3, 4}), cadence="monthly")
        last_runs: dict[str, tuple[int, ...]] = {}
        run_daily_cycle([job], last_runs, datetime(2026, 10, 1, 16, 30, tzinfo=KST))
        run_daily_cycle([job], last_runs, datetime(2026, 10, 2, 16, 30, tzinfo=KST))
        self.assertEqual(calls, ["monthly"])
        run_daily_cycle([job], last_runs, datetime(2026, 11, 2, 16, 30, tzinfo=KST))
        self.assertEqual(calls, ["monthly", "monthly"])

    def test_krx_and_us_run_on_their_own_kst_sessions(self):
        calls: list[str] = []
        jobs = [
            DailyJob("KRX", lambda: calls.append("KRX") or True, 9, 5,
                     frozenset({0, 1, 2, 3, 4})),
            DailyJob("US", lambda: calls.append("US") or True, 6, 30,
                     frozenset({1, 2, 3, 4, 5})),
        ]
        last_runs: dict[str, tuple[int, int, int]] = {}

        # Tuesday 06:30 KST completes Monday's US session; KRX is not due yet.
        run_daily_cycle(jobs, last_runs, datetime(2026, 9, 22, 6, 30, tzinfo=KST))
        self.assertEqual(["US"], calls)

        run_daily_cycle(jobs, last_runs, datetime(2026, 9, 22, 9, 5, tzinfo=KST))
        self.assertEqual(["US", "KRX"], calls)

        # Repeated polling on the same day cannot run either market twice.
        run_daily_cycle(jobs, last_runs, datetime(2026, 9, 22, 12, 0, tzinfo=KST))
        self.assertEqual(["US", "KRX"], calls)

    def test_failed_market_retries_without_blocking_other_market(self):
        calls: list[str] = []
        jobs = [
            DailyJob("US", lambda: calls.append("US") or False, 6, 30,
                     frozenset({1})),
            DailyJob("KRX", lambda: calls.append("KRX") or True, 6, 30,
                     frozenset({1})),
        ]
        last_runs: dict[str, tuple[int, int, int]] = {}
        now = datetime(2026, 9, 22, 6, 30, tzinfo=KST)
        run_daily_cycle(jobs, last_runs, now)
        run_daily_cycle(jobs, last_runs, now)
        self.assertEqual(["US", "KRX", "US"], calls)
        self.assertNotIn("US", last_runs)
        self.assertIn("KRX", last_runs)


if __name__ == "__main__":
    unittest.main()
