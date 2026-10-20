"""Daily #5: Medium-Term Swing Track (Dried-Up Pullback Turn-Up & Higher-Low W).

Transplanted from T-Bot's `role_ema50_breakout_long.py` (#7 3-Step Sequence:
Ignition -> Dried-Volume Pullback -> Reclaim), `sma100_bounce.py` / `w_family.py`
(Higher-Low W double bottom on rising MA support), and `role_portfolio.py`
(2-Step Break-Even Ratchet: +2.0% 50% partial TP -> +0.3% BEP stop -> SMA20 runner).
"""
from __future__ import annotations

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
    detect_daily_vcp_breakout_ohlcv,
    has_pullback_distribution as _has_pullback_distribution,
    nearest_resistance,
    optional_fraction,
    reward_risk,
    upper_wick_ratio,
)

STAGE = "DAILY_MEDIUM_SWING"


def _find_dried_turnup(
    rows: Sequence[Bar],
    act_values: Sequence[float],
    ema9: Sequence[float | None],
    sma20: Sequence[float | None],
    config: dict[str, Any],
) -> dict[str, Any] | None:
    """Detect Pattern A: Ignition Spike -> Volume Dry-Up Pullback -> First Reclaim."""
    if not config.get("enable_dried_turnup", True):
        return None

    signal = rows[-1]
    s9 = float(ema9[-1]) if ema9[-1] is not None else None
    s20 = float(sma20[-1]) if sma20[-1] is not None else None
    if s9 is None or s20 is None or not (signal.close > s9 and signal.close >= s20 * 0.985):
        return None

    min_pb_bars = int(config.get("minimum_pullback_bars", 1))
    max_pb_bars = int(config.get("maximum_pullback_bars", 12))
    if not (1 <= min_pb_bars <= max_pb_bars <= 25):
        return None

    min_ign_body = float(optional_fraction(config, "minimum_ignition_body_pct", 0.035) or 0.035)
    min_ign_val_ratio = float(config.get("minimum_ignition_value_ratio", 1.8))
    max_vol_dry = float(optional_fraction(config, "max_vol_dry_ratio", 0.50) or 0.50)
    max_prev_dry = float(optional_fraction(config, "max_prev_bar_dry_ratio", 0.65) or 0.65)
    ign_hold_ratio = float(optional_fraction(config, "ignition_low_hold_ratio", 0.97, min_val=0.80, max_val=1.05) or 0.97)
    reject_dist = bool(config.get("reject_pullback_distribution", True))

    n = len(rows)
    start_offset = max(2, min_pb_bars + 1)
    end_offset = min(max_pb_bars + 1, n - 21)

    candidates: list[dict[str, Any]] = []
    for offset in range(start_offset, end_offset + 1):
        ign_idx = n - 1 - offset
        ign = rows[ign_idx]
        if ign.open <= 0 or ign.close <= ign.open:
            continue

        prev_c = rows[ign_idx - 1].close if ign_idx >= 1 else ign.open
        ign_body_pct = (ign.close - ign.open) / ign.open
        ign_chg_pct = (ign.close - prev_c) / prev_c if prev_c > 0 else ign_body_pct
        if max(ign_body_pct, ign_chg_pct) < min_ign_body:
            continue

        prior_vals = act_values[max(0, ign_idx - 20):ign_idx]
        if len(prior_vals) < 5 or min(prior_vals) <= 0:
            continue
        med_prior = median(prior_vals)
        ign_val = act_values[ign_idx]
        ign_val_ratio = ign_val / med_prior
        if ign_val_ratio < min_ign_val_ratio:
            continue

        pb_bars = rows[ign_idx + 1:-1]
        pb_vals = act_values[ign_idx + 1:-1]
        if len(pb_bars) < min_pb_bars:
            continue

        # Ensure pullback stayed within a consolidation envelope and didn't already break out
        if max(b.close for b in pb_bars) > ign.high * 1.03:
            continue

        if reject_dist and _has_pullback_distribution(rows, act_values, ign_idx + 1, n - 1, med_prior):
            continue

        min_dry_ratio = min(pb_vals) / ign_val if ign_val > 0 else 1.0
        prev_dry_ratio = act_values[-2] / ign_val if ign_val > 0 else 1.0
        if min_dry_ratio > max_vol_dry or prev_dry_ratio > max_prev_dry:
            continue

        pb_low = min(b.low for b in pb_bars)
        if pb_low < ign.low * ign_hold_ratio or signal.low < pb_low * 0.995:
            continue

        candidates.append({
            "pattern_type": "DRIED_TURNUP",
            "pattern_label": "수급건조 첫 턴업",
            "ignition_date": ign.timestamp.date().isoformat(),
            "ignition_close": ign.close,
            "ignition_low": ign.low,
            "ignition_change_pct": round(max(ign_body_pct, ign_chg_pct) * 100, 2),
            "ignition_value_ratio": round(ign_val_ratio, 2),
            "pullback_bars": len(pb_bars),
            "pullback_low": pb_low,
            "vol_dry_ratio": round(min_dry_ratio, 3),
            "prev_bar_dry_ratio": round(prev_dry_ratio, 3),
            "structural_low": min(signal.low, rows[-2].low, pb_low),
        })

    if not candidates:
        return None
    return min(candidates, key=lambda c: c["vol_dry_ratio"])


