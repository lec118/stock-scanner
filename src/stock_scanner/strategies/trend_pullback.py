from __future__ import annotations

from statistics import fmean, median
from typing import Any, Sequence

from stock_scanner.indicators import atr, ema, sma
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import reward_risk


def _mean_activity(rows: Sequence[Bar]) -> float | None:
    values = [row.activity_value for row in rows if row.activity_value is not None]
    return fmean(values) if values else None


def _turnover_ratio(rows: Sequence[Bar], lookback: int = 20) -> float | None:
    if len(rows) < lookback + 1 or rows[-1].activity_value is None:
        return None
    prior = [row for row in rows[:-1] if row.activity_value is not None]
    same_slot = [row.activity_value for row in prior
                 if row.timestamp.time() == rows[-1].timestamp.time()]
    # Korean equities have a strong intraday U-shaped turnover curve. Once
    # three prior sessions exist, compare the same 15m slot; otherwise use the
    # robust rolling median while the local store warms up.
    baseline = same_slot[-5:] if len(same_slot) >= 3 else [
        row.activity_value for row in prior[-lookback:]
    ]
    if len(baseline) < (3 if len(same_slot) >= 3 else lookback) or median(baseline) <= 0:
        return None
    return rows[-1].activity_value / median(baseline)


def _body_share(row: Bar) -> float:
    width = row.high - row.low
    return max(0.0, row.close - row.open) / width if width > 0 else 0.0


def _confirmed_rebound(
    rows: Sequence[Bar], index: int, trough: int, ema9: float,
    minimum_turnover_ratio: float,
) -> tuple[bool, float | None, float]:
    previous = rows[trough:index]
    ratio = _turnover_ratio(rows[:index + 1])
    if not previous:
        return False, ratio, 0.0
    row = rows[index]
    local_high = max(item.high for item in previous)
    return (
        row.close > row.open
        and row.close > local_high
        and row.close > ema9
        and ratio is not None
        and ratio >= minimum_turnover_ratio,
        ratio,
        local_high,
    )


def _nearest_average(low: float, values: dict[str, float], atr_value: float) -> tuple[str, float]:
    name = min(values, key=lambda key: abs(low - values[key]))
    return name, (low - values[name]) / atr_value


