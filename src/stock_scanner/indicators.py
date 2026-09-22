from __future__ import annotations

from statistics import fmean
from typing import Sequence

from stock_scanner.models import Bar


def sma(values: Sequence[float], period: int) -> list[float | None]:
    out: list[float | None] = []
    for index in range(len(values)):
        out.append(fmean(values[index - period + 1:index + 1]) if index + 1 >= period else None)
    return out


def ema(values: Sequence[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    seed = fmean(values[:period])
    out[period - 1] = seed
    multiplier = 2.0 / (period + 1)
    previous = seed
    for index in range(period, len(values)):
        previous = values[index] * multiplier + previous * (1 - multiplier)
        out[index] = previous
    return out


def atr(bars: Sequence[Bar], period: int = 14) -> list[float | None]:
    ranges: list[float] = []
    for index, row in enumerate(bars):
        previous = bars[index - 1].close if index else row.close
        ranges.append(max(row.high - row.low, abs(row.high - previous), abs(row.low - previous)))
    return sma(ranges, period)


def rsi(values: Sequence[float], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if len(values) <= period:
        return out
    gains = [max(0.0, values[i] - values[i - 1]) for i in range(1, len(values))]
    losses = [max(0.0, values[i - 1] - values[i]) for i in range(1, len(values))]
    avg_gain, avg_loss = fmean(gains[:period]), fmean(losses[:period])
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for index in range(period + 1, len(values)):
        avg_gain = (avg_gain * (period - 1) + gains[index - 1]) / period
        avg_loss = (avg_loss * (period - 1) + losses[index - 1]) / period
        out[index] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def ratio_to_median(values: Sequence[float], lookback: int = 20) -> float | None:
    if len(values) < lookback + 1:
        return None
    reference = sorted(values[-lookback - 1:-1])
    median = reference[len(reference) // 2]
    return values[-1] / median if median > 0 else None
