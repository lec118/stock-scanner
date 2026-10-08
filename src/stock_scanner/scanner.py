from __future__ import annotations

from datetime import date, datetime
from typing import Any

from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.resample import resample_session
from stock_scanner.models import Evaluation, Symbol
from stock_scanner.storage import Store
from stock_scanner.strategies import (
    daily_compression,
    daily_watch,
    monthly_compression,
    monthly_watch,
    trend_pullback,
    w_reversal,
    weekly_compression,
    weekly_watch,
)


def _select_signal(
    pullback: Evaluation | None, compression: Evaluation | None,
    pullback_label: str, compression_label: str,
) -> list[Evaluation]:
    """One symbol/period produces one recommendation, with an explicit tie rule."""
    if pullback is None:
        return [compression] if compression else []
    if compression is None:
        return [pullback]
    chosen = compression if compression.grade == "S" and pullback.grade != "S" else pullback
    chosen.evidence["also_matched"] = pullback_label if chosen is compression else compression_label
    return [chosen]


def _select_daily_signal(pullback: Evaluation | None, compression: Evaluation | None) -> list[Evaluation]:
    return _select_signal(pullback, compression, "#2", "#4")


def _annotate_opening_gap(result: Evaluation, daily: list, session_date: date) -> None:
    """A current-day open is a chase warning only, never a signal candle."""
    opening = next((row.open for row in daily if row.timestamp.date() == session_date
                    and row.open > 0), None)
    result.evidence["opening_price"] = opening
    if opening is None:
        status = "UNVERIFIED"
    elif result.invalidation is not None and opening <= result.invalidation:
        status = "BELOW_INVALIDATION"
    elif result.chase_limit is not None and opening > result.chase_limit:
        status = "ABOVE_CHASE_LIMIT"
    else:
        status = "WITHIN_LIMIT_AT_OPEN"
    result.evidence["opening_gap_status"] = status


def _record_results(
    store: Store, results: list[Evaluation], completed_daily: list,
) -> list[Evaluation]:
    closes = [row.close for row in completed_daily]
    daily_sma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
    prior_sma20 = sum(closes[-25:-5]) / 20 if len(closes) >= 25 else None
    for result in results:
        result.evidence["daily_context"] = (
            "UP"
            if daily_sma20 and prior_sma20 and closes[-1] > daily_sma20 > prior_sma20
            else "NEUTRAL_OR_DOWN"
        )
        store.record_evaluation(result)
    return results

def scan_symbol(
    symbol: Symbol, provider: Any, store: Store,
    settings: dict[str, Any], session_date: date,
) -> list[Evaluation]:
    is_us = symbol.market.upper() in ("NASDAQ", "NYSE", "AMEX")
    daily = provider.daily_bars(symbol, count=160)
    completed_daily = [row for row in daily if row.is_complete and row.timestamp.date() < session_date]
    if not completed_daily:
        return []
    if is_us:
        minimum_value = float(settings.get("scanner_us", {}).get("minimum_daily_value_usd", 10_000_000))
    else:
        minimum_value = float(settings.get("scanner", {}).get("minimum_daily_value_krw", 0))
    recent_daily_values = [row.close * row.volume for row in completed_daily[-20:] if row.volume > 0]
    if recent_daily_values and sum(recent_daily_values) / len(recent_daily_values) < minimum_value:
        return []
    store.upsert_bars(daily)
    governor_config = settings.get("ai_governor", {})
    regime_state = settings.get("_regime_state") if governor_config.get("enabled", False) else None
    controlled = isinstance(regime_state, dict) and regime_state.get("control_enabled") is True
    regime = regime_state["regime"] if controlled else None
    controls = regime_state["dynamic_params"] if controlled else {}
    if controls.get("allow_new_entries") is False:
        return []
    if regime == "BEAR" and governor_config.get("bear_market_action", "block") == "block":
        return []

    watch_config = settings.get("daily_watch", {})
    compression_config = settings.get("daily_compression", {})
    if is_us:
        watch_config = {**watch_config, **settings.get("daily_watch_us", {})}
        compression_config = {**compression_config, **settings.get("daily_compression_us", {})}
    if controlled:
        watch_config = {**watch_config, "minimum_rr": max(
            float(watch_config.get("minimum_rr", 1.5)), controls["trend_min_rr"],
        )}
        compression_config = {
            **compression_config,
            "minimum_signal_value_ratio": max(
                float(compression_config.get("minimum_signal_value_ratio", 1.8)),
                controls["min_vol_ratio"],
            ),
            "maximum_compression_range_atr": min(
                float(compression_config.get("maximum_compression_range_atr", 3.5)),
                controls["max_comp_atr"],
            ),
        }
    daily_result = daily_watch.evaluate(symbol, completed_daily, watch_config, session_date)
    compression_result = daily_compression.evaluate(
        symbol, completed_daily, compression_config, session_date,
    )
    results = _select_daily_signal(daily_result, compression_result)
    if regime:
        for result in results:
            result.evidence["market_regime"] = regime
    from stock_scanner.universe import get_stock_sector
    stock_sector = get_stock_sector(symbol.code)
    if stock_sector:
        leading_names: list[str] = []
        if isinstance(regime_state, dict):
            leading_names = regime_state.get("leading_sector_names", [])
            if not leading_names and "leading_sectors" in regime_state:
                leading_names = [
                    s.get("sector") if isinstance(s, dict) else str(s)
                    for s in regime_state.get("leading_sectors", [])
                ]
        for result in results:
            result.evidence["sector"] = stock_sector
            if stock_sector in leading_names[:3]:
                result.evidence["is_leading_sector"] = True
    if regime == "CHOP" and (
        controls["only_s_grade_in_chop"]
        or governor_config.get("chop_market_filter") == "s_grade_only"
    ):
        results = [result for result in results if result.grade == "S"]
    if results and results[0] is compression_result:
        _annotate_opening_gap(compression_result, daily, session_date)

    # ``daily_only`` is an explicit profile boundary, not a hint.  It wins
    # over stale legacy flags and prevents accidental intraday API traffic.
    if settings.get("scanner", {}).get("daily_only", False):
        return _record_results(store, results, completed_daily)

    strategy2 = settings.get("strategy2", {})
    strategy3 = settings.get("strategy3", {})
    intraday_enabled = strategy2.get("enabled", False) or strategy3.get("enabled", False)
    if not intraday_enabled:
        return _record_results(store, results, completed_daily)

    minutes = provider.intraday_minutes(symbol, session_date)
    if not minutes or any(row.timestamp.date() != session_date for row in minutes):
        raise DataUnavailable("current-session minute data is required before alerting")
    if not settings["scanner"].get("allow_estimated_intraday_value", False) and any(
        row.traded_value is None for row in minutes
    ):
        raise ValueError("exact intraday traded value is unavailable and estimates are disabled")
    store.upsert_bars(minutes)
    now = datetime.now(minutes[-1].timestamp.tzinfo)
    fifteen = resample_session(minutes, 15, now=now)
    hourly_today = resample_session(minutes, 60, now=now)
    store.upsert_bars(fifteen)
    store.upsert_bars(hourly_today)
    hourly = load_bars(store, symbol.code, "60m", limit=220)
    fifteen_all = load_bars(store, symbol.code, "15m", limit=160)
    if strategy2.get("enabled", False):
        result = trend_pullback.evaluate(symbol, hourly, fifteen_all, strategy2)
        if result:
            results.append(result)
    if strategy3.get("enabled", False):
        result = w_reversal.evaluate(symbol, hourly, fifteen_all, strategy3)
        if result:
            results.append(result)
    return _record_results(store, results, completed_daily)


