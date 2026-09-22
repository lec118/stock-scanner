from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

KST = timezone(timedelta(hours=9), name="KST")


def is_weekday(day: date) -> bool:
    # Public-holiday truth requires an official broker/KRX calendar adapter.
    # Weekend-only fallback is deliberately named and surfaced in status output.
    return day.weekday() < 5


def regular_session_open(now: datetime | None = None) -> bool:
    now = (now or datetime.now(KST)).astimezone(KST)
    return is_weekday(now.date()) and time(9, 0) <= now.time() <= time(15, 30)


def is_scan_boundary(now: datetime | None = None, grace_minutes: int = 3) -> bool:
    now = (now or datetime.now(KST)).astimezone(KST)
    return regular_session_open(now) and now.minute % 15 < grace_minutes
