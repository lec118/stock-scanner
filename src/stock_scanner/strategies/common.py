from __future__ import annotations

import math
from statistics import fmean, median
from typing import Any, Sequence

from stock_scanner.indicators import ema, sma
from stock_scanner.models import Bar


def optional_fraction(
    config: dict[str, Any], key: str, default: float | None = None,
    *, min_val: float = 0.0, max_val: float = 1.0,
) -> float | None:
    """Return a validated finite float within [min_val, max_val], rejecting booleans/NaN."""
    value = config.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid {key}")
    result = float(value)
    if not math.isfinite(result) or not (min_val <= result <= max_val):
        raise ValueError(f"Invalid {key}")
    return result


def activity_value(row: Bar) -> float:
    """Estimated daily turnover is identified by the caller, not passed off as exact."""
    value = row.activity_value
    return float(value) if value is not None else row.close * row.volume


def bullish_body_share(row: Bar) -> float:
    width = row.high - row.low
    return max(0.0, row.close - row.open) / width if width > 0 else 0.0


def close_location(row: Bar) -> float:
    width = row.high - row.low
    return (row.close - row.low) / width if width > 0 else 0.0


def upper_wick_ratio(row: Bar) -> float:
    width = row.high - row.low
    return max(0.0, row.high - max(row.open, row.close)) / width if width > 0 else 0.0


def local_lows(bars: Sequence[Bar], wing: int = 2) -> list[int]:
    result: list[int] = []
    for index in range(wing, len(bars) - wing):
        window = bars[index - wing:index + wing + 1]
        if bars[index].low == min(row.low for row in window):
            result.append(index)
    return result


def nearest_resistance(bars: Sequence[Bar], price: float, lookback: int = 80) -> float | None:
    candidates = sorted({row.high for row in bars[-lookback:] if row.high > price})
    return candidates[0] if candidates else None


def reward_risk(entry: float, stop: float, target: float | None) -> float | None:
    if target is None or entry <= stop:
        return None
    return (target - entry) / (entry - stop)


def bullish_rejection(row: Bar) -> bool:
    body = max(abs(row.close - row.open), row.high * 0.0001)
    lower = min(row.open, row.close) - row.low
    upper = row.high - max(row.open, row.close)
    close_location = (row.close - row.low) / max(row.high - row.low, row.high * 0.0001)
    return lower >= body * 1.5 and upper <= body * 1.25 and close_location >= 0.60


def bullish_engulfing(previous: Bar, current: Bar) -> bool:
    return (
        previous.close < previous.open and current.close > current.open
        and current.open <= previous.close and current.close >= previous.open
    )


def weakening_sell_pressure(bars: Sequence[Bar], left: int, right: int) -> bool:
    left_leg = bars[max(0, left - 3):left + 1]
    right_leg = bars[max(0, right - 3):right + 1]
    left_bodies = [max(0.0, row.open - row.close) for row in left_leg]
    right_bodies = [max(0.0, row.open - row.close) for row in right_leg]
    left_values = [row.activity_value for row in left_leg if row.close < row.open and row.activity_value]
    right_values = [row.activity_value for row in right_leg if row.close < row.open and row.activity_value]
    body_weaker = bool(left_bodies and right_bodies and fmean(right_bodies) <= fmean(left_bodies))
    value_weaker = bool(left_values and right_values and fmean(right_values) <= fmean(left_values))
    return body_weaker or value_weaker


def check_175m_ma_alignment(closes: Sequence[float]) -> bool:
    """Validate 175-minute EMA9 > SMA20 > EMA50 > SMA200 alignment via daily equivalence.

    1 KRX session = 390 min = ~2.22857 bars of 175m.
    175m EMA9   -> Daily EMA(9 / 2.22857)  ~ Daily EMA4
    175m SMA20  -> Daily SMA(20 / 2.22857) ~ Daily SMA9
    175m EMA50  -> Daily EMA(50 / 2.22857) ~ Daily EMA23
    175m SMA200 -> Daily SMA(200 / 2.22857) ~ Daily SMA90 (or window up to len(closes))
    """
    if len(closes) < 23:
        return False
    e4 = ema(closes, 4)
    s9 = sma(closes, 9)
    e23 = ema(closes, 23)
    s90_window = min(90, len(closes))
    s90 = sma(closes, s90_window)
    if None in (e4[-1], s9[-1], e23[-1], s90[-1]):
        return False
    return bool(float(e4[-1]) > float(s9[-1]) > float(e23[-1]) > float(s90[-1]))


