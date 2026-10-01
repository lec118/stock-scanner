from __future__ import annotations

from datetime import date
from statistics import median
from typing import Any, Sequence

from stock_scanner.indicators import ema, sma
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import activity_value as _activity


def evaluate(
    symbol: Symbol, weekly: Sequence[Bar], config: dict[str, Any], session_date: date,
) -> Evaluation | None:
    """Evaluate Weekly #4 (Weekly Compression: 20W/50W contraction breakout & ignition).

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
    if None in {s20[-1], e50[-1], e9[-1]}:
        return None

    signal_index = len(rows) - 1
    signal = rows[signal_index]

    base_bars_count = int(config.get("base_bars_count", 6))
    max_base_range_pct = float(config.get("max_base_range_pct", 0.22))
    min_ignition_vol_ratio = float(config.get("minimum_signal_value_ratio", 1.60))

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

    prior_vols = [_activity(r) for r in rows[signal_index - 20 : signal_index - base_bars_count]]
    med_prior_vol = median(prior_vols) if prior_vols else 1.0
    base_vols = [_activity(r) for r in base_bars]
    med_base_vol = median(base_vols) if base_vols else med_prior_vol
    max_base_dry_ratio = float(config.get("max_base_dry_ratio", 0.92))
    if med_prior_vol > 0 and (med_base_vol / med_prior_vol) > max_base_dry_ratio:
        return None  # Volume didn't dry during compression

    curr_vol = _activity(signal)
    curr_vol_ratio = curr_vol / med_base_vol if med_base_vol > 0 else 1.0
    candle_range = signal.high - signal.low
    near_high = (signal.close - signal.low) / candle_range if candle_range > 0 else 0.5

    # Breakout condition: closes above base high, above 20W and 50W, high volume
    if not (signal.close > base_high and signal.close > s20[-1] and signal.close > e50[-1] and curr_vol_ratio >= min_ignition_vol_ratio and near_high >= 0.50):
        return None

    # Check that 20W and 50W are not divergent (>20% apart)
    ma_gap_pct = abs(s20[-1] - e50[-1]) / e50[-1] if e50[-1] > 0 else 0.0
    if ma_gap_pct > 0.20:
        return None

    invalidation = base_low
    trigger = signal.close
    stop_dist_pct = (trigger - invalidation) / trigger if trigger > 0 else 0.10
    chase_limit = trigger * 1.03

    grade = "A"
    if curr_vol_ratio >= 2.0 and base_range_pct <= 0.15:
        grade = "S"
    elif stop_dist_pct > 0.14:
        grade = "B"

    evidence = {
        "timeframe": "1w",
        "weekly_basis_date": signal.timestamp.date().isoformat(),
        "weekly_close": signal.close,
        "ema9w": round(e9[-1], 2),
        "sma20w": round(s20[-1], 2),
        "ema50w": round(e50[-1], 2),
        "base_weeks": base_bars_count,
        "base_range_pct": round(base_range_pct * 100, 1),
        "base_high": base_high,
        "base_low": base_low,
        "ignition_vol_ratio": round(curr_vol_ratio, 2),
        "stop_distance_pct": round(stop_dist_pct * 100, 1),
        "holding_target": "1개월 ~ 6개월 (중기 추세)",
        "trailing_rule": "주봉 9주선(EMA9W) 하향 이탈 시 트레일링 익절",
    }

    return Evaluation(
        symbol=symbol,
        strategy="#4_Weekly_Compression",
        stage="WEEKLY_COMPRESSION",
        grade=grade,
        signal_time=signal.timestamp,
        trigger=trigger,
        chase_limit=chase_limit,
        invalidation=invalidation,
        nearest_resistance=None,
        rr=None,
        reasons=[
            f"주봉 20주선/50주선 {base_bars_count}주간 변동성 수축({round(base_range_pct*100,1)}%) 후 대량 거래대금({round(curr_vol_ratio,2)}배) 상방 돌파",
            "스탠 와인스타인 Stage 2 대세 상승 초입 재점화",
        ],
        evidence=evidence,
    )
