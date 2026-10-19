from __future__ import annotations

import math
from statistics import fmean
from typing import Any, Sequence

from stock_scanner.models import Bar


def optional_fraction(
    config: dict[str, Any], key: str, default: float | None = None,
    *, min_val: float = 0.0, max_val: float = 1.0,
) -> float | None:
    """Return a validated finite float within [min_val, max_val], rejecting booleans/NaN."""
    value = config.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid {key}")
    result = float(value)
    if not math.isfinite(result) or not (min_val <= result <= max_val):
        raise ValueError(f"Invalid {key}")
    return result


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


def upper_wick_ratio(row: Bar) -> float:
    width = row.high - row.low
    return max(0.0, row.high - max(row.open, row.close)) / width if width > 0 else 0.0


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


def check_175m_ma_alignment(closes: Sequence[float]) -> bool:
    """Validate 175-minute EMA9 > SMA20 > EMA50 > SMA200 alignment via daily equivalence.

    1 KRX session = 390 min = ~2.22857 bars of 175m.
    175m EMA9   -> Daily EMA(9 / 2.22857)  ~ Daily EMA4
    175m SMA20  -> Daily SMA(20 / 2.22857) ~ Daily SMA9
    175m EMA50  -> Daily EMA(50 / 2.22857) ~ Daily EMA23
    175m SMA200 -> Daily SMA(200 / 2.22857) ~ Daily SMA90 (or window up to len(closes))
    """
    if len(closes) < 23:
        return False
    from stock_scanner.indicators import ema, sma
    e4 = ema(closes, 4)
    s9 = sma(closes, 9)
    e23 = ema(closes, 23)
    s90_window = min(90, len(closes))
    s90 = sma(closes, s90_window)
    if None in (e4[-1], s9[-1], e23[-1], s90[-1]):
        return False
    return bool(float(e4[-1]) > float(s9[-1]) > float(e23[-1]) > float(s90[-1]))

