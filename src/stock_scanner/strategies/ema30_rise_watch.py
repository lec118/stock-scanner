"""Daily EMA30/EMA50 golden-cross uptrend alert, mirroring 트봇's ema30_rise_watch.py.

A symbol qualifies when its latest closed daily bar is up DAY_RANGE (+3%..+7%)
from the previous close, its daily EMA30 and EMA50 both rose strictly on each
of the last RISING_BARS (3) closed bars, EMA30 came up from at least FROM_UNDER
(-0.3%) under EMA50 within UNDER_BARS (8) bars and now sits within MAX_SPREAD
(0.2%) of EMA50, and the close is at most MAX_GAP (5%) over EMA30.
Notification only: no orders.
"""
from __future__ import annotations

import math

from stock_scanner.indicators import ema
from stock_scanner.models import Evaluation

POLICY = 'DAILY_EMA30_RISE_V2_CROSS'
STAGE = 'DAILY_EMA30_RISE'
DAY_RANGE = (0.03, 0.07)
RISING_BARS = 3
MAX_SPREAD = 0.002
FROM_UNDER = -0.003
UNDER_BARS = 8
MAX_GAP = 0.05
EMA_FAST = 30
EMA_SLOW = 50


def qualifies(
    closes: list[float],
    *,
    rising_bars: int = RISING_BARS,
    max_spread: float = MAX_SPREAD,
    from_under: float = FROM_UNDER,
    under_bars: int = UNDER_BARS,
    max_gap: float = MAX_GAP,
) -> bool:
    """Exact mirror of 트봇 ema30_rise_watch.qualifies."""
    need = EMA_SLOW + max(rising_bars, under_bars)
    if len(closes) < need:
        return False
    e30, e50 = ema(closes, EMA_FAST), ema(closes, EMA_SLOW)
    up = lambda e: all(a < b for a, b in zip(e[-rising_bars - 1:], e[-rising_bars:]))
    spread = [a / b - 1 for a, b in zip(e30[-under_bars - 1:], e50[-under_bars - 1:])]
    return (
        up(e30)
        and up(e50)
        and abs(spread[-1]) <= max_spread
        and min(spread[:-1]) <= from_under
        and closes[-1] <= e30[-1] * (1 + max_gap)
    )


def evaluate(symbol, daily, config: dict | None = None) -> tuple[Evaluation | None, str]:
    """Evaluate validated closed daily bars for the EMA30/EMA50 cross uptrend alert."""
    cfg = config or {}
    min_change = float(cfg.get('min_day_change', DAY_RANGE[0]))
    max_change = float(cfg.get('max_day_change', DAY_RANGE[1]))
    rising_bars = int(cfg.get('rising_bars', RISING_BARS))
    max_spread = float(cfg.get('max_spread', MAX_SPREAD))
    from_under = float(cfg.get('from_under', FROM_UNDER))
    under_bars = int(cfg.get('under_bars', UNDER_BARS))
    max_gap = float(cfg.get('max_gap', MAX_GAP))

    if (not all(math.isfinite(v) for v in (min_change, max_change, max_spread, from_under, max_gap))
            or min_change > max_change or rising_bars < 1 or under_bars < 1
            or max_spread < 0 or max_gap < 0):
        return None, 'INVALID_PARAMETERS'

    need = EMA_SLOW + max(rising_bars, under_bars)
    if len(daily) < need:
        return None, 'SHORT_DAILY_HISTORY'

    latest, previous = daily[-1], daily[-2]
    if previous.close <= 0:
        return None, 'INVALID_PREVIOUS_CLOSE'
    day_change = (latest.close - previous.close) / previous.close
    if not (min_change <= day_change <= max_change):
        return None, 'DAY_CHANGE_OUT_OF_RANGE'

    closes = [r.close for r in daily]
    e30, e50 = ema(closes, EMA_FAST), ema(closes, EMA_SLOW)
    up = lambda e: all(a < b for a, b in zip(e[-rising_bars - 1:], e[-rising_bars:]))
    spread = [a / b - 1 for a, b in zip(e30[-under_bars - 1:], e50[-under_bars - 1:])]

    if not (up(e30) and up(e50)):
        return None, 'EMA30_OR_EMA50_NOT_RISING'
    if abs(spread[-1]) > max_spread:
        return None, 'EMA30_EMA50_NOT_MEETING'
    if min(spread[:-1]) > from_under:
        return None, 'EMA30_NOT_FROM_UNDER'
    if closes[-1] > e30[-1] * (1 + max_gap):
        return None, 'PRICE_STRETCHED_OVER_EMA30'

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
            ema30=e30[-1],
            ema50=e50[-1],
            ema30_ema50_spread=spread[-1],
            ema30_min_prior_spread=min(spread[:-1]),
            ema30_rising_bars=rising_bars,
        ),
    )
    return event, 'QUALIFIED'