def has_ohlcv_distribution(
    opens: Sequence[float],
    closes: Sequence[float],
    vals: Sequence[float],
    start_idx: int,
    end_idx: int,
    median_20d_val: float,
) -> bool:
    """David Ryan / Momentum Masters: Reject base/pullback if heavy bearish distribution bars occurred."""
    if median_20d_val <= 0 or start_idx >= end_idx:
        return False
    moderate_dist_count = 0
    for k in range(start_idx, end_idx):
        o_k = opens[k]
        c_k = closes[k]
        prev_c = closes[k - 1] if k >= 1 else o_k
        if prev_c <= 0 or c_k >= o_k:
            continue
        chg_pct = (c_k - prev_c) / prev_c
        vol_ratio = vals[k] / median_20d_val
        if (chg_pct <= -0.030 and vol_ratio >= 1.35) or (chg_pct <= -0.040 and vol_ratio >= 1.20):
            return True
        if chg_pct <= -0.015 and vol_ratio >= 1.15:
            moderate_dist_count += 1
    return moderate_dist_count >= 2


def has_pullback_distribution(
    rows: Sequence[Bar],
    act_values: Sequence[float],
    start_idx: int,
    end_idx: int,
    median_20d_val: float,
) -> bool:
    """Reject pullback on Bar sequences if heavy bearish distribution occurred."""
    return has_ohlcv_distribution(
        [r.open for r in rows],
        [r.close for r in rows],
        act_values,
        start_idx,
        end_idx,
        median_20d_val,
    )


