from __future__ import annotations

import time
from dataclasses import dataclass
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from stock_scanner.market_calendar import is_scan_boundary, regular_session_open

KST = timezone(timedelta(hours=9), name="KST")


@dataclass(frozen=True, slots=True)
class DailyJob:
    name: str
    scan_once: Callable[[], bool | None]
    hour: int
    minute: int
    weekdays: frozenset[int]
    cadence: str = "daily"
    timezone_name: str = "Asia/Seoul"
    end_time: tuple[int, int] | None = None


def run_daily_cycle(
    jobs: list[DailyJob], last_runs: dict[str, tuple[int, ...]], now: datetime,
) -> None:
    """Run every due market once without letting one market block the other."""
    for job in jobs:
        local_now = now.astimezone(ZoneInfo(job.timezone_name))
        if local_now.weekday() not in job.weekdays:
            continue
        if (local_now.hour, local_now.minute) < (job.hour, job.minute):
            continue
        if job.end_time is not None and (local_now.hour, local_now.minute) >= job.end_time:
            continue
        if job.cadence == "monthly":
            run_key = (local_now.year, local_now.month)
        elif job.cadence == "daily":
            run_key = (local_now.year, local_now.month, local_now.day)
        else:
            raise ValueError(f"Unsupported job cadence: {job.cadence}")
        if last_runs.get(job.name) == run_key:
            continue
        try:
            succeeded = job.scan_once()
        except Exception as exc:
            print(f"[Scheduler] {job.name} scan failed: {type(exc).__name__}: {exc}")
            continue
        # A failed Telegram delivery is retryable. Successful alert identities
        # are already de-duplicated by Store, so retrying cannot duplicate them.
        if succeeded is not False:
            last_runs[job.name] = run_key


def run_daily_jobs(jobs: list[DailyJob], poll_seconds: int = 60) -> None:
    if not jobs:
        raise ValueError("at least one daily job is required")
    last_runs: dict[str, tuple[int, ...]] = {}
    while True:
        run_daily_cycle(jobs, last_runs, datetime.now(KST))
        time.sleep(max(15, poll_seconds))


def run_loop(
    scan_once: Callable[[], bool | None], poll_seconds: int = 60, *,
    daily_only: bool = False, daily_scan_hour: int = 9,
    daily_scan_minute: int = 5,
) -> None:
    last_boundary: tuple[int, int, int, int, int] | None = None
    last_daily_scan: tuple[int, int, int] | None = None
    while True:
        now = datetime.now(KST)
        if daily_only:
            today = (now.year, now.month, now.day)
            after_start = (now.hour, now.minute) >= (daily_scan_hour, daily_scan_minute)
            if regular_session_open(now) and after_start and today != last_daily_scan:
                # A False result means an alert delivery failed.  Do not mark
                # the day complete so the failed identity can retry next poll;
                # successful identities remain deduplicated by the Store.
                if scan_once() is not False:
                    last_daily_scan = today
            time.sleep(max(15, poll_seconds))
            continue
        boundary = (now.year, now.month, now.day, now.hour, now.minute // 15)
        if regular_session_open(now) and is_scan_boundary(now) and boundary != last_boundary:
            scan_once()
            last_boundary = boundary
        time.sleep(max(15, poll_seconds))