def _find_higher_low_w(
    rows: Sequence[Bar],
    act_values: Sequence[float],
    ema9: Sequence[float | None],
    sma20: Sequence[float | None],
    ema50: Sequence[float | None],
    config: dict[str, Any],
) -> dict[str, Any] | None:
    """Detect Pattern B: Bullish Higher-Low W Double Bottom on SMA20/EMA50 Support."""
    if not config.get("enable_higher_low_w", True):
        return None

    signal = rows[-1]
    prev = rows[-2]
    s9 = float(ema9[-1]) if ema9[-1] is not None else None
    if s9 is None or not (signal.close > prev.high and signal.close > s9):
        return None

    n = len(rows)
    r_idx = min(range(max(5, n - 3), n), key=lambda k: rows[k].low)
    r_low = rows[r_idx].low
    r_val = act_values[r_idx]

    s20_r = float(sma20[r_idx]) if sma20[r_idx] is not None else None
    e50_r = float(ema50[r_idx]) if ema50[r_idx] is not None else None
    min_sup_ratio = float(optional_fraction(config, "min_w_support_ratio", 0.965, min_val=0.85, max_val=1.05) or 0.965)
    max_sup_ratio = float(optional_fraction(config, "max_w_support_ratio", 1.035, min_val=0.95, max_val=1.15) or 1.035)

    support_label = None
    support_price = None
    if s20_r is not None and min_sup_ratio <= r_low / s20_r <= max_sup_ratio:
        support_label, support_price = "SMA20", s20_r
    elif e50_r is not None and min_sup_ratio <= r_low / e50_r <= max_sup_ratio:
        support_label, support_price = "EMA50", e50_r

    if support_label is None or support_price is None:
        return None

    min_span = int(config.get("min_w_span_bars", 5))
    max_span = int(config.get("max_w_span_bars", 28))
    if not (3 <= min_span <= max_span <= 50):
        return None

    min_hl_pct = float(optional_fraction(config, "min_higher_low_pct", -0.005, min_val=-0.10, max_val=0.20) or -0.005)
    max_hl_pct = float(optional_fraction(config, "max_higher_low_pct", 0.060, min_val=-0.05, max_val=0.25) or 0.060)
    min_crest_pct = float(optional_fraction(config, "min_crest_height_pct", 0.040) or 0.040)
    max_r_vol_ratio = float(optional_fraction(config, "max_right_trough_vol_ratio", 0.85) or 0.85)
    reject_dist = bool(config.get("reject_pullback_distribution", True))

    search_start = max(2, r_idx - max_span)
    search_end = r_idx - min_span
    for l_idx in range(search_end, search_start - 1, -1):
        if l_idx + 2 >= n:
            continue
        window = rows[l_idx - 2:l_idx + 3]
        l_low = rows[l_idx].low
        if l_low <= 0 or l_low > min(b.low for b in window):
            continue

        hl_pct = (r_low / l_low) - 1.0
        if not (min_hl_pct <= hl_pct <= max_hl_pct):
            continue

        middle = rows[l_idx + 1:r_idx]
        if not middle:
            continue
        crest_rel_idx = max(range(len(middle)), key=lambda m_i: middle[m_i].high)
        crest_idx = l_idx + 1 + crest_rel_idx
        neckline_high = middle[crest_rel_idx].high
        crest_pct = (neckline_high - r_low) / r_low if r_low > 0 else 0.0
        if crest_pct < min_crest_pct:
            continue

        prior_vals = act_values[max(0, l_idx - 20):l_idx]
        med_prior = median(prior_vals) if len(prior_vals) >= 5 else median(act_values[max(0, n - 21):n - 1])
        if reject_dist and _has_pullback_distribution(rows, act_values, crest_idx + 1, n - 1, med_prior):
            continue

        l_val = act_values[l_idx]
        if l_val <= 0:
            continue
        r_vol_ratio = r_val / l_val
        if r_vol_ratio > max_r_vol_ratio:
            continue

        return {
            "pattern_type": "HIGHER_LOW_W",
            "pattern_label": f"{support_label} 짝궁뎅이 W 쌍바닥",
            "w_support_line": support_label,
            "w_support_price": round(support_price, 2),
            "left_low_date": rows[l_idx].timestamp.date().isoformat(),
            "left_low": l_low,
            "right_low_date": rows[r_idx].timestamp.date().isoformat(),
            "right_low": r_low,
            "higher_low_pct": round(hl_pct * 100, 2),
            "neckline_high": neckline_high,
            "crest_height_pct": round(crest_pct * 100, 2),
            "right_left_vol_ratio": round(r_vol_ratio, 3),
            "vol_dry_ratio": round(r_vol_ratio, 3),
            "structural_low": min(signal.low, prev.low, r_low),
        }

    return None