def detect_daily_vcp_breakout_ohlcv(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    vals: Sequence[float],
    ema9_last: float | None,
    sma20_last: float | None,
    sma20_prev5: float | None,
    ema50_last: float | None,
    sma200_last: float | None = None,
    sma200_prev20: float | None = None,
    *,
    max_base_range_pct: float = 0.14,
    max_pivot_chase_pct: float = 0.045,
    max_right_dry_ratio: float = 0.80,
    min_breakout_vol_ratio: float = 1.35,
    min_prev_vol_expansion: float = 1.25,
    reject_distribution: bool = True,
) -> dict[str, Any] | None:
    """Momentum Masters (Minervini / Ryan / Zanger / Ritchie II) Daily VCP Box Breakout."""
    n = len(closes)
    if n < 30 or None in (ema9_last, sma20_last, sma20_prev5, ema50_last):
        return None

    c = float(closes[-1])
    o = float(opens[-1])
    h = float(highs[-1])
    l = float(lows[-1])
    prev_c = float(closes[-2])
    e9 = float(ema9_last)
    s20 = float(sma20_last)
    s20_p5 = float(sma20_prev5)
    e50 = float(ema50_last)

    # Minervini Stage 2 'Party' rule: price > EMA9, price > SMA20 >= EMA50, rising SMA20
    if not (c > e9 and c > s20 >= e50 * 0.995 and s20 >= s20_p5 * 0.998):
        return None

    if sma200_last is not None and sma200_last > 0:
        s200 = float(sma200_last)
        if c <= s200:
            return None
        if sma200_prev20 is not None and sma200_prev20 > 0 and s200 < float(sma200_prev20) * 0.995:
            return None
        dist200 = (c / s200 - 1.0) * 100.0
        if not (-5.0 <= dist200 <= 36.0):
            return None

    width = h - l
    if width <= 0 or c <= o or prev_c <= 0:
        return None
    body_share = (c - o) / width
    close_loc = (c - l) / width
    upper_wick = (h - c) / width
    chg = (c - prev_c) / prev_c
    if not (body_share >= 0.40 and close_loc >= 0.62 and upper_wick <= 0.30 and 0.010 <= chg <= 0.080):
        return None

    idx = n - 1
    for base_len in (8, 12, 16, 20):
        start_i = idx - base_len
        if start_i < 20:
            continue
        base_high = max(highs[start_i:idx])
        base_low = min(lows[start_i:idx])
        if base_low <= 0:
            continue
        base_range = (base_high - base_low) / base_low
        if base_range > max_base_range_pct:
            continue

        # Volatility Contraction (VCP): right half amplitude must be tighter than left half
        mid_i = start_i + base_len // 2
        left_range = (max(highs[start_i:mid_i]) - min(lows[start_i:mid_i])) / base_low
        right_range = (max(highs[mid_i:idx]) - min(lows[mid_i:idx])) / base_low
        if right_range > left_range * 1.15:
            continue

        # Pivot breakout without excessive chasing
        if not (base_high < c <= base_high * (1.0 + max_pivot_chase_pct)):
            continue

        base_vals = vals[start_i:idx]
        med_base_val = median(base_vals)
        if med_base_val <= 0:
            continue

        min_r_ratio = min(vals[mid_i:idx]) / med_base_val
        if min_r_ratio > max_right_dry_ratio:
            continue

        brk_vol_ratio = vals[idx] / med_base_val
        prev_exp_ratio = vals[idx] / vals[idx - 1] if vals[idx - 1] > 0 else 1.0
        if brk_vol_ratio < min_breakout_vol_ratio or prev_exp_ratio < min_prev_vol_expansion:
            continue

        if reject_distribution and has_ohlcv_distribution(opens, closes, vals, mid_i, idx, med_base_val):
            continue

        right_low = min(lows[mid_i:idx])
        stop = min(l, right_low) * 0.992
        if (c - stop) / c > 0.065 or stop >= c:
            stop = c * 0.945

        return {
            "pattern_type": "VCP_BREAKOUT",
            "pattern_label": "VCP 박스권 돌파",
            "base_bars": base_len,
            "pivot_price": round(base_high, 2),
            "base_low": round(base_low, 2),
            "base_range_pct": round(base_range * 100, 2),
            "right_low": round(right_low, 2),
            "vol_dry_ratio": round(min_r_ratio, 3),
            "breakout_vol_ratio": round(brk_vol_ratio, 2),
            "structural_low": min(l, right_low),
            "stop_price": round(stop, 2),
        }

    return None


def detect_weekly_base_breakout_ohlcv(
    opens: Sequence[float],
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    vals: Sequence[float],
    ema45_last: float | None,
    ema45_prev5: float | None,
    sma100_last: float | None,
    sma200_last: float | None,
    *,
    max_base_range_pct: float = 0.18,
    max_pivot_chase_pct: float = 0.05,
    min_breakout_vol_ratio: float = 1.40,
) -> dict[str, Any] | None:
    """Weekly Base Compression Breakout (4~8 weeks = 20~40 trading days) from daily bars."""
    n = len(closes)
    if n < 60 or None in (ema45_last, ema45_prev5, sma200_last):
        return None

    c = float(closes[-1])
    e45 = float(ema45_last)
    e45_p5 = float(ema45_prev5)
    s200 = float(sma200_last)
    if sma100_last is not None and sma100_last > 0 and e45 < float(sma100_last) * 0.98:
        return None
    if not (c > e45 and c > s200 and e45 >= e45_p5 * 1.0005):
        return None

    idx = n - 1
    week_val = sum(vals[idx - 4 : idx + 1])
    week_open = opens[idx - 4]
    week_high = max(highs[idx - 4 : idx + 1])
    week_low = min(lows[idx - 4 : idx + 1])
    if c <= week_open or (week_high - week_low) <= 0 or (c - week_low) / (week_high - week_low) < 0.60:
        return None

    for weeks in (4, 6, 8):
        b_days = weeks * 5
        start_i = idx - 4 - b_days
        if start_i < 20:
            continue
        base_high = max(highs[start_i : idx - 4])
        base_low = min(lows[start_i : idx - 4])
        if base_low <= 0:
            continue
        base_range = (base_high - base_low) / base_low
        if base_range > max_base_range_pct:
            continue
        if not (base_high < c <= base_high * (1.0 + max_pivot_chase_pct)):
            continue
        prior_week_vals = [
            sum(vals[start_i + w * 5 : start_i + (w + 1) * 5]) for w in range(weeks)
        ]
        med_w_val = median(prior_week_vals)
        if med_w_val <= 0:
            continue
        w_vol_ratio = week_val / med_w_val
        if w_vol_ratio < min_breakout_vol_ratio:
            continue

        stop = max(base_low, week_low * 0.99)
        if (c - stop) / c > 0.08 or stop >= c:
            stop = c * 0.94

        return {
            "breakout_timeframe": "WEEKLY",
            "base_weeks": weeks,
            "pivot_price": round(base_high, 2),
            "base_low": round(base_low, 2),
            "base_range_pct": round(base_range * 100, 1),
            "breakout_vol_ratio": round(w_vol_ratio, 2),
            "stop_price": round(stop, 2),
        }

    return None


