from __future__ import annotations

from datetime import date, datetime, timezone
import json
from typing import Any

from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.resample import resample_session
from stock_scanner.models import Evaluation, Symbol
from stock_scanner.storage import Store
from stock_scanner.strategies import (
    daily_compression,
    daily_medium_swing,
    daily_spring,
    daily_watch,
    monthly_compression,
    monthly_watch,
    trend_pullback,
    w_reversal,
    weekly_compression,
    weekly_watch,
)
from stock_scanner.universe import get_stock_sector
from stock_scanner.strategies import daily_recovery, ema30_rise_watch, major_daily, monthly_sma10
from stock_scanner.data.closed_hourly import expected_session, is_us, market_zone


def is_monthly_sma10_enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get('monthly_sma10', {}).get('enabled', False))


def is_daily_profile_enabled(settings: dict[str, Any]) -> bool:
    return bool(
        settings.get('daily_recovery', {}).get('enabled', False)
        or settings.get('major_daily', {}).get('enabled', False)
    )


def active_daily_policy(settings: dict[str, Any]) -> str:
    if is_monthly_sma10_enabled(settings):
        return monthly_sma10.POLICY
    return major_daily.POLICY if settings.get('major_daily', {}).get('enabled', False) else daily_recovery.POLICY


def scan_monthly_sma10_symbol(symbol, provider, store, settings, now):
    """Completed-month SMA10 ±band transition scanner with PF >= 5 quality gate."""
    cfg = settings.get('monthly_sma10', {})
    local_now = now.astimezone(market_zone(symbol))
    curr_ym = (local_now.year, local_now.month)
    monthly = provider.monthly_bars(symbol, count=150)
    completed = [
        b for b in monthly
        if b.is_complete and (b.timestamp.year, b.timestamp.month) < curr_ym
    ]
    if completed:
        store.upsert_bars(completed)
    event, reason = monthly_sma10.evaluate(symbol, completed, cfg)
    if event is not None:
        store.record_evaluation(event)
    basis_month = f'{completed[-1].timestamp.year:04d}-{completed[-1].timestamp.month:02d}' if completed else 'NONE'
    print(json.dumps({
        'symbol': symbol.code,
        'policy': monthly_sma10.POLICY,
        'basis_month': basis_month,
        'reason': reason,
    }, ensure_ascii=False))
    return [event] if event is not None else []


def scan_recovery_symbol(symbol, provider, store, settings, now):
    """A daily profile boundary; old strategies cannot leak into the new alerts."""
    config = settings.get('daily_recovery', {})
    day = expected_session(symbol, now)
    count = max(220, int(settings.get('scanner', {}).get('daily_history_bars', 220)))
    daily = daily_recovery.closed_daily(symbol, provider.daily_bars(symbol, count=count), day, now)
    limit_config = settings.get('scanner_us' if is_us(symbol) else 'scanner', {})
    limit_key = 'minimum_daily_value_usd' if is_us(symbol) else 'minimum_daily_value_krw'
    if sum(r.close*r.volume for r in daily[-20:])/20 < float(limit_config.get(limit_key, 0)):
        print(json.dumps({'symbol':symbol.code, 'daily_recovery':'LOW_TURNOVER'}))
        return []
    store.upsert_bars(daily)
    results: list[Evaluation] = []
    reasons: dict[str, Any] = {}
    if config.get('enabled', False) and config.get('liquidity_enabled', True):
        rec_results, rec_reasons = daily_recovery.structures(symbol, daily, config)
        reasons.update(rec_reasons)
        context = None
        if rec_results:
            hourly = provider.hourly_bars(symbol, day)
            context = daily_recovery.hourly_confirmation(symbol, hourly, daily)
            reasons['hourly'] = context.get('reason', 'QUALIFIED' if context['qualified'] else 'CLOSE_NOT_ABOVE_EMA9')
            if not context['qualified']:
                rec_results = []
        for result in rec_results:
            result.evidence['hourly'] = context
            store.record_evaluation(result)
        results.extend(rec_results)
    ema30_cfg = settings.get('ema30_rise', {})
    if ema30_cfg.get('enabled', False):
        ema30_event, ema30_reason = ema30_rise_watch.evaluate(symbol, daily, ema30_cfg)
        reasons[ema30_rise_watch.STAGE] = ema30_reason
        if ema30_event is not None:
            store.record_evaluation(ema30_event)
            results.append(ema30_event)
    major_cfg = settings.get('major_daily', {})
    if major_cfg.get('enabled', False):
        major_results, major_reasons = major_daily.evaluate_all(symbol, daily, major_cfg)
        reasons.update(major_reasons)
        for result in major_results:
            store.record_evaluation(result)
        results.extend(major_results)
    print(json.dumps({'symbol':symbol.code, 'policy':active_daily_policy(settings),
                      'basis_date':str(day), 'reasons':reasons}, ensure_ascii=False))
    return results


