from __future__ import annotations

from datetime import date
from statistics import median
from typing import Any, Sequence

from stock_scanner.indicators import atr, ema, sma
from stock_scanner.models import Bar, Evaluation, Symbol
from stock_scanner.strategies.common import (
    activity_value as _activity,
    bullish_body_share as _body_share,
    check_175m_ma_alignment,
    close_location as _close_location,
    nearest_resistance,
    reward_risk,
)


def _rising_daily_trend(
    signal_index: int, slope_bars: int, rows: Sequence[Bar],
    ema9: Sequence[float | None], sma20: Sequence[float | None],
    ema50: Sequence[float | None],
) -> bool:
    """Validate the completed-daily trend without unsafe list indexing."""
    prior_index = signal_index - slope_bars
    if slope_bars < 1 or prior_index < 0:
        return False
    values = (
        ema9[signal_index], sma20[signal_index], ema50[signal_index],
        ema9[prior_index], sma20[prior_index], ema50[prior_index],
    )
    if any(value is None for value in values):
        return False
    current_e9, current_s20, current_e50, prior_e9, prior_s20, prior_e50 = values
    return bool(
        rows[signal_index].close > current_e9 > current_s20 > current_e50
        and current_e9 >= prior_e9
        and current_s20 > prior_s20
        and current_e50 > prior_e50
    )


def _pullback_holds_support(
    rows: Sequence[Bar], sma20: Sequence[float | None],
    atr14: Sequence[float | None], start: int, end: int, buffer_atr: float,
) -> bool:
    """Require every completed pullback bar to hold its contemporaneous support."""
    for index in range(start, end):
        average = sma20[index]
        volatility = atr14[index]
        if average is None or volatility is None:
            return False
        if rows[index].low < float(average) - buffer_atr * float(volatility):
            return False
    return True


def _visible_resistance(
    history: Sequence[Bar], signal: Bar, impulse: Bar, allow_breakout: bool,
) -> float | None:
    """Return only a price level actually visible before the signal bar."""
    if allow_breakout and signal.close > impulse.high:
        return nearest_resistance(history, signal.high, lookback=60)
    return impulse.high