def _weakening_evidence(
    correction: Sequence[Bar], impulse_rows: Sequence[Bar],
    contraction_limit: float,
) -> tuple[dict[str, bool], float | None]:
    impulse_value = _mean_activity(impulse_rows)
    correction_value = _mean_activity(correction)
    contraction = (
        correction_value / impulse_value
        if impulse_value and correction_value is not None else None
    )
    bearish = [row.open - row.close for row in correction if row.close < row.open]
    ranges = [row.high - row.low for row in correction]
    split = max(1, len(ranges) // 2)
    evidence = {
        "volume_contracting": contraction is not None and contraction <= contraction_limit,
        "bearish_body_contracting": len(bearish) >= 2 and bearish[-1] <= bearish[0],
        "range_contracting": (
            len(ranges) >= 2
            and fmean(ranges[-split:]) <= fmean(ranges[:split])
        ),
        "low_stabilizing": (
            len(correction) >= 3
            and min(row.low for row in correction[-2:])
            >= min(row.low for row in correction[:-2])
        ),
        "closing_recovery": (
            len(correction) >= 2 and correction[-1].close > correction[-2].close
        ),
    }
    return evidence, contraction


def _trend_structure(
    hourly: Sequence[Bar], config: dict[str, Any],
    ema9: float, sma20: float, ema50: float, atr_value: float,
) -> tuple[dict[str, Any] | None, str]:
    min_bars = int(config.get("minimum_pullback_bars", 1))
    max_bars = int(config.get("maximum_pullback_bars", 6))
    impulse_lookback = int(config.get("impulse_lookback_bars", 12))
    minimum_impulse = float(config.get("minimum_impulse_pct", 0.04))
    maximum_impulse = float(config.get("maximum_impulse_pct", 0.12))
    minimum_retrace = float(config.get("minimum_retrace_fraction", 0.10))
    maximum_retrace = float(config.get("maximum_retrace_fraction", 0.80))
    minimum_pullback_atr = float(config.get("minimum_pullback_atr", 0.50))
    sideways_bars = int(config.get("sideways_minimum_bars", 3))
    sideways_range_atr = float(config.get("sideways_maximum_range_atr", 1.75))
    contraction_limit = float(config.get("contraction_max_ratio", 0.85))
    support_buffer_atr = float(config.get("support_break_buffer_atr", 0.10))

    rejection = "IMPULSE_RANGE"
    first_peak = max(impulse_lookback, len(hourly) - max_bars - 1)
    last_peak = len(hourly) - min_bars
    for peak_index in reversed(range(first_peak, last_peak)):
        correction = hourly[peak_index + 1:]
        if not min_bars <= len(correction) <= max_bars:
            continue
        peak = hourly[peak_index]
        if any(row.high > peak.high for row in correction):
            rejection = "PULLBACK_HIGH_RECLAIMED"
            continue
        impulse_start = max(0, peak_index - impulse_lookback)
        impulse_low_index = min(
            range(impulse_start, peak_index), key=lambda index: hourly[index].low,
        )
        impulse_low = hourly[impulse_low_index].low
        impulse_pct = peak.high / impulse_low - 1
        if not minimum_impulse <= impulse_pct <= maximum_impulse:
            continue
        trough_offset = min(range(len(correction)), key=lambda index: correction[index].low)
        trough_index = peak_index + 1 + trough_offset
        pullback_low = hourly[trough_index].low
        impulse_range = peak.high - impulse_low
        retrace = (peak.high - pullback_low) / impulse_range
        if not minimum_retrace <= retrace <= maximum_retrace:
            rejection = "PULLBACK_RETRACE_RANGE"
            continue
        if pullback_low < impulse_low - support_buffer_atr * atr_value:
            rejection = "PULLBACK_MAJOR_SUPPORT_BROKEN"
            continue
        decline = (peak.high - pullback_low) / atr_value >= minimum_pullback_atr
        sideways = (
            len(correction) >= sideways_bars
            and (max(row.high for row in correction) - min(row.low for row in correction))
            <= sideways_range_atr * atr_value
        )
        if not decline and not sideways:
            rejection = "NO_ACTUAL_PULLBACK"
            continue
        pullback_type = "DECLINING" if decline else "SIDEWAYS"
        impulse_rows = hourly[max(impulse_low_index, peak_index - 3):peak_index + 1]
        evidence, contraction = _weakening_evidence(
            correction, impulse_rows, contraction_limit,
        )
        if pullback_type == "DECLINING":
            accepted = evidence["volume_contracting"] and sum(
                value for key, value in evidence.items() if key != "volume_contracting"
            ) >= 1
        else:
            accepted = evidence["volume_contracting"] and evidence["range_contracting"]
        if not accepted:
            rejection = "SELLING_PRESSURE_NOT_WEAKENING"
            continue
        ma_values = {"EMA9": ema9, "SMA20": sma20, "EMA50": ema50}
        nearest_ma, ma_distance_atr = _nearest_average(
            pullback_low, ma_values, atr_value,
        )
        return {
            "peak_index": peak_index,
            "peak_time": peak.timestamp.isoformat(),
            "peak_high": peak.high,
            "impulse_low": impulse_low,
            "impulse_low_time": hourly[impulse_low_index].timestamp.isoformat(),
            "pullback_index": trough_index,
            "pullback_low": pullback_low,
            "pullback_time": hourly[trough_index].timestamp.isoformat(),
            "_pullback_timestamp": hourly[trough_index].timestamp,
            "pullback_type": pullback_type,
            "retrace_fraction": retrace,
            "impulse_pct": impulse_pct,
            "contraction_ratio": contraction,
            "weakening_evidence": evidence,
            "nearest_ma": nearest_ma,
            "ma_distance_atr": ma_distance_atr,
            "ma_values": ma_values,
        }, "MATCHED"
    return None, rejection


def evaluate(
    symbol: Symbol, hourly: Sequence[Bar], fifteen: Sequence[Bar],
    config: dict[str, Any],
) -> Evaluation | None:
    """Find a structural 1h pullback and confirm its first closed 15m rebound."""
    hourly = [row for row in hourly if row.is_complete and not row.is_short_session_bar]
    fifteen = [row for row in fifteen
               if row.is_complete and not row.contains_closing_auction]
    if len(hourly) < 55 or len(fifteen) < 22:
        return None
    closes = [row.close for row in hourly]
    e9, s20, e50, a14 = ema(closes, 9), sma(closes, 20), ema(closes, 50), atr(hourly, 14)
    if None in {e9[-1], s20[-1], e50[-1], a14[-1]}:
        return None
    slope_bars = int(config.get("trend_slope_bars", 3))
    if not (
        hourly[-1].close > e9[-1] > s20[-1] > e50[-1]
        and s20[-1] > s20[-1 - slope_bars]
        and e50[-1] > e50[-1 - slope_bars]
    ):
        return None

    structure, rejection = _trend_structure(
        hourly, config, e9[-1], s20[-1], e50[-1], a14[-1],
    )
    if structure is None:
        return None
    start = next((index for index, row in enumerate(fifteen)
                  if row.timestamp >= structure["_pullback_timestamp"]), None)
    if start is None:
        return None
    trough = min(range(start, len(fifteen)), key=lambda index: fifteen[index].low)
    if trough == len(fifteen) - 1:
        return None
    confirmation_bars = len(fifteen) - trough - 1
    if confirmation_bars > int(config.get("maximum_confirmation_bars", 8)):
        return None
    trigger = fifteen[-1]
    minimum_turnover = float(config.get("bounce_min_value_ratio", 1.30))
    # The contract is the first qualified rebound after this structural low.
    # A later candle cannot recycle a breakout that the scanner already saw.
    if any(_confirmed_rebound(fifteen, index, trough, e9[-1], minimum_turnover)[0]
           for index in range(trough + 1, len(fifteen) - 1)):
        return None
    confirmed, turnover_ratio, local_high = _confirmed_rebound(
        fifteen, len(fifteen) - 1, trough, e9[-1], minimum_turnover,
    )
    if turnover_ratio is None:
        return None
    body_share = _body_share(trigger)
    stage = "ENTRY_CONFIRMED" if confirmed else "CANDIDATE"

    refined_low = fifteen[trough].low
    stop = refined_low - float(config.get("stop_atr_buffer", 0.15)) * a14[-1]
    if stop <= 0 or stop >= trigger.close:
        return None
    recovery_ceiling = refined_low + float(config.get("max_recovery_fraction", 0.67)) * (
        structure["peak_high"] - refined_low
    )
    ema9_ceiling = e9[-1] + float(config.get("maximum_ema9_extension_atr", 0.75)) * a14[-1]
    resistance = structure["peak_high"]
    rr = reward_risk(trigger.close, stop, resistance)
    normal_rr = float(config.get("minimum_rr", 1.50))
    strong_attack = (
        confirmed
        and turnover_ratio >= float(config.get("strong_attack_min_value_ratio", 1.80))
        and body_share >= float(config.get("strong_attack_min_body_share", 0.85))
    )
    required_rr = (
        float(config.get("strong_attack_minimum_rr", 1.00))
        if strong_attack else normal_rr
    )
    rr_ceiling = (
        (resistance + required_rr * stop) / (1 + required_rr)
        if resistance > stop else stop
    )
    chase_limit = min(recovery_ceiling, ema9_ceiling, rr_ceiling)
    if confirmed and (
        rr is None or rr < required_rr or trigger.close > chase_limit
    ):
        return None

    reasons = [
        "1h 가격 > EMA9 > SMA20 > EMA50",
        f"{structure['pullback_type']} 구조적 눌림",
        "조정 매도압력 약화",
        "15m 국지 고점·EMA9 돌파" if confirmed else "15m 반등 확인 대기",
    ]
    if strong_attack:
        reasons.append("강한 거래대금 장대양봉의 저항 공격")
    public_structure = {
        key: value for key, value in structure.items() if not key.startswith("_")
    }
    return Evaluation(
        symbol=symbol, strategy="#2 추세 눌림목", stage=stage, grade=None,
        signal_time=trigger.timestamp, trigger=trigger.close,
        chase_limit=chase_limit, invalidation=stop,
        nearest_resistance=resistance, rr=rr, reasons=reasons,
        evidence={
            **public_structure,
            "pullback_low": refined_low,
            "pullback_low_time": fifteen[trough].timestamp.isoformat(),
            "local_high": local_high,
            "ema9": e9[-1], "sma20": s20[-1], "ema50": e50[-1],
            "ema9_extension_atr": (trigger.close - e9[-1]) / a14[-1],
            "bounce_value_ratio": turnover_ratio,
            "bounce_body_share": body_share,
            "required_rr": required_rr,
            "strong_resistance_attack": strong_attack,
            "structure_rejection": rejection,
            "value_quality": trigger.value_quality,
        },
    )
