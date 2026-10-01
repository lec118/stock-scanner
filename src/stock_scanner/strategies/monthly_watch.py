from __future__ import annotations

from datetime import date
from statistics import median
from typing import Any, Sequence

from stock_scanner.indicators import ema, sma
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import activity_value as _activity


def evaluate(
    symbol: Symbol, monthly: Sequence[Bar], config: dict[str, Any], session_date: date,
) -> Evaluation | None:
    """Evaluate Monthly #1 (Monthly Watch: Macro impulse + 1-3 month volume dry pullback).

    Designed for Long-Term Super-Cycle Position Trading (Holding 6 - 24 months).
    """
    if not config.get("enabled", True):
        return None

    rows = [row for row in monthly if row.is_complete and row.timestamp.date() < session_date]
    if len(rows) < 25:
        return None

    closes = [row.close for row in rows]
    e9 = ema(closes, 9)
    s20 = sma(closes, 20)
    if None in {e9[-1], s20[-1]}:
        return None

    # Trend: Close > EMA9M > SMA20M
    if not (rows[-1].close > e9[-1] > s20[-1]):
        return None

    signal_index = len(rows) - 1
    signal = rows[signal_index]

    min_pullback = int(config.get("minimum_pullback_bars", 1))
    max_pullback = int(config.get("maximum_pullback_bars", 3))
    min_impulse_pct = float(config.get("minimum_impulse_pct", 0.15))
    min_impulse_vol = float(config.get("minimum_impulse_value_ratio", 1.70))
    max_vol_dry = float(config.get("maximum_pullback_value_ratio", 0.75))
    s20_buffer = float(config.get("sma20_support_buffer_pct", 0.05))

    for pb_len in range(min_pullback, max_pullback + 1):
        imp_idx = signal_index - pb_len
        if imp_idx < 12:
            continue
        impulse = rows[imp_idx]
        prior = rows[imp_idx - 6 : imp_idx]
        if not prior:
            continue
        prior_high = max(r.high for r in prior)
        prior_low = min(r.low for r in prior)
        if prior_low <= 0:
            continue

        gain_pct = (impulse.high - prior_low) / prior_low
        base_vols = [_activity(r) for r in rows[imp_idx - 12 : imp_idx]]
        med_vol = median(base_vols) if base_vols else 1.0
        impulse_vol = _activity(impulse)
        if med_vol <= 0 or impulse_vol <= 0:
            continue
        vol_ratio = impulse_vol / med_vol
        body_share = abs(impulse.close - impulse.open) / (impulse.high - impulse.low) if impulse.high > impulse.low else 0

        # Monthly Impulse
        if not (
            impulse.close > impulse.open
            and impulse.high > prior_high
            and gain_pct >= min_impulse_pct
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

        if pb_low < s20[-1] * (1.0 - s20_buffer) or vol_dry > max_vol_dry or pb_high > impulse.high * 1.08:
            continue

        invalidation = min(pb_low, s20[-1])
        trigger = signal.close
        stop_dist_pct = (trigger - invalidation) / trigger if trigger > 0 else 0.15
        chase_limit = trigger * 1.05

        grade = "A"
        if vol_ratio >= 2.2 and vol_dry <= 0.50:
            grade = "S"
        elif stop_dist_pct > 0.18:
            grade = "B"

        evidence = {
            "timeframe": "1m",
            "monthly_basis_date": signal.timestamp.date().isoformat(),
            "monthly_close": signal.close,
            "ema9m": round(e9[-1], 2),
            "sma20m": round(s20[-1], 2),
            "impulse_date": impulse.timestamp.date().isoformat(),
            "impulse_gain_pct": round(gain_pct * 100, 1),
            "impulse_vol_ratio": round(vol_ratio, 2),
            "pullback_months": pb_len,
            "pullback_low": pb_low,
            "volume_dry_ratio": round(vol_dry, 2),
            "stop_distance_pct": round(stop_dist_pct * 100, 1),
            "holding_target": "6개월 ~ 24개월 (장기 슈퍼사이클)",
            "trailing_rule": "월봉 9월선(EMA9M) 하향 이탈 시 트레일링 익절",
        }

        return Evaluation(
            symbol=symbol,
            strategy="#1_Monthly_Watch",
            stage="MONTHLY_WATCH",
            grade=grade,
            signal_time=signal.timestamp,
            trigger=trigger,
            chase_limit=chase_limit,
            invalidation=invalidation,
            nearest_resistance=None,
            rr=None,
            reasons=[
                f"월봉 역사적 대세 주도봉(+{round(gain_pct*100,1)}%) 후 {pb_len}개월간 거래량 급감({round(vol_dry*100,1)}%) 눌림목 확인",
                "월봉 9월선/20월선 지지 후 대세 상승 재개",
            ],
            evidence=evidence,
        )

    return None