def evaluate(
    symbol: Symbol, daily: Sequence[Bar], config: dict[str, Any], session_date: date,
) -> Evaluation | None:
    """Find a completed-daily first pullback like JUSTEM's 2026-09 setup.

    The reference is encoded as general price/volume behaviour: a liquid
    breakout day, two to six quiet sessions holding the rising EMA9/SMA20
    zone, then a completed bullish daily recovery. No symbol or date
    exception is used, and the current session is never treated as complete.
    """
    rows = [
        row for row in daily
        if row.is_complete and row.timestamp.date() < session_date
    ]
    if not config.get("enabled", True) or len(rows) < 80:
        return None

    closes = [row.close for row in rows]
    e9 = ema(closes, 9)
    s20 = sma(closes, 20)
    e50 = ema(closes, 50)
    a14 = atr(rows, 14)
    signal_index = len(rows) - 1
    signal = rows[signal_index]
    if None in {e9[-1], s20[-1], e50[-1], a14[-1]}:
        return None
    atr_value = float(a14[-1])
    if atr_value <= 0:
        return None

    slope_bars = int(config.get("trend_slope_bars", 5))
    if not _rising_daily_trend(signal_index, slope_bars, rows, e9, s20, e50):
        return None

    is_175m_aligned = check_175m_ma_alignment(closes)
    if config.get("require_175m_ma_alignment", False) and not is_175m_aligned:
        return None

    minimum_pullback = int(config.get("minimum_pullback_bars", 2))
    maximum_pullback = int(config.get("maximum_pullback_bars", 6))
    breakout_lookback = int(config.get("breakout_lookback_bars", 10))
    volume_lookback = int(config.get("volume_lookback_bars", 20))
    minimum_impulse = float(config.get("minimum_impulse_pct", 0.05))
    maximum_impulse = float(config.get("maximum_impulse_pct", 0.35))
    minimum_impulse_volume = float(config.get("minimum_impulse_value_ratio", 1.50))
    minimum_impulse_body = float(config.get("minimum_impulse_body_share", 0.45))
    maximum_pullback_pct = float(config.get("maximum_pullback_pct", 0.12))
    maximum_contraction = float(config.get("maximum_pullback_value_ratio", 0.65))
    maximum_range_ratio = float(config.get("maximum_pullback_range_ratio", 0.75))
    support_buffer = float(config.get("sma20_support_buffer_atr", 0.25))

    matched: dict[str, Any] | None = None
    first_impulse = max(volume_lookback, signal_index - maximum_pullback - 1)
    last_impulse = signal_index - minimum_pullback
    for impulse_index in reversed(range(first_impulse, last_impulse)):
        pullback = rows[impulse_index + 1:signal_index]
        if not minimum_pullback <= len(pullback) <= maximum_pullback:
            continue
        impulse = rows[impulse_index]
        prior_start = max(0, impulse_index - breakout_lookback)
        prior = rows[prior_start:impulse_index]
        volume_base = rows[max(0, impulse_index - volume_lookback):impulse_index]
        if len(prior) < breakout_lookback or len(volume_base) < volume_lookback:
            continue
        prior_low = min(row.low for row in prior)
        prior_high = max(row.high for row in prior)
        if prior_low <= 0:
            continue
        impulse_pct = impulse.high / prior_low - 1.0
        base_activity = median(_activity(row) for row in volume_base)
        if base_activity <= 0:
            continue
        impulse_activity = _activity(impulse)
        if impulse_activity <= 0:
            continue
        impulse_volume_ratio = impulse_activity / base_activity
        if not (
            impulse.close > impulse.open
            and impulse.high > prior_high
            and minimum_impulse <= impulse_pct <= maximum_impulse
            and impulse_volume_ratio >= minimum_impulse_volume
            and _body_share(impulse) >= minimum_impulse_body
        ):
            continue

        pullback_low = min(row.low for row in pullback)
        pullback_high = max(row.high for row in pullback)
        pullback_activity = median(_activity(row) for row in pullback)
        if pullback_activity <= 0:
            continue
        contraction_ratio = pullback_activity / impulse_activity
        range_ratio = median(row.high - row.low for row in pullback) / (
            impulse.high - impulse.low
        ) if impulse.high > impulse.low else float("inf")
        pullback_pct = max(0.0, impulse.close - pullback_low) / impulse.close
        pullback_support_held = _pullback_holds_support(
            rows, s20, a14, impulse_index + 1, signal_index, support_buffer,
        )
        if not (
            pullback_high <= impulse.high
            and pullback_low >= prior_low
            and pullback_support_held
            and pullback_pct <= maximum_pullback_pct
            and contraction_ratio <= maximum_contraction
            and range_ratio <= maximum_range_ratio
        ):
            continue

        signal_activity_ratio = _activity(signal) / pullback_activity
        ema9_extension_atr = (signal.close - float(e9[-1])) / atr_value
        allow_breakout = bool(config.get("allow_impulse_breakout", False))
        if not allow_breakout and signal.high > impulse.high:
            continue

        if not (
            signal.close > signal.open
            and signal.close > rows[-2].close
            and signal.high > rows[-2].high
            and signal.close > float(e9[-1])
            and _close_location(signal) >= float(config.get("minimum_signal_close_location", 0.35))
            and signal_activity_ratio >= float(config.get("minimum_signal_value_ratio", 1.0))
            and ema9_extension_atr <= float(config.get("maximum_ema9_extension_atr", 0.75))
        ):
            continue

        stop = pullback_low - float(config.get("stop_atr_buffer", 0.15)) * atr_value
        if stop <= 0 or stop >= signal.close:
            continue
        # An open-air breakout has no observed overhead resistance; never
        # manufacture a 2R target and report it as chart structure.
        resistance = _visible_resistance(rows[:-1], signal, impulse, allow_breakout)
        rr = reward_risk(signal.close, stop, resistance)
        minimum_rr = float(config.get("minimum_rr", 1.50))
        stop_distance = (signal.close - stop) / signal.close
        if (
            (rr is not None and rr < minimum_rr)
            or stop_distance > float(config.get("maximum_stop_distance_pct", 0.08))
        ):
            continue

        chase_limit = signal.close + float(config.get("maximum_chase_atr", 0.50)) * atr_value
        if resistance is not None:
            rr_ceiling = (resistance + minimum_rr * stop) / (1 + minimum_rr)
            chase_limit = min(chase_limit, rr_ceiling)
        strong = (
            impulse_volume_ratio >= float(config.get("s_grade_impulse_value_ratio", 2.0))
            and contraction_ratio <= float(config.get("s_grade_contraction_ratio", 0.40))
            and rr is not None
            and rr >= float(config.get("s_grade_minimum_rr", 2.0))
        )
        matched = {
            "impulse": impulse,
            "pullback": pullback,
            "pullback_low": pullback_low,
            "impulse_pct": impulse_pct,
            "impulse_volume_ratio": impulse_volume_ratio,
            "contraction_ratio": contraction_ratio,
            "range_ratio": range_ratio,
            "pullback_pct": pullback_pct,
            "signal_activity_ratio": signal_activity_ratio,
            "ema9_extension_atr": ema9_extension_atr,
            "stop": stop,
            "resistance": resistance,
            "rr": rr,
            "chase_limit": chase_limit,
            "grade": "S" if strong else "A",
        }
        break

    if matched is None:
        return None

    impulse = matched["impulse"]
    pullback = matched["pullback"]
    return Evaluation(
        symbol=symbol,
        strategy="#2 일봉 주도봉 눌림",
        stage="DAILY_WATCH",
        grade=matched["grade"],
        signal_time=signal.timestamp,
        # This scanner recommends after the daily recovery candle closes.  Its
        # close is therefore the reproducible reference price; the following
        # session must still remain below ``chase_limit``.
        trigger=signal.close,
        chase_limit=matched["chase_limit"],
        invalidation=matched["stop"],
        nearest_resistance=matched["resistance"],
        rr=matched["rr"],
        reasons=[
            "일봉 EMA9 > SMA20 > EMA50 상승",
            "대량 거래 주도봉의 전고 돌파",
            "2~6거래일 거래량·변동폭 수축",
            "EMA9~SMA20 지지 후 양봉 회복",
        ] + (["175분봉 슈퍼 정배열(EMA9>SMA20>EMA50>SMA200) 지지"] if is_175m_aligned else []),
        evidence={
            "daily_basis_date": signal.timestamp.date().isoformat(),
            "daily_close": signal.close,
            "ema9": e9[-1],
            "sma20": s20[-1],
            "ema50": e50[-1],
            "atr14": atr_value,
            "is_175m_aligned": is_175m_aligned,
            "impulse_date": impulse.timestamp.date().isoformat(),
            "impulse_high": impulse.high,
            "impulse_pct": matched["impulse_pct"] * 100,
            "impulse_value_ratio": matched["impulse_volume_ratio"],
            "pullback_start": pullback[0].timestamp.date().isoformat(),
            "pullback_end": pullback[-1].timestamp.date().isoformat(),
            "pullback_bars": len(pullback),
            "pullback_low": matched["pullback_low"],
            "pullback_pct": matched["pullback_pct"] * 100,
            "contraction_ratio": matched["contraction_ratio"],
            "range_ratio": matched["range_ratio"],
            "signal_value_ratio": matched["signal_activity_ratio"],
            "resistance_status": "OPEN_AIR" if matched["resistance"] is None else "OBSERVED",
            "ema9_extension_atr": matched["ema9_extension_atr"],
            "stop_distance_pct": (signal.close - matched["stop"]) / signal.close * 100,
            "value_quality": "daily_close_x_volume_estimate",
        },
    )
