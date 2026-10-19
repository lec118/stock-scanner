"""Strategy evaluators. They produce recommendations and never submit orders."""

from stock_scanner.strategies import (
    daily_compression,
    daily_medium_swing,
    daily_spring,
    daily_watch,
    monthly_compression,
    monthly_watch,
    trend_pullback,
    w_reversal,
    weekly_compression,
    weekly_watch,
)

__all__ = [
    "daily_compression",
    "daily_medium_swing",
    "daily_spring",
    "daily_watch",
    "monthly_compression",
    "monthly_watch",
    "trend_pullback",
    "w_reversal",
    "weekly_compression",
    "weekly_watch",
]
