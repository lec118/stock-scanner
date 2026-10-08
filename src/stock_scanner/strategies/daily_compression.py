"""Daily #4: elevated trend, EMA50 reset, quiet base, then re-ignition.

This adapts the live bot's ZETA/RENDER-style structure to completed KRX or US
daily bars. It produces recommendations only; it does not submit orders.
"""
from __future__ import annotations

import math
from datetime import date
from statistics import median
from typing import Any, Sequence

from stock_scanner.indicators import atr, ema, sma
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import (
    activity_value, bullish_body_share, check_175m_ma_alignment,
    close_location, nearest_resistance, reward_risk,
)

STAGE = "DAILY_COMPRESSION_WATCH"


def _optional_fraction(config: dict[str, Any], key: str) -> float | None:
    """Return a configured fraction, rejecting malformed or non-finite limits."""
    value = config.get(key)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid {key}")
    result = float(value)
    if not math.isfinite(result) or not 0 <= result <= 1:
        raise ValueError(f"Invalid {key}")
    return result


def evaluate(
    symbol: Symbol, daily: Sequence[Bar], config: dict[str, Any], session_date: date,
) -> Evaluation | None:
    """Find a completed daily reclaim after a genuine EMA50-base reset."""
    if not config.get("enabled", False):
        return None
    rows = [row for row in daily if row.is_complete and row.timestamp.date() < session_date]
    if len(rows) < 80:
        return None

    try:
        max_candle_gap = _optional_fraction(config, "max_candle_sma20_gap_pct")
        min_signal_change = _optional_fraction(config, "min_signal_change_pct")
        max_signal_change = _optional_fraction(config, "max_signal_change_pct")
        max_vol_dry = _optional_fraction(config, "max_vol_dry_ratio")
        min_consec_bull = config.get("min_consec_bull_bars", 0)
        if type(min_consec_bull) is not int:
            return None
        if (min_consec_bull < 0 or min_consec_bull > len(rows)
                or (min_signal_change is not None and max_signal_change is not None
                    and min_signal_change > max_signal_change)):
            return None
    except (TypeError, ValueError, OverflowError):
        return None

    closes = [row.close for row in rows]
    ema9, sma20, ema50, atr14 = ema(closes, 9), sma(closes, 20), ema(closes, 50), atr(rows, 14)
    signal = rows[-1]
    volatility = atr14[-1]
    if (volatility is None or volatility <= 0 or
            None in (ema9[-1], ema9[-3], sma20[-1], ema50[-1], ema50[-6])):
        return None
    volatility = float(volatility)
    if not (
        signal.close > max(float(ema9[-1]), float(sma20[-1]), float(ema50[-1]))
        and float(ema9[-1]) > float(ema9[-3])
        and float(ema50[-1]) >= float(ema50[-6]) * float(config.get("minimum_ema50_slope_ratio", 0.995))
        and signal.close > signal.open
        and bullish_body_share(signal) >= float(config.get("minimum_signal_body_share", 0.55))
        and close_location(signal) >= float(config.get("minimum_signal_close_location", 0.80))
        and signal.high - signal.low <= float(config.get("maximum_signal_range_atr", 1.90)) * volatility
        and (signal.close - float(ema9[-1])) / volatility <= float(config.get("maximum_ema9_extension_atr", 1.5))
    ):
        return None

    is_175m_aligned = check_175m_ma_alignment(closes)
    if config.get("require_175m_ma_alignment", False) and not is_175m_aligned:
        return None

    signal_value = activity_value(signal)
    baseline_values = [activity_value(row) for row in rows[-21:-1]]
    if signal_value <= 0 or min(baseline_values) <= 0:
        return None
    volume_ratio = signal_value / median(baseline_values)
    if volume_ratio < float(config.get("minimum_signal_value_ratio", 1.8)):
        return None
    prior_high = max(row.high for row in rows[-16:-1])
    if signal.high < prior_high - float(config.get("maximum_high_gap_atr", 3.0)) * volatility:
        return None
    maximum_extension_pct = float(config.get("maximum_extension_pct", 0.03))
    if not math.isfinite(maximum_extension_pct) or not 0 <= maximum_extension_pct <= 0.20:
        return None
    max_extension_price = prior_high * (1.0 + maximum_extension_pct)
    if signal.close > max_extension_price:
        return None

    min_bars = int(config.get("minimum_compression_bars", 4))
    max_bars = int(config.get("maximum_compression_bars", 15))
    if not 3 <= min_bars <= max_bars <= 20:
        return None

    max_ma_gap = config.get("max_ma_gap_pct")
    if max_ma_gap is not None:
        ma_gap = abs(float(ema9[-1]) - float(sma20[-1])) / float(sma20[-1])
        if ma_gap > float(max_ma_gap):
            return None

    # Daily analogue of the bot's moving-average extension guard.
    candle_sma20_gap = (signal.close - float(sma20[-1])) / float(sma20[-1])
    if max_candle_gap is not None and candle_sma20_gap > max_candle_gap:
        return None

    # Daily EMA9 >= SMA20 alignment, if enabled by the market configuration.
    consec_bull_bars = 0
    for i in range(len(rows) - 1, -1, -1):
        if ema9[i] is not None and sma20[i] is not None and float(ema9[i]) >= float(sma20[i]):
            consec_bull_bars += 1
        else:
            break
    if consec_bull_bars < min_consec_bull:
        return None

    # Filter both exhaustion gaps and signals with insufficient daily movement.
    prev_close = rows[-2].close if len(rows) >= 2 else signal.open
    signal_change_pct = (signal.close - prev_close) / prev_close if prev_close > 0 else 0.0
    if min_signal_change is not None and signal_change_pct < min_signal_change:
        return None
    if max_signal_change is not None and signal_change_pct > max_signal_change:
        return None

    min_reset_gap = float(config.get("minimum_reset_ema50_gap", -0.025))
    max_reset_gap = float(config.get("maximum_reset_ema50_gap", 0.0075))
    allow_sma20 = bool(config.get("allow_sma20_reset", False))

    candidates: list[tuple[float, int, str]] = []
    for index in range(len(rows) - max_bars - 1, len(rows) - min_bars):
        ref_targets = [("ema50", ema50[index])]
        if allow_sma20 and sma20[index] is not None:
            ref_targets.append(("sma20", sma20[index]))

        for ref_name, reference in ref_targets:
            if reference is None:
                continue
            gap = rows[index].low / float(reference) - 1
            prior = rows[index - 6:index]
            ref_series = ema50 if ref_name == "ema50" else sma20
            elevated = (
                sum(row.close > float(ref_series[index - 6 + offset])
                    for offset, row in enumerate(prior)
                    if ref_series[index - 6 + offset] is not None) >= 2
                and max(row.high for row in prior) >= float(reference) +
                float(config.get("minimum_prior_elevation_atr", 0.75)) * volatility
            )
            if min_reset_gap <= gap <= max_reset_gap and elevated:
                candidates.append((gap, index, ref_name))
    if not candidates:
        return None

    # A deeper test is the structural reset, not mere MA proximity.
    _, reset_index, ref_name = min(candidates, key=lambda c: c[0])
    base = rows[reset_index:-1]
    base_values = [activity_value(row) for row in base]
    if min(base_values) <= 0:
        return None
    base_high = max(row.high for row in base)
    base_low = min(row.low for row in base)
    base_range_atr = (base_high - base_low) / volatility
    base_recent_value = median(base_values[-3:])
    contraction = base_recent_value / signal_value

    # Compare base turnover against the observed pre-reset impulse peak.
    dry_down_ratio = None
    prior_peak_values = [activity_value(row) for row in rows[max(0, reset_index - 6):reset_index + 1]]
    peak_prior = max(prior_peak_values, default=0.0)
    if peak_prior > 0:
        dry_down_ratio = base_recent_value / peak_prior
    if max_vol_dry is not None and (
        dry_down_ratio is None or dry_down_ratio > max_vol_dry
    ):
        return None

    if not (
        base_range_atr <= float(config.get("maximum_compression_range_atr", 3.5))
        and contraction <= float(config.get("maximum_contraction_ratio", 0.70))
        and base_low >= rows[reset_index].low - float(config.get("support_buffer_atr", 1.0)) * volatility
        and signal.close > base[-1].high
    ):
        return None

    stop = signal.low - float(config.get("stop_buffer_atr", 0.10)) * volatility
    if stop <= 0 or stop >= signal.close:
        return None
    stop_distance = (signal.close - stop) / signal.close
    if stop_distance > float(config.get("maximum_stop_distance_pct", 0.08)):
        return None
    resistance = nearest_resistance(rows[:-1], signal.close, lookback=60)
    rr = reward_risk(signal.close, stop, resistance)
    if rr is not None and rr < float(config.get("minimum_visible_rr", 1.2)):
        return None
    chase_limit = min(
        signal.close + float(config.get("maximum_chase_atr", 0.5)) * volatility,
        signal.close * (1 + float(config.get("maximum_chase_pct", 0.03))),
        max_extension_price,
    )
    strong = (
        volume_ratio >= float(config.get("s_grade_signal_value_ratio", 2.0))
        and contraction <= float(config.get("s_grade_contraction_ratio", 0.45))
        and stop_distance <= float(config.get("s_grade_maximum_stop_distance_pct", 0.05))
    )
    ref_label = "SMA20" if ref_name == "sma20" else "EMA50"
    return Evaluation(
        symbol=symbol, strategy=f"#4 일봉 {ref_label} 재점화", stage=STAGE,
        grade="S" if strong else "A", signal_time=signal.timestamp,
        trigger=signal.close, chase_limit=chase_limit, invalidation=stop,
        nearest_resistance=resistance, rr=rr,
        reasons=[f"선행 상승 후 {ref_label} 부근 재시험", "거래량 수축을 동반한 지지", "확정 일봉 재점화"] + (["175분봉 슈퍼 정배열(EMA9>SMA20>EMA50>SMA200) 지지"] if is_175m_aligned else []),
        evidence={
            "daily_basis_date": signal.timestamp.date().isoformat(),
            "daily_close": signal.close,
            "ema9": ema9[-1], "sma20": sma20[-1], "ema50": ema50[-1],
            "atr14": volatility,
            "is_175m_aligned": is_175m_aligned,
            "reset_date": rows[reset_index].timestamp.date().isoformat(),
            "reset_low": rows[reset_index].low,
            "reset_reference_line": ref_label,
            "reset_reference": (sma20 if ref_name == "sma20" else ema50)[reset_index],
            "reset_ema50": ema50[reset_index],
            "prior_high": prior_high,
            "maximum_extension_pct": maximum_extension_pct * 100,
            "max_extension_price": max_extension_price,
            "compression_start": base[0].timestamp.date().isoformat(),
            "compression_end": base[-1].timestamp.date().isoformat(),
            "compression_bars": len(base),
            "compression_high": base_high, "compression_low": base_low,
            "compression_range_atr": base_range_atr,
            "contraction_ratio": contraction,
            "signal_value_ratio": volume_ratio,
            "stop_distance_pct": stop_distance * 100,
            "candle_sma20_gap_pct": round(candle_sma20_gap * 100, 2),
            "signal_change_pct": round(signal_change_pct * 100, 2),
            "consec_bull_bars": consec_bull_bars,
            "vol_dry_ratio": round(dry_down_ratio, 3) if dry_down_ratio is not None else None,
            "value_quality": (signal.value_quality if signal.activity_value is not None
                              else "daily_close_x_volume_estimate"),
        },
    )