def _find_vcp_breakout(
    rows: Sequence[Bar],
    act_values: Sequence[float],
    ema9: Sequence[float | None],
    sma20: Sequence[float | None],
    ema50: Sequence[float | None],
    sma200: Sequence[float | None],
    config: dict[str, Any],
) -> dict[str, Any] | None:
    """Detect Pattern C: Momentum Masters (Minervini/Ryan/Zanger/Ritchie II) VCP Tight Box Breakout."""
    if not config.get("enable_vcp_breakout", True):
        return None

    max_base_range = float(optional_fraction(config, "max_vcp_base_range_pct", 0.14) or 0.14)
    max_pivot_chase = float(optional_fraction(config, "max_vcp_pivot_chase_pct", 0.045) or 0.045)
    max_right_dry = float(optional_fraction(config, "max_vcp_right_dry_ratio", 0.80) or 0.80)
    min_brk_vol = float(config.get("min_vcp_breakout_vol_ratio", 1.35))
    min_prev_exp = float(config.get("min_vcp_prev_vol_expansion", 1.25))
    reject_dist = bool(config.get("reject_pullback_distribution", True))

    s200_last = float(sma200[-1]) if sma200[-1] is not None else None
    s200_prev20 = float(sma200[-21]) if len(sma200) >= 21 and sma200[-21] is not None else None

    return detect_daily_vcp_breakout_ohlcv(
        opens=[r.open for r in rows],
        highs=[r.high for r in rows],
        lows=[r.low for r in rows],
        closes=[r.close for r in rows],
        vals=act_values,
        ema9_last=float(ema9[-1]) if ema9[-1] is not None else None,
        sma20_last=float(sma20[-1]) if sma20[-1] is not None else None,
        sma20_prev5=float(sma20[-6]) if len(sma20) >= 6 and sma20[-6] is not None else None,
        ema50_last=float(ema50[-1]) if ema50[-1] is not None else None,
        sma200_last=s200_last,
        sma200_prev20=s200_prev20,
        max_base_range_pct=max_base_range,
        max_pivot_chase_pct=max_pivot_chase,
        max_right_dry_ratio=max_right_dry,
        min_breakout_vol_ratio=min_brk_vol,
        min_prev_vol_expansion=min_prev_exp,
        reject_distribution=reject_dist,
    )


