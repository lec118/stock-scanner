from __future__ import annotations

from statistics import fmean
from typing import Sequence

from stock_scanner.models import Bar


def activity_value(row: Bar) -> float:
    """Estimated daily turnover is identified by the caller, not passed off as exact."""
    value = row.activity_value
    return float(value) if value is not None else row.close * row.volume


def bullish_body_share(row: Bar) -> float:
    width = row.high - row.low
    return max(0.0, row.close - row.open) / width if width > 0 else 0.0


def close_location(row: Bar) -> float:
    width = row.high - row.low
    return (row.close - row.low) / width if width > 0 else 0.0


def local_lows(bars: Sequence[Bar], wing: int = 2) -> list[int]:
    result: list[int] = []
    for index in range(wing, len(bars) - wing):
        window = bars[index - wing:index + wing + 1]
        if bars[index].low == min(row.low for row in window):
            result.append(index)
    return result


def nearest_resistance(bars: Sequence[Bar], price: float, lookback: int = 80) -> float | None:
    candidates = sorted({row.high for row in bars[-lookback:] if row.high > price})
    return candidates[0] if candidates else None


def reward_risk(entry: float, stop: float, target: float | None) -> float | None:
    if target is None or entry <= stop:
        return None
    return (target - entry) / (entry - stop)


def bullish_rejection(row: Bar) -> bool:
    body = max(abs(row.close - row.open), row.high * 0.0001)
    lower = min(row.open, row.close) - row.low
    upper = row.high - max(row.open, row.close)
    close_location = (row.close - row.low) / max(row.high - row.low, row.high * 0.0001)
    return lower >= body * 1.5 and upper <= body * 1.25 and close_location >= 0.60


def bullish_engulfing(previous: Bar, current: Bar) -> bool:
    return (
        previous.close < previous.open and current.close > current.open
        and current.open <= previous.close and current.close >= previous.open
    )


def weakening_sell_pressure(bars: Sequence[Bar], left: int, right: int) -> bool:
    left_leg = bars[max(0, left - 3):left + 1]
    right_leg = bars[max(0, right - 3):right + 1]
    left_bodies = [max(0.0, row.open - row.close) for row in left_leg]
    right_bodies = [max(0.0, row.open - row.close) for row in right_leg]
    left_values = [row.activity_value for row in left_leg if row.close < row.open and row.activity_value]
    right_values = [row.activity_value for row in right_leg if row.close < row.open and row.activity_value]
    body_weaker = bool(left_bodies and right_bodies and fmean(right_bodies) <= fmean(left_bodies))
    value_weaker = bool(left_values and right_values and fmean(right_values) <= fmean(left_values))
    return body_weaker or value_weaker
