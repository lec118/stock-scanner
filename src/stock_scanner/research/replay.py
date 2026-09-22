from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.models import Bar

KST = timezone(timedelta(hours=9), name="KST")


def load_verified_csv(path: str | Path, symbol: str, timeframe: str) -> list[Bar]:
    """Load a verified OHLCV CSV without inventing missing traded value."""
    output = []
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        for item in csv.DictReader(handle):
            stamp = datetime.fromisoformat(item["timestamp"])
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=KST)
            output.append(Bar(
                symbol=symbol, timeframe=timeframe, timestamp=stamp,
                open=float(item["open"]), high=float(item["high"]), low=float(item["low"]),
                close=float(item["close"]), volume=float(item["volume"]),
                traded_value=float(item["traded_value"]) if item.get("traded_value") else None,
                value_quality="exact_csv" if item.get("traded_value") else "missing",
                source=f"verified_csv:{Path(path).name}",
            ))
    return output


def causal_prefixes(bars: list[Bar], minimum: int = 60):
    for end in range(minimum, len(bars) + 1):
        yield bars[:end]
