"""Daily #3: Wyckoff Spring Reversal (와이코프 스프링 지지선 재탈환 반전).

Captures a classic Wyckoff Phase C shakeout/spring:
1. Overall trend holds bullish cascade (175m EMA9 > SMA20 > EMA50 > SMA200).
2. Price temporarily breaches/dips below contemporaneous support (SMA20 or EMA50)
   within the last 1 to 4 sessions, shaking out weak retail stops.
3. The signal bar reclaims the support level with a strong bullish candle
   and expanding volume.
4. Stop is placed tightly just below the spring low, delivering exceptional R:R.
"""
from __future__ import annotations

import math
from datetime import date
from statistics import median
from typing import Any, Sequence

from stock_scanner.indicators import atr, ema, sma
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import (
    activity_value,
    bullish_body_share,
    check_175m_ma_alignment,
    close_location,
    nearest_resistance,
    reward_risk,
)

STAGE = "DAILY_SPRING"
STRATEGY_NAME = "#3 일봉 와이코프 스프링"


def evaluate(
    symbol: Symbol, daily: Sequence[Bar], config: dict[str, Any], session_date: date,
) -> Evaluation | None:
    if not config.get("enabled", True):
        return None

    rows = [row for row in daily if row.is_complete and row.timestamp.date() < session_date]
    if len(rows) < 80:
        return None

    closes = [row.close for row in rows]
    signal_index = len(rows) - 1
    signal = rows[signal_index]

    # 1. 175-min super cascade filter
    is_175m = check_175m_ma_alignment(closes)
    if config.get("require_175m_ma_alignment", True) and not is_175m:
        return None

    # 2. Indicators
    e9 = ema(closes, 9)
    s20 = sma(closes, 20)
    e50 = ema(closes, 50)
    a14 = atr(rows, 14)

    if None in (e9[-1], s20[-1], e50[-1], a14[-1]):
        return None

    volatility = float(a14[-1])
    if volatility <= 0:
        return None

    # Baseline support level to check: primary SMA20, secondary EMA50
    ref_name = "SMA20"
    ref_series = s20
    if config.get("allow_ema50_support", True) and s20[-1] and e50[-1]:
        # If signal reclaimed EMA50 after dipping below it
        if signal.close < float(s20[-1]) and signal.close >= float(e50[-1]):
            ref_name = "EMA50"
            ref_series = e50

    current_support = ref_series[-1]
    if current_support is None:
        return None

    # 3. Signal bar validation (The Reclaim Candle)
    if not (signal.close > signal.open):  # Must be a bullish recovery bar
        return None

    # Must reclaim the support line
    if signal.close < float(current_support):
        return None

    # Body share and close location
    min_body = float(config.get("minimum_signal_body_share", 0.40))
    min_close_loc = float(config.get("minimum_signal_close_location", 0.50))
    if bullish_body_share(signal) < min_body or close_location(signal) < min_close_loc:
        return None

    # Signal volume expansion vs baseline
    signal_act = activity_value(signal)
    baseline_acts = [activity_value(r) for r in rows[-21:-1] if activity_value(r) > 0]
    if signal_act <= 0 or not baseline_acts:
        return None
    vol_ratio = signal_act / median(baseline_acts)
    min_vol_ratio = float(config.get("minimum_signal_value_ratio", 1.25))
    if vol_ratio < min_vol_ratio:
        return None

    # 4. Spring shakeout detection: lookback 1 to 4 bars before signal
    lookback = int(config.get("spring_lookback_bars", 4))
    spring_found = False
    max_dip_atr = float(config.get("maximum_spring_dip_atr", 1.80))

    check_start = max(0, signal_index - lookback)
    for idx in range(check_start, signal_index):
        bar = rows[idx]
        sup = ref_series[idx]
        if sup is None:
            continue
        if bar.low < float(sup) or bar.close < float(sup):
            dip_distance = float(sup) - bar.low
            if dip_distance <= max_dip_atr * volatility:
                spring_found = True
                break

    if not spring_found:
        return None

    # 5. Risk, Invalidation & Target
    shakeout_window = rows[check_start:signal_index + 1]
    spring_low = min(r.low for r in shakeout_window)
    stop_buffer = volatility * float(config.get("stop_atr_buffer", 0.15))
    stop = spring_low - stop_buffer

    stop_distance_pct = (signal.close - stop) / signal.close
    max_stop_pct = float(config.get("maximum_stop_distance_pct", 0.08))
    if stop_distance_pct > max_stop_pct or stop_distance_pct <= 0:
        return None

    # Resistance and R:R
    prior_high = max(r.high for r in rows[max(0, signal_index - 30):signal_index])
    if prior_high > signal.close:
        resistance = prior_high
    else:
        visible = nearest_resistance(rows[:signal_index], signal.close)
        resistance = visible if (visible and visible > signal.close) else None
    rr = reward_risk(signal.close, stop, resistance)
    min_rr = float(config.get("minimum_rr", 1.50))
    if rr is None or rr < min_rr:
        return None

    # Chase limit
    chase_atr = float(config.get("maximum_chase_atr", 0.50))
    chase_pct = float(config.get("maximum_chase_pct", 0.03))
    chase_limit = min(signal.close + chase_atr * volatility, signal.close * (1 + chase_pct))

    # Grade
    s_grade_vol = float(config.get("s_grade_signal_value_ratio", 1.80))
    s_grade_stop = float(config.get("s_grade_maximum_stop_distance_pct", 0.05))
    s_grade_rr = float(config.get("s_grade_minimum_rr", 2.00))
    strong = vol_ratio >= s_grade_vol and stop_distance_pct <= s_grade_stop and rr >= s_grade_rr
    grade = "S" if strong else "A"

    return Evaluation(
        symbol=symbol,
        strategy=STRATEGY_NAME,
        stage=STAGE,
        grade=grade,
        signal_time=signal.timestamp,
        trigger=signal.close,
        chase_limit=chase_limit,
        invalidation=stop,
        nearest_resistance=resistance,
        rr=rr,
        reasons=[
            f"{ref_name} 지지선 페이크 이탈 (스프링 개미털기)",
            f"{ref_name} 위로 대량 거래 양봉 재탈환",
            f"타이트한 언더슈팅 손절폭 ({stop_distance_pct * 100:.1f}%)",
        ] + (["175분봉 슈퍼 정배열 지지"] if is_175m else []),
        evidence={
            "daily_basis_date": signal.timestamp.date().isoformat(),
            "daily_close": signal.close,
            "support_line": ref_name,
            "support_price": float(current_support),
            "spring_low": spring_low,
            "spring_dip_atr": (float(current_support) - spring_low) / volatility,
            "signal_value_ratio": vol_ratio,
            "stop_distance_pct": stop_distance_pct * 100,
            "is_175m_aligned": is_175m,
            "value_quality": (signal.value_quality if signal.activity_value is not None else "daily_close_x_volume_estimate"),
        },
    )
