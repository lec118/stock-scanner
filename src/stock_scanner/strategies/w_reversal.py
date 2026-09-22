from __future__ import annotations

from statistics import fmean
from typing import Any, Sequence

from stock_scanner.indicators import atr, rsi
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import (
    bullish_engulfing, bullish_rejection, local_lows, nearest_resistance,
    reward_risk, weakening_sell_pressure,
)


def evaluate(symbol: Symbol, hourly: Sequence[Bar], fifteen: Sequence[Bar], config: dict[str, Any]) -> Evaluation | None:
    hourly = [row for row in hourly if row.is_complete and not row.is_short_session_bar]
    fifteen = [row for row in fifteen if row.is_complete]
    if len(hourly) < 90 or len(fifteen) < 8:
        return None
    lows = local_lows(hourly[:-1])
    minimum_gap = int(config.get("minimum_l1_l2_bars", 6))
    maximum_gap = int(config.get("maximum_l1_l2_bars", 36))
    pairs = [(left, right) for left in lows for right in lows if minimum_gap <= right - left <= maximum_gap]
    if not pairs:
        return None
    a14 = atr(hourly, 14)
    closes = [row.close for row in hourly]
    r14 = rsi(closes, 14)
    for left, right in reversed(pairs):
        current_atr = a14[right]
        if not current_atr:
            continue
        l1, l2 = hourly[left], hourly[right]
        if abs(l2.low - l1.low) > current_atr * float(config.get("maximum_l2_distance_atr", 1.25)):
            continue
        neckline = max(row.high for row in hourly[left + 1:right])
        if neckline - max(l1.low, l2.low) < current_atr * float(config.get("minimum_neckline_atr", 1.0)):
            continue
        prior = hourly[max(0, left - int(config.get("prior_decline_max_bars", 168))):left]
        if len(prior) < int(config.get("prior_decline_min_bars", 72)):
            continue
        prior_high = max(row.high for row in prior)
        decline_atr = (prior_high - l1.low) / current_atr
        lower_half = l1.low <= min(row.low for row in prior) + (prior_high - min(row.low for row in prior)) * 0.30
        if decline_atr < 3.0 or not lower_half:
            continue
        signal_index = min(right + 1, len(hourly) - 1)
        signal = hourly[signal_index]
        previous = hourly[signal_index - 1]
        sweep = l2.low <= l1.low * 1.005 and signal.close > l1.low
        rejection = bullish_rejection(signal)
        engulfing = bullish_engulfing(previous, signal)
        pressure_weaker = weakening_sell_pressure(hourly, left, right)
        bullish_divergence = bool(r14[left] is not None and r14[right] is not None and l2.low <= l1.low and r14[right] > r14[left])
        values = [row.activity_value for row in hourly[max(0, signal_index - 20):signal_index] if row.activity_value]
        volume_ratio = signal.activity_value / fmean(values) if values and signal.activity_value else 0.0
        strong = sweep and (rejection or engulfing) and pressure_weaker and volume_ratio >= float(config.get("s_volume_ratio", 1.2))
        adequate = (rejection or engulfing or signal.close > previous.high) and pressure_weaker and volume_ratio >= float(config.get("a_volume_ratio", 1.0))
        if not (strong or adequate):
            continue
        grade = "S" if strong else "A"
        latest = fifteen[-1]
        trigger = signal.high
        if latest.low < signal.low:
            continue
        if grade == "S":
            confirmed = latest.high > trigger and latest.close <= trigger * (1 + float(config.get("maximum_chase_pct", 0.01)))
        else:
            recent = fifteen[-5:]
            micro_higher_low = min(row.low for row in recent[-2:]) > min(row.low for row in recent[:3])
            local_break = latest.close > max(row.high for row in recent[-4:-1])
            confirmed = micro_higher_low and local_break
        stage = "ENTRY_CONFIRMED" if confirmed else "CANDIDATE"
        stop = min(l2.low, signal.low) - current_atr * float(config.get("stop_atr_buffer", 0.15))
        resistance = min(neckline, nearest_resistance(hourly[:signal_index], latest.close) or neckline)
        rr = reward_risk(latest.close, stop, resistance)
        if stage == "ENTRY_CONFIRMED" and (rr is None or rr < float(config.get("minimum_rr", 1.5))):
            continue
        return Evaluation(
            symbol=symbol, strategy="#3 S/A W 2차 저점", stage=stage, grade=grade,
            signal_time=latest.timestamp, trigger=trigger,
            chase_limit=trigger * (1 + float(config.get("maximum_chase_pct", 0.01))),
            invalidation=stop, nearest_resistance=resistance, rr=rr,
            reasons=["선행 하락", "W 재시험", "L2 매도 압력 약화", "15m 구조 전환" if confirmed else "15m 확인 대기"],
            evidence={"l1": l1.low, "l1_time": l1.timestamp.isoformat(), "neckline": neckline,
                      "l2": l2.low, "l2_time": l2.timestamp.isoformat(), "sweep_reclaim": sweep,
                      "bullish_divergence": bullish_divergence, "signal_high": signal.high,
                      "signal_low": signal.low, "volume_ratio": volume_ratio, "value_quality": signal.value_quality},
        )
    return None
