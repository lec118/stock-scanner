"""Major-asset daily strategies archived in 트봇 (docs/major_assets_strategies.md).

Two zero-tuned institutional daily-close strategies, both gated by Close > SMA(200):
  - Strategy A (RSI2 Pullback):  Close > SMA(200) and RSI(2) < 10.
    Exit at daily close when Close > SMA(5) or max 10 trading days held.
  - Strategy B (Turtle 20/10):   Close > SMA(200) and Close > highest high of prior 20 days.
    Exit at daily close when Close < lowest low of prior 10 days.

Notification only: no orders. Reuses already-validated closed daily bars (0 extra API calls).
"""
from __future__ import annotations

import math

from stock_scanner.indicators import sma
from stock_scanner.models import Evaluation

POLICY = 'MAJOR_DAILY_V1_RSI2_TURTLE'
STAGE_RSI2 = 'DAILY_RSI2_PULLBACK'
STAGE_TURTLE = 'DAILY_TURTLE_BREAKOUT'
STAGES = (STAGE_RSI2, STAGE_TURTLE)


def wilder_rsi(closes: list[float], period: int = 2) -> list[float | None]:
    """Exact Wilder RSI matching 트봇/scripts/backtest_major_rsi2_turtle.py."""
    out: list[float | None] = [None] * len(closes)
    if period < 1 or len(closes) <= period:
        return out
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    out[period] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        out[i + 1] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    return out


def evaluate_all(symbol, daily, config: dict | None = None) -> tuple[list[Evaluation], dict[str, str]]:
    """Evaluate Strategy A (RSI2) and Strategy B (Turtle 20/10) on validated closed daily bars."""
    cfg = config or {}
    sma200_period = int(cfg.get('sma200_period', 200))
    rsi2_enabled = bool(cfg.get('rsi2_enabled', True))
    rsi2_period = int(cfg.get('rsi2_period', 2))
    rsi2_threshold = float(cfg.get('rsi2_threshold', 10.0))
    sma5_period = int(cfg.get('sma5_period', 5))
    max_hold_days = int(cfg.get('rsi2_max_hold_days', 10))
    turtle_enabled = bool(cfg.get('turtle_enabled', True))
    turtle_entry = int(cfg.get('turtle_entry_bars', 20))
    turtle_exit = int(cfg.get('turtle_exit_bars', 10))

    min_bars = max(sma200_period + 1, turtle_entry + 1, turtle_exit + 1, rsi2_period + 2, sma5_period + 1)
    if (sma200_period < 2 or rsi2_period < 1 or turtle_entry < 2 or turtle_exit < 2
            or not math.isfinite(rsi2_threshold) or not 0 < rsi2_threshold < 100):
        return [], {STAGE_RSI2: 'INVALID_PARAMETERS', STAGE_TURTLE: 'INVALID_PARAMETERS'}
    if len(daily) < min_bars:
        return [], {STAGE_RSI2: 'SHORT_DAILY_HISTORY', STAGE_TURTLE: 'SHORT_DAILY_HISTORY'}

    latest = daily[-1]
    closes = [r.close for r in daily]
    s200 = sma(closes, sma200_period)[-1]
    s5 = sma(closes, sma5_period)[-1]
    above_200 = s200 is not None and latest.close > s200

    found: list[Evaluation] = []
    reasons: dict[str, str] = {}

    if rsi2_enabled:
        r2 = wilder_rsi(closes, rsi2_period)[-1]
        if not above_200:
            reasons[STAGE_RSI2] = 'BELOW_SMA200'
        elif r2 is None:
            reasons[STAGE_RSI2] = 'RSI2_UNAVAILABLE'
        elif r2 >= rsi2_threshold:
            reasons[STAGE_RSI2] = 'RSI2_NOT_OVERSOLD'
        else:
            reasons[STAGE_RSI2] = 'QUALIFIED'
            found.append(
                Evaluation(
                    symbol=symbol,
                    strategy='RSI(2) 눌림목',
                    stage=STAGE_RSI2,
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
                        sma200=s200,
                        sma5=s5,
                        rsi2=r2,
                        rsi2_threshold=rsi2_threshold,
                        max_hold_days=max_hold_days,
                    ),
                )
            )

    if turtle_enabled:
        prior_high = max(r.high for r in daily[-turtle_entry - 1:-1])
        prior_low = min(r.low for r in daily[-turtle_exit - 1:-1])
        if not above_200:
            reasons[STAGE_TURTLE] = 'BELOW_SMA200'
        elif latest.close <= prior_high:
            reasons[STAGE_TURTLE] = 'NO_20D_BREAKOUT'
        else:
            reasons[STAGE_TURTLE] = 'QUALIFIED'
            found.append(
                Evaluation(
                    symbol=symbol,
                    strategy='터틀 20일 돌파',
                    stage=STAGE_TURTLE,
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
                        sma200=s200,
                        breakout_high=prior_high,
                        exit_low=prior_low,
                        turtle_entry_bars=turtle_entry,
                        turtle_exit_bars=turtle_exit,
                    ),
                )
            )

    return found, reasons