def _annotate_sector(results: list[Evaluation], symbol: Symbol) -> None:
    """Attach KRX/US sector metadata to evaluation evidence."""
    sector = get_stock_sector(symbol.code)
    if not sector:
        return
    for result in results:
        result.evidence["sector"] = sector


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


def _select_daily_signal(
    pullback: Evaluation | None,
    compression: Evaluation | None,
    spring: Evaluation | None = None,
    medium_swing: Evaluation | None = None,
) -> list[Evaluation]:
    if spring is None and medium_swing is None:
        return _select_signal(pullback, compression, "#2", "#4")
    candidates = [e for e in (medium_swing, pullback, spring, compression) if e is not None]
    if not candidates:
        return []
    if len(candidates) == 1:
        return candidates

    def priority(e: Evaluation) -> tuple[int, int, int, float]:
        is_med = 1 if e.stage == "DAILY_MEDIUM_SWING" else 0
        is_s = 1 if e.grade == "S" else 0
        if e.stage == "DAILY_MEDIUM_SWING":
            strat_weight = 3
        elif e.stage == "DAILY_WATCH":
            strat_weight = 2
        elif e.stage == "DAILY_SPRING":
            strat_weight = 1
        else:
            strat_weight = 0
        return (is_med, is_s, strat_weight, e.rr or 0.0)

    candidates.sort(key=priority, reverse=True)
    chosen = candidates[0]
    other_labels = [e.strategy.split()[0] for e in candidates if e is not chosen]
    chosen.evidence["also_matched"] = ", ".join(other_labels)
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
        if result.trigger and result.trigger > 0:
            result.evidence.setdefault("tp1_price", round(result.trigger * 1.02, 2))
            result.evidence.setdefault("tp1_pct", 2.0)
            result.evidence.setdefault("bep_price", round(result.trigger * 1.003, 2))
            result.evidence.setdefault("bep_offset_pct", 0.3)
        if daily_sma20 is not None:
            result.evidence.setdefault("runner_sma20", round(daily_sma20, 2))
        store.record_evaluation(result)
    return results


def scan_symbol(
    symbol: Symbol, provider: Any, store: Store,
    settings: dict[str, Any], session_date: date, *, now: datetime | None = None,
) -> list[Evaluation]:
    if is_daily_profile_enabled(settings):
        return scan_recovery_symbol(symbol, provider, store, settings, now or datetime.now(timezone.utc))
    is_us = symbol.market.upper() in ("NASDAQ", "NYSE", "AMEX")
    history_bars = int(settings.get("scanner", {}).get("daily_history_bars", 160))
    daily = provider.daily_bars(symbol, count=history_bars)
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

    watch_config = settings.get("daily_watch", {})
    compression_config = settings.get("daily_compression", {})
    spring_config = settings.get("daily_spring", {})
    medium_swing_config = settings.get("daily_medium_swing", {})
    if is_us:
        watch_config = {**watch_config, **settings.get("daily_watch_us", {})}
        compression_config = {**compression_config, **settings.get("daily_compression_us", {})}
        spring_config = {**spring_config, **settings.get("daily_spring_us", {})}
        medium_swing_config = {**medium_swing_config, **settings.get("daily_medium_swing_us", {})}

    daily_result = daily_watch.evaluate(symbol, completed_daily, watch_config, session_date)
    compression_result = daily_compression.evaluate(
        symbol, completed_daily, compression_config, session_date,
    )
    spring_result = daily_spring.evaluate(
        symbol, completed_daily, spring_config, session_date,
    )
    medium_swing_result = daily_medium_swing.evaluate(
        symbol, completed_daily, medium_swing_config, session_date,
    )
    results = _select_daily_signal(
        daily_result, compression_result, spring_result, medium_swing_result,
    )
    _annotate_sector(results, symbol)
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
    if settings.get('daily_recovery', {}).get('enabled', False):
        return []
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
    _annotate_sector(results, symbol)
    for r in results:
        store.record_evaluation(r)
    return results


def scan_monthly_symbol(
    symbol: Symbol, provider: Any, store: Store,
    settings: dict[str, Any], session_date: date,
) -> list[Evaluation]:
    """Scan monthly timeframe for Strategy #1 (Monthly Watch) & #4 (Monthly Compression)."""
    if settings.get('daily_recovery', {}).get('enabled', False):
        return []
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

    m1_res = monthly_watch.evaluate(symbol, completed_monthly, watch_config, session_date)
    m4_res = monthly_compression.evaluate(symbol, completed_monthly, compression_config, session_date)

    results = _select_signal(m1_res, m4_res, "#1", "#4")
    _annotate_sector(results, symbol)
    for r in results:
        store.record_evaluation(r)
    return results
