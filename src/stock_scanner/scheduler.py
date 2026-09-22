from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from stock_scanner.market_calendar import is_scan_boundary, regular_session_open

KST = timezone(timedelta(hours=9), name="KST")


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
