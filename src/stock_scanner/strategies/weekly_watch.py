from __future__ import annotations

from datetime import date
from statistics import median
from typing import Any, Sequence

from stock_scanner.indicators import atr, ema, sma
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import activity_value as _activity


def evaluate(
    symbol: Symbol, weekly: Sequence[Bar], config: dict[str, Any], session_date: date,
) -> Evaluation | None:
    """Evaluate Weekly #1 (Weekly Watch: 1st major impulse + 1-3 week volume dry pullback).

    Designed for Mid-Term Position Trading (Holding 1 - 6 months).
    """
    if not config.get("enabled", True):
        return None

    rows = [row for row in weekly if row.is_complete and row.timestamp.date() < session_date]
    if len(rows) < 50:
        return None

    closes = [row.close for row in rows]
    e9 = ema(closes, 9)
    s20 = sma(closes, 20)
    e50 = ema(closes, 50)
    a14 = atr(rows, 14)
    if None in {e9[-1], s20[-1], e50[-1], a14[-1]}:
        return None

    # Weekly Trend: Close > EMA9W > SMA20W > EMA50W, and 9W, 20W sloping up
    if not (rows[-1].close > e9[-1] > s20[-1] > e50[-1]):
        return None
    if len(e9) >= 4 and (e9[-1] < e9[-3] or s20[-1] < s20[-3]):
        return None

    signal_index = len(rows) - 1
    signal = rows[signal_index]

    min_pullback = int(config.get("minimum_pullback_bars", 1))
    max_pullback = int(config.get("maximum_pullback_bars", 4))
    min_impulse_pct = float(config.get("minimum_impulse_pct", 0.10))
    max_impulse_pct = float(config.get("maximum_impulse_pct", 0.60))
    min_impulse_vol = float(config.get("minimum_impulse_value_ratio", 1.80))
    max_vol_dry = float(config.get("maximum_pullback_value_ratio", 0.75))
    s20_buffer = float(config.get("sma20_support_buffer_pct", 0.05))

    for pb_len in range(min_pullback, max_pullback + 1):
        imp_idx = signal_index - pb_len
        if imp_idx < 15:
            continue
        impulse = rows[imp_idx]
        prior = rows[imp_idx - 10 : imp_idx]
        if not prior:
            continue
        prior_high = max(r.high for r in prior)
        prior_low = min(r.low for r in prior)
        if prior_low <= 0:
            continue

        gain_pct = (impulse.high - prior_low) / prior_low
        base_vols = [_activity(r) for r in rows[imp_idx - 15 : imp_idx]]
        med_vol = median(base_vols) if base_vols else 1.0
        impulse_vol = _activity(impulse)
        if med_vol <= 0 or impulse_vol <= 0:
            continue
        vol_ratio = impulse_vol / med_vol
        body_share = abs(impulse.close - impulse.open) / (impulse.high - impulse.low) if impulse.high > impulse.low else 0

        # Impulse conditions: Breakout, strong gain, high volume, solid body
        if not (
            impulse.close > impulse.open
            and impulse.high > prior_high
            and min_impulse_pct <= gain_pct <= max_impulse_pct
            and vol_ratio >= min_impulse_vol
            and body_share >= 0.40
        ):
            continue

        # Pullback conditions
        pullback = rows[imp_idx + 1 : signal_index + 1]
        pb_vols = [_activity(r) for r in pullback]
        pb_med_vol = median(pb_vols) if pb_vols else impulse_vol
        vol_dry = pb_med_vol / impulse_vol if impulse_vol > 0 else 1.0
        pb_low = min(r.low for r in pullback)
        pb_high = max(r.high for r in pullback)

        # Pullback holds support near 20W, volume contracts, doesn't overshoot
        if pb_low < s20[-1] * (1.0 - s20_buffer) or vol_dry > max_vol_dry or pb_high > impulse.high * 1.08:
            continue

        invalidation = min(pb_low, s20[-1])
        trigger = signal.close
        stop_dist_pct = (trigger - invalidation) / trigger if trigger > 0 else 0.10
        chase_limit = trigger * 1.03

        # Grade determination
        grade = "A"
        if vol_ratio >= 2.2 and vol_dry <= 0.50:
            grade = "S"
        elif stop_dist_pct > 0.12:
            grade = "B"

        evidence = {
            "timeframe": "1w",
            "weekly_basis_date": signal.timestamp.date().isoformat(),
            "weekly_close": signal.close,
            "ema9w": round(e9[-1], 2),
            "sma20w": round(s20[-1], 2),
            "ema50w": round(e50[-1], 2),
            "impulse_date": impulse.timestamp.date().isoformat(),
            "impulse_gain_pct": round(gain_pct * 100, 1),
            "impulse_vol_ratio": round(vol_ratio, 2),
            "pullback_weeks": pb_len,
            "pullback_low": pb_low,
            "volume_dry_ratio": round(vol_dry, 2),
            "stop_distance_pct": round(stop_dist_pct * 100, 1),
            "holding_target": "1개월 ~ 6개월 (중기 추세)",
            "trailing_rule": "주봉 9주선(EMA9W) 하향 이탈 시 트레일링 익절",
        }

        return Evaluation(
            symbol=symbol,
            strategy="#1_Weekly_Watch",
            stage="WEEKLY_WATCH",
            grade=grade,
            signal_time=signal.timestamp,
            trigger=trigger,
            chase_limit=chase_limit,
            invalidation=invalidation,
            nearest_resistance=None,
            rr=None,
            reasons=[
                f"주봉 대량수급 주도봉(+{round(gain_pct*100,1)}%) 후 {pb_len}주간 거래량 급감({round(vol_dry*100,1)}%) 눌림목 확인",
                "주봉 9주선/20주선 지지 후 양봉 회복",
            ],
            evidence=evidence,
        )

    return None
