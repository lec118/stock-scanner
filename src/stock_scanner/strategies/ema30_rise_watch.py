"""Daily EMA30 uptrend alert, mirroring 트봇's ema30_rise_watch.py.

A symbol qualifies when its latest closed daily bar is up DAY_RANGE (+4%..+7%)
from the previous close and its daily EMA30 rose strictly on each of the last
RISING_BARS (3) closed bars. Notification only: no orders.
"""
from __future__ import annotations

import math

from stock_scanner.indicators import ema
from stock_scanner.models import Evaluation

POLICY = 'DAILY_EMA30_RISE_V1'
STAGE = 'DAILY_EMA30_RISE'
DAY_RANGE = (0.04, 0.07)
RISING_BARS = 3
EMA_PERIOD = 30


def rising(closes: list[float], *, rising_bars: int = RISING_BARS) -> bool:
    if len(closes) < EMA_PERIOD + rising_bars:
        return False
    tail = ema(closes, EMA_PERIOD)[-rising_bars - 1:]
    return len(tail) == rising_bars + 1 and all(a < b for a, b in zip(tail, tail[1:]))


def evaluate(symbol, daily, config: dict | None = None) -> tuple[Evaluation | None, str]:
    """Evaluate validated closed daily bars for the EMA30 uptrend alert."""
    cfg = config or {}
    min_change = float(cfg.get('min_day_change', DAY_RANGE[0]))
    max_change = float(cfg.get('max_day_change', DAY_RANGE[1]))
    rising_bars = int(cfg.get('rising_bars', RISING_BARS))
    if (not math.isfinite(min_change) or not math.isfinite(max_change)
            or min_change > max_change or rising_bars < 1):
        return None, 'INVALID_PARAMETERS'
    if len(daily) < EMA_PERIOD + rising_bars:
        return None, 'SHORT_DAILY_HISTORY'

    latest, previous = daily[-1], daily[-2]
    if previous.close <= 0:
        return None, 'INVALID_PREVIOUS_CLOSE'
    day_change = (latest.close - previous.close) / previous.close
    if not (min_change <= day_change <= max_change):
        return None, 'DAY_CHANGE_OUT_OF_RANGE'

    closes = [r.close for r in daily]
    if not rising(closes, rising_bars=rising_bars):
        return None, 'EMA30_NOT_RISING'

    ema30_val = ema(closes, EMA_PERIOD)[-1]
    event = Evaluation(
        symbol=symbol,
        strategy='EMA30 우상향',
        stage=STAGE,
        grade=None,
        signal_time=latest.timestamp,
        trigger=None,
        chase_limit=None,
        invalidation=None,
        nearest_resistance=None,
        rr=None,
        evidence=dict(
            policy=POLICY,
            daily_basis_date=latest.timestamp.date().isoformat(),
            daily_close=latest.close,
            day_change=day_change,
            ema30=ema30_val,
            ema30_rising_bars=rising_bars,
        ),
    )
    return event, 'QUALIFIED'