def load_bars(store: Store, symbol: str, timeframe: str, limit: int) -> list:
    from stock_scanner.models import Bar
    rows = store.connection.execute(
        """SELECT symbol,timeframe,timestamp,open,high,low,close,volume,traded_value,
                  estimated_traded_value,value_quality,is_complete,is_short_session_bar,
                  contains_closing_auction,source
             FROM bars WHERE symbol=? AND timeframe=? ORDER BY timestamp DESC LIMIT ?""",
        (symbol, timeframe, limit),
    ).fetchall()
    return [Bar(
        symbol=row[0], timeframe=row[1], timestamp=datetime.fromisoformat(row[2]),
        open=row[3], high=row[4], low=row[5], close=row[6], volume=row[7],
        traded_value=row[8], estimated_traded_value=row[9], value_quality=row[10],
        is_complete=bool(row[11]), is_short_session_bar=bool(row[12]),
        contains_closing_auction=bool(row[13]), source=row[14],
    ) for row in reversed(rows)]


def scan_weekly_symbol(
    symbol: Symbol, provider: Any, store: Store,
    settings: dict[str, Any], session_date: date,
) -> list[Evaluation]:
    """Scan weekly timeframe for Strategy #1 (Weekly Watch) & #4 (Weekly Compression)."""
    weekly = provider.weekly_bars(symbol, count=260)
    scan_week = session_date.isocalendar()[:2]
    completed_weekly = [
        row for row in weekly
        if row.is_complete and (
            row.timestamp.date().isocalendar()[:2] < scan_week
            or (session_date.weekday() >= 5
                and row.timestamp.date().isocalendar()[:2] == scan_week)
        )
    ]
    if len(completed_weekly) < 50:
        return []

    store.upsert_bars(completed_weekly)

    watch_config = settings.get("weekly_watch", {})
    compression_config = settings.get("weekly_compression", {})

    w1_res = weekly_watch.evaluate(symbol, completed_weekly, watch_config, session_date)
    w4_res = weekly_compression.evaluate(symbol, completed_weekly, compression_config, session_date)

    results = _select_signal(w1_res, w4_res, "#1", "#4")
    from stock_scanner.universe import get_stock_sector
    stock_sector = get_stock_sector(symbol.code)
    for r in results:
        if stock_sector:
            r.evidence["sector"] = stock_sector
        store.record_evaluation(r)
    return results


def scan_monthly_symbol(
    symbol: Symbol, provider: Any, store: Store,
    settings: dict[str, Any], session_date: date,
) -> list[Evaluation]:
    """Scan monthly timeframe for Strategy #1 (Monthly Watch) & #4 (Monthly Compression)."""
    watch_config = settings.get("monthly_watch", {})
    compression_config = settings.get("monthly_compression", {})
    if not watch_config.get("enabled", True) and not compression_config.get("enabled", True):
        return []

    monthly = provider.monthly_bars(symbol, count=120)
    completed_monthly = [
        row for row in monthly
        if row.is_complete
        and (row.timestamp.year, row.timestamp.month) < (session_date.year, session_date.month)
    ]
    if len(completed_monthly) < 25:
        return []

    store.upsert_bars(completed_monthly)

    watch_config = settings.get("monthly_watch", {})
    compression_config = settings.get("monthly_compression", {})

    m1_res = monthly_watch.evaluate(symbol, completed_monthly, watch_config, session_date)
    m4_res = monthly_compression.evaluate(symbol, completed_monthly, compression_config, session_date)

    results = _select_signal(m1_res, m4_res, "#1", "#4")
    from stock_scanner.universe import get_stock_sector
    stock_sector = get_stock_sector(symbol.code)
    for r in results:
        if stock_sector:
            r.evidence["sector"] = stock_sector
        store.record_evaluation(r)
    return results