def evaluate(
    symbol: Symbol, daily: Sequence[Bar], config: dict[str, Any], session_date: date,
) -> Evaluation | None:
    """Evaluate Daily #5 Medium-Term Swing setups with 2-Step Ratchet exit targets."""
    if not config.get("enabled", False):
        return None

    rows = [row for row in daily if row.is_complete and row.timestamp.date() < session_date]
    if len(rows) < 80:
        return None

    try:
        min_body_share = float(optional_fraction(config, "minimum_signal_body_share", 0.35) or 0.35)
        min_close_loc = float(optional_fraction(config, "minimum_signal_close_location", 0.58) or 0.58)
        max_upper_wick = float(optional_fraction(config, "maximum_upper_wick_ratio", 0.35) or 0.35)
        min_chg = float(optional_fraction(config, "min_signal_change_pct", 0.003) or 0.003)
        max_chg = float(optional_fraction(config, "max_signal_change_pct", 0.065) or 0.065)
        max_sma20_gap = float(optional_fraction(config, "max_candle_sma20_gap_pct", 0.10) or 0.10)
        max_ema50_gap = float(optional_fraction(config, "max_ema50_extension_pct", 0.20) or 0.20)
        max_stop_pct = float(optional_fraction(config, "maximum_stop_distance_pct", 0.065) or 0.065)
        min_turnup_vol_exp = float(config.get("min_turnup_vol_expansion", 1.15))
        tp1_pct = float(optional_fraction(config, "tp1_pct", 0.02) or 0.02)
        bep_offset_pct = float(optional_fraction(config, "bep_offset_pct", 0.003) or 0.003)
        if min_chg > max_chg or min_turnup_vol_exp <= 0:
            return None
    except (TypeError, ValueError, OverflowError):
        return None

    closes = [row.close for row in rows]
    ema9 = ema(closes, 9)
    sma20 = sma(closes, 20)
    ema50 = ema(closes, 50)
    sma100 = sma(closes, 100)
    sma200 = sma(closes, 200)
    atr14 = atr(rows, 14)

    signal = rows[-1]
    prev = rows[-2]
    volatility = atr14[-1]
    if (
        volatility is None
        or volatility <= 0
        or None in (ema9[-1], sma20[-1], sma20[-6], ema50[-1], ema50[-6])
    ):
        return None
    volatility = float(volatility)

    s9 = float(ema9[-1])
    s20 = float(sma20[-1])
    e50 = float(ema50[-1])
    s100 = float(sma100[-1]) if sma100[-1] is not None else None
    s200 = float(sma200[-1]) if sma200[-1] is not None else None

    # 1. Multi-MA Trend Stack & 175m Alignment
    is_175m_aligned = check_175m_ma_alignment(closes)
    if config.get("require_175m_ma_alignment", True) and not is_175m_aligned:
        return None

    min_sma20_slope = float(config.get("minimum_sma20_slope_ratio", 0.998))
    min_ema50_slope = float(config.get("minimum_ema50_slope_ratio", 0.998))
    if not (
        s20 > e50
        and s20 >= float(sma20[-6]) * min_sma20_slope
        and e50 >= float(ema50[-6]) * min_ema50_slope
        and signal.close > e50
    ):
        return None

    if config.get("require_long_ma_alignment", True):
        if s100 is not None and not (e50 > s100 and signal.close > s100):
            return None
        if s200 is not None and s100 is not None and not (s100 > s200 and signal.close > s200):
            return None

    # 2. Signal Candle Quality & Anti-Chasing Gate
    if not (
        signal.close > signal.open
        and bullish_body_share(signal) >= min_body_share
        and close_location(signal) >= min_close_loc
        and upper_wick_ratio(signal) <= max_upper_wick
    ):
        return None

    signal_change_pct = (signal.close - prev.close) / prev.close if prev.close > 0 else 0.0
    if not (min_chg <= signal_change_pct <= max_chg):
        return None

    candle_sma20_gap = (signal.close - s20) / s20
    candle_ema50_gap = (signal.close - e50) / e50
    if candle_sma20_gap > max_sma20_gap or candle_ema50_gap > max_ema50_gap:
        return None

    act_values = [activity_value(row) for row in rows]
    signal_value = act_values[-1]
    prev_value = act_values[-2]
    baseline_values = act_values[-21:-1]
    if signal_value <= 0 or prev_value <= 0 or min(baseline_values) <= 0:
        return None
    volume_ratio = signal_value / median(baseline_values)
    turnup_vol_expansion = signal_value / prev_value

    # David Ryan Section 12: Turn-up bar must expand volume vs dried-up prior bar
    if turnup_vol_expansion < min_turnup_vol_exp:
        return None

    # 3. Pattern Detection (Pattern C: VCP Breakout, Pattern A: Dried Turn-Up, Pattern B: Higher-Low W)
    try:
        vcp_match = _find_vcp_breakout(rows, act_values, ema9, sma20, ema50, sma200, config)
        dried_match = _find_dried_turnup(rows, act_values, ema9, sma20, config)
        w_match = _find_higher_low_w(rows, act_values, ema9, sma20, ema50, config)
    except (TypeError, ValueError, OverflowError):
        return None

    matched_list = [m for m in (vcp_match, dried_match, w_match) if m is not None]
    if not matched_list:
        return None

    chosen = matched_list[0]
    both_matched = len(matched_list) >= 2

    # 4. Stop-Loss & 2-Step Break-Even Ratchet Targets
    stop_buffer_atr = float(config.get("stop_buffer_atr", 0.10))
    structural_stop = float(chosen["structural_low"]) - stop_buffer_atr * volatility
    tight_stop = min(signal.low, prev.low) * 0.992

    stop = structural_stop
    if stop <= 0 or stop >= signal.close or (signal.close - stop) / signal.close > max_stop_pct:
        stop = tight_stop
    if stop <= 0 or stop >= signal.close:
        return None

    stop_distance = (signal.close - stop) / signal.close
    if stop_distance > max_stop_pct:
        return None

    min_rr = float(config.get("minimum_visible_rr", 1.2))
    prior_high = max(r.high for r in rows[max(0, len(rows) - 35):-1])
    if prior_high > signal.close:
        resistance: float | None = prior_high
    else:
        resistance = nearest_resistance(rows[:-1], signal.close, lookback=60)

    # For VCP pivot breakouts clearing their box, ignore minor intra-wick noise just above pivot
    if chosen["pattern_type"] == "VCP_BREAKOUT" and resistance is not None:
        min_meaningful_res = signal.close * (1.0 + stop_distance * min_rr)
        if resistance < min_meaningful_res:
            higher_candidates = [r.high for r in rows[-80:-1] if r.high >= min_meaningful_res]
            resistance = min(higher_candidates) if higher_candidates else None

    rr = reward_risk(signal.close, stop, resistance)
    if rr is not None and rr < min_rr:
        return None

    chase_limit = min(
        signal.close + float(config.get("maximum_chase_atr", 0.45)) * volatility,
        signal.close * (1.0 + float(config.get("maximum_chase_pct", 0.025))),
    )

    tp1_price = round(signal.close * (1.0 + tp1_pct), 2)
    bep_price = round(signal.close * (1.0 + bep_offset_pct), 2)

    vol_dry_val = float(chosen.get("vol_dry_ratio", 0.50))
    strong = (
        both_matched
        or (
            chosen["pattern_type"] == "VCP_BREAKOUT"
            and float(chosen.get("base_range_pct", 14.0)) <= 11.0
            and float(chosen.get("breakout_vol_ratio", 1.35)) >= 1.50
        )
        or (
            vol_dry_val <= float(config.get("s_grade_vol_dry_ratio", 0.40))
            and stop_distance <= float(config.get("s_grade_maximum_stop_distance_pct", 0.05))
            and close_location(signal) >= 0.70
        )
    )

    if chosen["pattern_type"] == "VCP_BREAKOUT":
        strategy_name = "#5 일봉 중기 VCP 박스 돌파"
        reasons = [
            f"{chosen['base_bars']}일 VCP 변동성 수축(진폭 {chosen['base_range_pct']:.1f}%, 우측 거래량 {chosen['vol_dry_ratio']:.0%}) 완성",
            f"피벗 저항선({chosen['pivot_price']:,.0f}) 거래량 폭발({chosen['breakout_vol_ratio']:.2f}x) 상향 돌파",
            f"2단계 파티 구간(20MA>50EMA) 정배열 · 세력 분배봉 0건 확인",
        ]
    elif both_matched and dried_match is not None and w_match is not None:
        strategy_name = "#5 일봉 중기 수급건조·쌍바닥 턴업"
        reasons = [
            f"선행 장대양봉 후 거래량 건조({dried_match['vol_dry_ratio']:.0%}) 눌림목 지지",
            f"{w_match['w_support_line']} 짝궁뎅이 W 쌍바닥(우측 저점 +{w_match['higher_low_pct']:.1f}%) 동시 완성",
            f"윗꼬리 없는 첫 양봉 턴업 (직전봉 대비 거래대금 {turnup_vol_expansion:.2f}배 증가·분배봉 0건)",
        ]
    elif chosen["pattern_type"] == "DRIED_TURNUP":
        strategy_name = "#5 일봉 중기 수급건조 첫 턴업"
        reasons = [
            f"선행 기준봉(+{chosen['ignition_change_pct']:.1f}%, 거래대금 {chosen['ignition_value_ratio']:.1f}x) 출현",
            f"{chosen['pullback_bars']}일 눌림목 거래량 급감(최저 {chosen['vol_dry_ratio']:.0%})·세력 분배봉 0건 확인",
            f"EMA9·SMA20 위 첫 양봉 거래대금 증가({turnup_vol_expansion:.2f}x) 재점화",
        ]
    else:
        strategy_name = "#5 일봉 중기 짝궁뎅이 쌍바닥"
        reasons = [
            f"{chosen['w_support_line']} 상승 지지선 위 정배열 짝궁뎅이 W 쌍바닥(우측 저점 +{chosen['higher_low_pct']:.1f}%)",
            f"우측 바닥 거래량 수축(좌측 대비 {chosen['right_left_vol_ratio']:.0%})·세력 분배봉 0건 확인",
            f"직전 음봉 고점 돌파 첫 턴업 양봉 (직전봉 대비 거래대금 {turnup_vol_expansion:.2f}x 증가)",
        ]

    if is_175m_aligned:
        reasons.append("175분봉 슈퍼 정배열(EMA4>SMA9>EMA23>SMA90) 지지")

    ret_20d_pct = (signal.close / rows[-21].close - 1.0) * 100.0 if len(rows) >= 21 and rows[-21].close > 0 else 0.0

    evidence: dict[str, Any] = {
        "daily_basis_date": signal.timestamp.date().isoformat(),
        "daily_close": signal.close,
        "ema9": s9,
        "sma20": s20,
        "ema50": e50,
        "sma100": s100,
        "sma200": s200,
        "atr14": volatility,
        "is_175m_aligned": is_175m_aligned,
        "signal_value_ratio": round(volume_ratio, 2),
        "turnup_vol_expansion": round(turnup_vol_expansion, 2),
        "dist_days_clean": True,
        "ret_20d_pct": round(ret_20d_pct, 2),
        "signal_change_pct": round(signal_change_pct * 100, 2),
        "candle_sma20_gap_pct": round(candle_sma20_gap * 100, 2),
        "candle_ema50_gap_pct": round(candle_ema50_gap * 100, 2),
        "stop_distance_pct": round(stop_distance * 100, 2),
        "tp1_price": tp1_price,
        "tp1_pct": round(tp1_pct * 100, 2),
        "bep_price": bep_price,
        "bep_offset_pct": round(bep_offset_pct * 100, 2),
        "runner_sma20": round(s20, 2),
        "runner_ema9": round(s9, 2),
        "both_patterns_matched": both_matched,
        "value_quality": (
            signal.value_quality
            if signal.activity_value is not None
            else "daily_close_x_volume_estimate"
        ),
    }
    evidence.update(chosen)
    if both_matched and w_match is not None:
        evidence["w_support_line"] = w_match["w_support_line"]
        evidence["higher_low_pct"] = w_match["higher_low_pct"]

    return Evaluation(
        symbol=symbol,
        strategy=strategy_name,
        stage=STAGE,
        grade="S" if strong else "A",
        signal_time=signal.timestamp,
        trigger=signal.close,
        chase_limit=chase_limit,
        invalidation=stop,
        nearest_resistance=resistance,
        rr=rr,
        reasons=reasons,
        evidence=evidence,
    )

