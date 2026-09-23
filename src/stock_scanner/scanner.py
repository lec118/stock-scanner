from __future__ import annotations

from datetime import date, datetime
from typing import Any

from stock_scanner.data.naver import NaverProvider
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.resample import resample_session
from stock_scanner.models import Evaluation, Symbol
from stock_scanner.storage import Store
from stock_scanner.strategies import daily_compression, daily_watch, trend_pullback, w_reversal


def _select_daily_signal(pullback: Evaluation | None, compression: Evaluation | None) -> list[Evaluation]:
    """One symbol/day produces one recommendation, with an explicit tie rule."""
    if pullback is None:
        return [compression] if compression else []
    if compression is None:
        return [pullback]
    chosen = compression if compression.grade == "S" and pullback.grade != "S" else pullback
    chosen.evidence["also_matched"] = "#2" if chosen is compression else "#4"
    return [chosen]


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
    daily_result = daily_watch.evaluate(
        symbol, completed_daily, settings.get("daily_watch", {}), session_date,
    )
    compression_result = daily_compression.evaluate(
        symbol, completed_daily, settings.get("daily_compression", {}), session_date,
    )
    results = _select_daily_signal(daily_result, compression_result)
    if results and results[0] is compression_result:
        _annotate_opening_gap(compression_result, daily, session_date)

    governor_config = settings.get("ai_governor", {})
    if governor_config.get("enabled", False) and results:
        regime_state = settings.get("_regime_state")
        if regime_state and regime_state.get("regime") != "UNKNOWN":
            regime = regime_state.get("regime", "UNKNOWN")
            for r in results:
                r.evidence["market_regime"] = regime

            if regime == "BEAR" and governor_config.get("bear_market_action", "block") == "block":
                return []
            if regime == "CHOP" and governor_config.get("chop_market_filter") == "s_grade_only":
                results = [r for r in results if r.grade == "S"]
                if not results:
                    return []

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
