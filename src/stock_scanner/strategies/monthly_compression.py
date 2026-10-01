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
    """Evaluate Monthly #4 (Monthly Compression: Multi-month base contraction breakout & ignition).

    Designed for Long-Term Super-Cycle Position Trading (Holding 6 - 24 months).
    """
    if not config.get("enabled", True):
        return None

    rows = [row for row in monthly if row.is_complete and row.timestamp.date() < session_date]
    if len(rows) < 30:
        return None

    closes = [row.close for row in rows]
    e9 = ema(closes, 9)
    s20 = sma(closes, 20)
    if None in {s20[-1], e9[-1]}:
        return None

    signal_index = len(rows) - 1
    signal = rows[signal_index]

    base_bars_count = int(config.get("base_bars_count", 5))
    max_base_range_pct = float(config.get("max_base_range_pct", 0.28))
    min_ignition_vol_ratio = float(config.get("minimum_signal_value_ratio", 1.50))

    base_bars = rows[signal_index - base_bars_count : signal_index]
    if len(base_bars) < 4:
        return None

    base_high = max(r.high for r in base_bars)
    base_low = min(r.low for r in base_bars)
    if base_low <= 0:
        return None

    base_range_pct = (base_high - base_low) / base_low
    if base_range_pct > max_base_range_pct:
        return None

    prior_vols = [_activity(r) for r in rows[signal_index - 16 : signal_index - base_bars_count]]
    med_prior_vol = median(prior_vols) if prior_vols else 1.0
    base_vols = [_activity(r) for r in base_bars]
    med_base_vol = median(base_vols) if base_vols else med_prior_vol
    if med_prior_vol > 0 and (med_base_vol / med_prior_vol) > 0.90:
        return None

    curr_vol = _activity(signal)
    curr_vol_ratio = curr_vol / med_base_vol if med_base_vol > 0 else 1.0
    candle_range = signal.high - signal.low
    near_high = (signal.close - signal.low) / candle_range if candle_range > 0 else 0.5

    if not (signal.close > base_high and signal.close > s20[-1] and curr_vol_ratio >= min_ignition_vol_ratio and near_high >= 0.50):
        return None

    invalidation = base_low
    trigger = signal.close
    stop_dist_pct = (trigger - invalidation) / trigger if trigger > 0 else 0.15
    chase_limit = trigger * 1.05

    grade = "A"
    if curr_vol_ratio >= 2.0 and base_range_pct <= 0.18:
        grade = "S"
    elif stop_dist_pct > 0.20:
        grade = "B"

    evidence = {
        "timeframe": "1m",
        "monthly_basis_date": signal.timestamp.date().isoformat(),
        "monthly_close": signal.close,
        "ema9m": round(e9[-1], 2),
        "sma20m": round(s20[-1], 2),
        "base_months": base_bars_count,
        "base_range_pct": round(base_range_pct * 100, 1),
        "base_high": base_high,
        "base_low": base_low,
        "ignition_vol_ratio": round(curr_vol_ratio, 2),
        "stop_distance_pct": round(stop_dist_pct * 100, 1),
        "holding_target": "6개월 ~ 24개월 (장기 슈퍼사이클)",
        "trailing_rule": "월봉 9월선(EMA9M) 하향 이탈 시 트레일링 익절",
    }

    return Evaluation(
        symbol=symbol,
        strategy="#4_Monthly_Compression",
        stage="MONTHLY_COMPRESSION",
        grade=grade,
        signal_time=signal.timestamp,
        trigger=trigger,
        chase_limit=chase_limit,
        invalidation=invalidation,
        nearest_resistance=None,
        rr=None,
        reasons=[
            f"월봉 {base_bars_count}개월간 박스권 수축({round(base_range_pct*100,1)}%) 후 대량 거래대금({round(curr_vol_ratio,2)}배) 장기 베이스 상방 돌파",
            "다년간의 기관/외인 매집 완료 후 대세 상승 재점화",
        ],
        evidence=evidence,
    )
