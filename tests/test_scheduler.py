from __future__ import annotations

import unittest
from datetime import datetime

from stock_scanner.scheduler import DailyJob, KST, run_daily_cycle


class MultiMarketSchedulerTests(unittest.TestCase):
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