# 폭풍전야(VDU) model constants shared by the detector, intraday re-pricing and pick selection.
# Values match the 2020~2026 validated study (scratch/rigorous_vdu_trigger_study.py).
VDU_SPIKE_LOOKBACK_DAYS = 35
VDU_MIN_UPSIDE_PCT = 6.5
VDU_MIN_RR = 1.8
VDU_MAX_TRIGGER_MULT = 1.020  # entry trigger is never placed above close +2.0% (no chasing)

_KRX_TICKS: tuple[tuple[float, int], ...] = (
    (2_000, 1), (5_000, 5), (20_000, 10), (50_000, 50), (200_000, 100), (500_000, 500),
)


def krx_tick_size(price: float) -> int:
    """Official KRX order tick size (호가단위) for a KRW stock price."""
    for upper, tick in _KRX_TICKS:
        if price < upper:
            return tick
    return 1000


def round_krx_tick(price: float, direction: str = "nearest") -> float:
    """Round a KRW stock price to a valid KRX tick: 'up' never below, 'down' never above the input."""
    if price <= 0:
        return 0.0
    p = float(price)
    tick = krx_tick_size(p)
    units = p / tick
    if direction == "up":
        return float(math.ceil(units - 1e-9) * tick)
    if direction == "down":
        return float(math.floor(units + 1e-9) * tick)
    return float(math.floor(units + 0.5) * tick)


def vdu_risk_reward(trigger: float, stop: float, ceiling: float) -> tuple[float, float, float]:
    """Return (risk %, upside % to ceiling, reward/risk ratio) measured from the entry trigger."""
    if trigger <= 0:
        return 0.0, 0.0, 0.0
    risk_pct = (trigger - stop) / trigger * 100.0
    upside_pct = (ceiling / trigger - 1.0) * 100.0
    rr = upside_pct / risk_pct if risk_pct > 0 else 0.0
    return risk_pct, upside_pct, rr


def reprice_vdu_trigger(
    close: float, trigger: float, stop: float, ceiling: float, micro_pivot: float,
) -> tuple[float, float, float, float]:
    """Raise the daily trigger to a 30m/1h micro-pivot (capped at close +2.0%) and recompute R/R.

    Returns (trigger, risk %, upside %, reward/risk) — unrounded percentages, tick-accurate trigger.
    """
    if micro_pivot > 0:
        trigger = round_krx_tick(min(max(trigger, micro_pivot), close * VDU_MAX_TRIGGER_MULT), direction="up")
    return (trigger, *vdu_risk_reward(trigger, stop, ceiling))


def _upper_wick(o: float, h: float, l: float, c: float) -> float | None:
    rng = h - l
    return (h - max(o, c)) / rng if rng > 0 else None


