from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Iterable

from stock_scanner.models import Bar


class DataValidationError(ValueError):
    pass


def validate_bars(bars: Iterable[Bar], *, expected_date: date | None = None) -> list[Bar]:
    rows = sorted(bars, key=lambda row: row.timestamp)
    if not rows:
        raise DataValidationError("empty market-data response")
    duplicates = [stamp for stamp, count in Counter(row.timestamp for row in rows).items() if count > 1]
    if duplicates:
        raise DataValidationError(f"duplicate timestamps: {duplicates[:3]}")
    if expected_date and any(row.timestamp.date() != expected_date for row in rows):
        actual = sorted({row.timestamp.date().isoformat() for row in rows})
        raise DataValidationError(f"requested {expected_date}, provider returned {actual}")
    for row in rows:
        if min(row.open, row.high, row.low, row.close) <= 0:
            raise DataValidationError(f"non-positive OHLC at {row.timestamp}")
        if row.low > min(row.open, row.close) or row.high < max(row.open, row.close):
            raise DataValidationError(f"invalid OHLC envelope at {row.timestamp}")
        if row.volume < 0:
            raise DataValidationError(f"negative volume at {row.timestamp}")
    return rows
