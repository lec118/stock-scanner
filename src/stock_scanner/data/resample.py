from __future__ import annotations

from collections import defaultdict
from datetime import datetime, time, timedelta
from typing import Iterable

from stock_scanner.models import Bar


def _bucket_start(stamp: datetime, minutes: int) -> datetime:
    session_open = stamp.replace(hour=9, minute=0, second=0, microsecond=0)
    offset = int((stamp - session_open).total_seconds() // 60)
    return session_open + timedelta(minutes=(offset // minutes) * minutes)


def resample_session(bars: Iterable[Bar], minutes: int, *, now: datetime | None = None) -> list[Bar]:
    if minutes not in {5, 15, 60, 120}:
        raise ValueError("supported intervals are 5, 15, 60 and 120 minutes")
    groups: dict[tuple[object, datetime], list[Bar]] = defaultdict(list)
    for row in bars:
        if not (time(9, 0) <= row.timestamp.time() <= time(15, 30)):
            continue
        effective_stamp = row.timestamp - timedelta(minutes=1) if row.timestamp.time() == time(15, 30) else row.timestamp
        groups[(row.timestamp.date(), _bucket_start(effective_stamp, minutes))].append(row)
    output: list[Bar] = []
    for (_, start), rows in sorted(groups.items(), key=lambda pair: pair[0][1]):
        rows.sort(key=lambda row: row.timestamp)
        regular_end = start.replace(hour=15, minute=30)
        nominal_end = start + timedelta(minutes=minutes)
        actual_end = min(nominal_end, regular_end)
        expected_minutes = int((actual_end - start).total_seconds() // 60)
        has_closing_record = any(row.timestamp.time() == time(15, 30) for row in rows)
        complete = (now is None or now >= actual_end) and (
            len(rows) >= expected_minutes or has_closing_record
        )
        exact_values = [row.traded_value for row in rows]
        estimated_values = [row.estimated_traded_value for row in rows]
        output.append(Bar(
            symbol=rows[0].symbol, timeframe=f"{minutes}m", timestamp=start,
            open=rows[0].open, high=max(row.high for row in rows), low=min(row.low for row in rows),
            close=rows[-1].close, volume=sum(row.volume for row in rows),
            traded_value=sum(value for value in exact_values if value is not None) if all(value is not None for value in exact_values) else None,
            estimated_traded_value=sum(value for value in estimated_values if value is not None) if all(value is not None for value in estimated_values) else None,
            value_quality=rows[0].value_quality,
            is_complete=complete,
            is_short_session_bar=(
                (minutes == 60 and start.time() == time(15, 0))
                or (minutes == 120 and start.time() == time(15, 0))
            ),
            contains_closing_auction=(start <= start.replace(hour=15, minute=20) < actual_end),
            source=rows[0].source,
        ))
    return output


def completed_normal_bars(bars: Iterable[Bar]) -> list[Bar]:
    return [row for row in bars if row.is_complete and not row.is_short_session_bar]