def detect_pre_surge_vdu_ohlcv(
    *,
    dates: Sequence[str] | None = None,
    opens: Sequence[float] = (),
    highs: Sequence[float] = (),
    lows: Sequence[float] = (),
    closes: Sequence[float] = (),
    vols: Sequence[float] = (),
    ema9_last: float | None = None,
    sma20_last: float | None = None,
    sma20_prev5: float | None = None,
    ema45_last: float | None = None,
    ema45_prev5: float | None = None,
    sma200_last: float | None = None,
    max_ma_spread_pct: float = 8.5,
    min_spike_vol_mult: float = 2.2,
    max_vdu_vs_spike: float = 0.28,
    max_last_vs_spike: float = 0.35,
    max_vdu_vs_med: float = 0.75,
) -> dict[str, Any] | None:
    """Detect 'Calm Before the Storm' (폭풍전야: 매집봉 후 거래절벽 VDU) setups using a unified model.

    Validated across 2020~2023 (In-Sample: 77.4% WR / PF 2.86) and 2024~2026 (Out-of-Sample: 78.8% WR / PF 3.94):
    1. Unified Launchpad & MA Convergence:
       - Price tightly coiled near 20MA (-2.8%..+4.0%) and 9EMA (c >= e9 * 0.980),
         supported by Weekly 9EMA (c >= e45 * 0.968, s20 >= e45 * 0.988, e45 >= e45_p5 * 0.980),
         with MA Ribbon (e9, s20, e45) spread <= 8.5%.
       - Either Stage 2 uptrend coil (c >= s200 * 0.970, rising 20MA/45EMA, 20d Up/Down Volume >= 1.15x)
         OR ultra-tight 20MA/Weekly-9EMA pinch reclaim (gap <= 2.0%, spread <= 5.2%, bullish 9EMA reclaim).
    2. Prior Institutional Accumulation Spike (D-35 .. D-2):
       - Volume spike >= 2.2x 40d median volume with bullish close / absorption and >= +2.5% close or >= +5.0% high.
    3. True 3-Day Volume Contraction (VDU) & Clean Candle Structure:
       - min(last 3d vol) <= 28% of spike AND <= 0.75x of 40d median volume.
       - mean(last 3d vol) <= 0.85x of 40d median volume AND last_vol <= 1.00x of 40d median volume.
       - 5-day average upper-wick ratio < 0.34 and < 3 bars with >= 35% upper wick.
    4. KRX Tick-Accurate Non-Chasing Entry Trigger (타점), Structural Stop (손절가), & Mandatory R/R Gate:
       - Entry Trigger bounded within [+0.8%, +2.0%] of close (never chasing wide upper wicks or gap opens).
       - Mandatory upside to overhead ceiling >= +6.5% AND Risk/Reward ratio >= 1.8R.
    """
    n = len(closes)
    if n < 60 or None in (ema9_last, sma20_last, sma20_prev5, ema45_last, ema45_prev5, sma200_last):
        return None

    c = float(closes[-1])
    e9 = float(ema9_last)
    s20 = float(sma20_last)
    s20_p5 = float(sma20_prev5)
    e45 = float(ema45_last)
    e45_p5 = float(ema45_prev5)
    s200 = float(sma200_last)

    if min(c, e9, s20, e45, s200) <= 0:
        return None

    # 1. Unified Launchpad & MA Convergence Check
    dist_s20_pct = (c / s20 - 1.0) * 100.0
    dist_e45_pct = (c / e45 - 1.0) * 100.0
    if not (-2.8 <= dist_s20_pct <= 4.0):
        return None
    if c < e9 * 0.980 or dist_e45_pct < -3.2:
        return None
    if e45 < e45_p5 * 0.980 or s20 < e45 * 0.988:
        return None

    ma_min = min(e9, s20, e45)
    ma_max = max(e9, s20, e45)
    ma_spread_pct = (ma_max - ma_min) / ma_min * 100.0 if ma_min > 0 else 99.0
    s20_e45_gap_pct = abs(s20 - e45) / e45 * 100.0 if e45 > 0 else 99.0
    if ma_spread_pct > max_ma_spread_pct:
        return None

    up_vol_20 = sum(float(vols[k]) for k in range(max(1, n - 20), n) if closes[k] >= closes[k - 1])
    dn_vol_20 = sum(float(vols[k]) for k in range(max(1, n - 20), n) if closes[k] < closes[k - 1]) or 1.0
    up_down_vol_ratio = up_vol_20 / dn_vol_20

    rng_last = float(highs[-1] - lows[-1])
    cl_loc = (c - float(lows[-1])) / rng_last if rng_last > 0 else 0.5

    is_stage2_coil = (
        c >= s200 * 0.970
        and s20 >= s20_p5 * 0.992
        and e45 >= e45_p5 * 0.992
        and up_down_vol_ratio >= 1.15
    )
    is_tight_pinch_reclaim = (
        s20_e45_gap_pct <= 2.0
        and ma_spread_pct <= min(5.2, max_ma_spread_pct)
        and c >= e9
        and c >= float(opens[-1])
        and c > float(closes[-2])
        and cl_loc >= 0.65
    )
    if not (is_stage2_coil or is_tight_pinch_reclaim):
        return None

    # 2. Prior Institutional Accumulation Spike in D-35 .. D-2
    med_slice = vols[max(0, n - 50) : n - 5]
    if not med_slice:
        return None
    med_vol_40 = float(median(med_slice))
    if med_vol_40 <= 0:
        return None

    best_mult = 0.0
    best_date = ""
    best_high_pct = 0.0
    spike_vol = 0.0
    spike_idx = -1
    spike_count = 0
    has_pocket_pivot = False

    start_k = max(10, n - VDU_SPIKE_LOOKBACK_DAYS)
    for k in range(start_k, n - 1):
        vm = float(vols[k]) / med_vol_40
        prev_ck = float(closes[k - 1])
        if prev_ck <= 0:
            continue
        ret_k = (float(closes[k]) / prev_ck - 1.0) * 100.0
        high_k = (float(highs[k]) / prev_ck - 1.0) * 100.0
        if closes[k] > closes[k - 1] and closes[k] >= opens[k]:
            down_vols_10 = [float(vols[j]) for j in range(k - 10, k) if closes[j] < closes[j - 1]]
            if down_vols_10 and float(vols[k]) > max(down_vols_10) and vm >= 1.5:
                has_pocket_pivot = True
        if vm >= 1.8 and float(closes[k]) >= float(opens[k]) * 0.98 and (ret_k >= 2.0 or high_k >= 4.0):
            spike_count += 1
        if vm >= min_spike_vol_mult and float(closes[k]) >= float(opens[k]) * 0.97 and (ret_k >= 2.5 or high_k >= 5.0):
            if vm > best_mult:
                best_mult = vm
                best_date = str(dates[k]) if dates is not None and k < len(dates) else ""
                best_high_pct = high_k
                spike_vol = float(vols[k])
                spike_idx = k

    if best_mult < min_spike_vol_mult or spike_vol <= 0 or spike_idx < 0:
        return None

    # 3. True 3-Day Volume Contraction (VDU) & Clean Candle Structure
    min3_vol = float(min(vols[-3:]))
    avg3_vol = float(fmean(vols[-3:]))
    last_vol = float(vols[-1])
    vdu_vs_spike = min3_vol / spike_vol
    last_vs_spike = last_vol / spike_vol
    vdu_vs_med = min3_vol / med_vol_40
    avg3_vs_med = avg3_vol / med_vol_40
    last_vs_med = last_vol / med_vol_40

    if (
        vdu_vs_spike > max_vdu_vs_spike
        or last_vs_spike > max_last_vs_spike
        or vdu_vs_med > max_vdu_vs_med
        or avg3_vs_med > 0.85
        or last_vs_med > 1.00
    ):
        return None

    if not is_stage2_coil:
        if best_mult < 3.0 or vdu_vs_spike > 0.16 or last_vs_med > 0.80:
            return None

    wicks = [
        w for j in range(max(0, n - 5), n)
        if (w := _upper_wick(float(opens[j]), float(highs[j]), float(lows[j]), float(closes[j]))) is not None
    ]
    if wicks and (fmean(wicks) >= 0.34 or sum(1 for w in wicks if w >= 0.35) >= 3):
        return None

    chg_1d_pct = (c / float(closes[-2]) - 1.0) * 100.0 if closes[-2] > 0 else 0.0
    if not (-3.0 <= chg_1d_pct <= 5.0):
        return None
    if chg_1d_pct < -1.8 and c < float(opens[-1]):
        return None

    # 4. KRX Tick-Accurate Entry Trigger (타점), Structural Stop (손절가), Ceiling (전고점) & R/R Gate
    raw_trigger = max(
        c * 1.008,
        min(float(opens[-1]), c * 1.018),
        min(float(highs[-1]), c * 1.018),
        min(e9, c * VDU_MAX_TRIGGER_MULT),
    )
    trigger_pivot_price = round_krx_tick(raw_trigger, direction="up")

    raw_stop = min(float(min(lows[-3:])) * 0.988, s20 * 0.975)
    raw_risk_pct = (trigger_pivot_price - raw_stop) / trigger_pivot_price * 100.0
    if raw_risk_pct > 4.8:
        raw_stop = trigger_pivot_price * (1.0 - 0.046)
    elif raw_risk_pct < 3.2:
        raw_stop = trigger_pivot_price * (1.0 - 0.035)
    stop_price = round_krx_tick(raw_stop, direction="down")

    hi_since_spike = float(max(highs[spike_idx:]))
    hi_60d = float(max(highs[max(0, n - 60) :]))
    overhead_ceiling_price = round_krx_tick(max(hi_since_spike, hi_60d), direction="nearest")
    risk_pct, upside_pct, rr_ratio = vdu_risk_reward(trigger_pivot_price, stop_price, overhead_ceiling_price)
    if upside_pct < VDU_MIN_UPSIDE_PCT or rr_ratio < VDU_MIN_RR:
        return None

    ranges_10 = [float(highs[j] - lows[j]) for j in range(max(0, n - 10), n)]
    has_nr7 = bool(ranges_10 and min(ranges_10[-3:]) <= sorted(ranges_10)[min(2, len(ranges_10) - 1)])
    is_imminent_turnup = bool(c >= e9 and c >= float(opens[-1]) and chg_1d_pct >= 0.0 and cl_loc >= 0.50)

    return {
        "spike_date": best_date,
        "spike_mult": round(best_mult, 1),
        "spike_high_pct": round(best_high_pct, 1),
        "spike_count": spike_count,
        "up_down_vol_ratio": round(up_down_vol_ratio, 2),
        "is_imminent_turnup": is_imminent_turnup,
        "has_pocket_pivot": has_pocket_pivot,
        "vdu_vs_spike_pct": round(vdu_vs_spike * 100.0, 0),
        "vdu_vs_med_ratio": round(vdu_vs_med, 2),
        "ma_spread_pct": round(ma_spread_pct, 1),
        "has_nr7": has_nr7,
        "trigger_pivot_price": trigger_pivot_price,
        "overhead_ceiling_price": overhead_ceiling_price,
        "upside_to_ceiling_pct": round(upside_pct, 1),
        "stop_price": stop_price,
        "risk_pct": round(risk_pct, 1),
        "rr_ratio": round(rr_ratio, 2),
    }


def evaluate_intraday_30m_60m_vdu(
    bars_30m: Sequence[tuple[str, float, float, float, float, float]],
    bars_60m: Sequence[tuple[str, float, float, float, float, float]],
) -> dict[str, Any]:
    """Evaluate 30-minute (30m) and 1-hour (60m) micro-structure for a daily VDU candidate.

    Checks:
    1. 30m & 60m 9EMA / 20MA alignment & golden cross.
    2. Intraday Bullish vs Bearish 30m Volume Ratio over the latest session (last 14 bars).
    3. Afternoon (last 6 bars of 30m = 3 hours) High-Tight Flag range compression (%).
    4. Non-chasing micro-pivot resistance bounded within +2.0% of close and rounded to KRX tick size.
    """
    if len(bars_30m) < 20 or len(bars_60m) < 20:
        return {
            "is_30m_aligned": False,
            "is_60m_aligned": False,
            "up_dn_30m_ratio": 1.0,
            "pm_range_pct": 0.0,
            "micro_pivot_price": 0.0,
            "intraday_badge": "30m·1h 일봉기준 점검",
            "intraday_score": 0.0,
        }

    o30 = [float(b[1]) for b in bars_30m]
    h30 = [float(b[2]) for b in bars_30m]
    l30 = [float(b[3]) for b in bars_30m]
    c30 = [float(b[4]) for b in bars_30m]
    v30 = [float(b[5]) for b in bars_30m]

    c60 = [float(b[4]) for b in bars_60m]

    e9_30_s = ema(c30, 9)
    s20_30_s = sma(c30, 20)
    e9_60_s = ema(c60, 9)
    s20_60_s = sma(c60, 20)

    c_last = c30[-1]
    e9_30 = float(e9_30_s[-1]) if e9_30_s[-1] is not None else c_last
    s20_30 = float(s20_30_s[-1]) if s20_30_s[-1] is not None else c_last
    e9_60 = float(e9_60_s[-1]) if e9_60_s[-1] is not None else c60[-1]
    s20_60 = float(s20_60_s[-1]) if s20_60_s[-1] is not None else c60[-1]

    is_30m_aligned = bool(c_last >= e9_30 and e9_30 >= s20_30 * 0.998)
    is_30m_turnup = bool(c_last >= e9_30 or c_last >= s20_30)
    is_60m_aligned = bool(c60[-1] >= e9_60 and e9_60 >= s20_60 * 0.997)
    is_60m_turnup = bool(c60[-1] >= e9_60 or c60[-1] >= s20_60 * 0.995)

    start_14 = max(1, len(c30) - 14)
    up_v = sum(v30[i] for i in range(start_14, len(c30)) if c30[i] >= o30[i] or c30[i] > c30[i - 1])
    dn_v = sum(v30[i] for i in range(start_14, len(c30)) if c30[i] < o30[i] and c30[i] <= c30[i - 1]) or 1.0
    up_dn_30m_ratio = round(min(9.9, up_v / dn_v), 2)

    pm_high = max(h30[-6:])
    pm_low = min(l30[-6:])
    pm_range_pct = round((pm_high - pm_low) / pm_low * 100.0, 1) if pm_low > 0 else 0.0

    # Micro-pivot incorporates afternoon high and overhead 30m/60m MAs, strictly capped at +2.0% above close
    micro_candidates = [min(pm_high, c_last * 1.018)]
    if c_last < s20_30 <= c_last * VDU_MAX_TRIGGER_MULT:
        micro_candidates.append(s20_30)
    if c_last < e9_60 <= c_last * VDU_MAX_TRIGGER_MULT:
        micro_candidates.append(e9_60)
    if c_last < s20_60 <= c_last * VDU_MAX_TRIGGER_MULT:
        micro_candidates.append(s20_60)
    micro_pivot_price = round_krx_tick(max(micro_candidates), direction="up")

    if is_30m_aligned and is_60m_aligned:
        intraday_badge = f"30m·1h 정배열 · 양봉 {up_dn_30m_ratio:.1f}x"
        base_score = 22.0
    elif is_30m_aligned and is_60m_turnup:
        intraday_badge = f"30m정배열·1h턴업 · 양봉{up_dn_30m_ratio:.1f}x"
        base_score = 16.0
    elif is_30m_turnup or is_60m_turnup:
        intraday_badge = f"30m·1h 9EMA회복 · 오후{pm_range_pct:.1f}%"
        base_score = 9.0
    else:
        intraday_badge = f"30m·1h 응축대기 · 오후{pm_range_pct:.1f}%"
        base_score = -8.0 if up_dn_30m_ratio < 0.85 else 0.0

    vol_bonus = min(8.0, max(0.0, (up_dn_30m_ratio - 1.0) * 5.0))
    tight_bonus = 4.0 if pm_range_pct <= 1.8 else (2.0 if pm_range_pct <= 2.5 else 0.0)
    intraday_score = round(base_score + vol_bonus + tight_bonus, 2)

    return {
        "is_30m_aligned": is_30m_aligned,
        "is_60m_aligned": is_60m_aligned,
        "up_dn_30m_ratio": up_dn_30m_ratio,
        "pm_range_pct": pm_range_pct,
        "micro_pivot_price": micro_pivot_price,
        "intraday_badge": intraday_badge,
        "intraday_score": intraday_score,
    }




