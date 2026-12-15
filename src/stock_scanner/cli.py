from __future__ import annotations

import argparse
import json
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from stock_scanner.config import env, load_env_file, load_settings
from stock_scanner.data.naver import NaverProvider
from stock_scanner.data.naver_us import NaverUSProvider
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.resample import resample_session
from stock_scanner.data.us import USDailyProvider
from stock_scanner.data.yahoo import YahooProvider
from stock_scanner.research.replay import load_verified_csv
from stock_scanner.scanner import (
    active_daily_policy,
    is_daily_profile_enabled,
    is_monthly_sma10_enabled,
    scan_monthly_sma10_symbol,
    scan_monthly_symbol,
    scan_symbol,
    scan_weekly_symbol,
)
from stock_scanner.scheduler import DailyJob, run_daily_jobs
from stock_scanner.signals import render_summary, render_telegram, render_candidate_batch
from stock_scanner.storage import Store
from stock_scanner.telegram import TelegramSender, send_once, send_batch
from stock_scanner.universe import NaverUniverseProvider, load_symbols, refresh_symbols_file
from stock_scanner.universe_us import NaverUSUniverseProvider, refresh_us_symbols_file
from stock_scanner.data.closed_hourly import expected_session

KST = timezone(timedelta(hours=9), name="KST")


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def resolve(root: Path, value: str) -> Path:
    target = Path(value)
    return target if target.is_absolute() else root / target


def provider_from(settings: dict) -> NaverProvider:
    config = settings["naver"]
    return NaverProvider(
        timeout=float(config["request_timeout_seconds"]),
        min_interval=float(config["minimum_request_interval_seconds"]),
        user_agent=str(config["user_agent"]),
    )


def command_probe(args: argparse.Namespace, root: Path, settings: dict) -> int:
    symbols = {row.code: row for row in load_symbols(resolve(root, settings["scanner"]["symbols_file"]))}
    symbol = symbols.get(args.code.zfill(6))
    if not symbol:
        print(f"unknown symbol in universe: {args.code}", file=sys.stderr)
        return 2
    reports = provider_from(settings).probe(symbol, datetime.now(KST).date())
    print(json.dumps([asdict(report) for report in reports], ensure_ascii=False, indent=2))
    return 0


def us_provider_from(settings: dict) -> USDailyProvider:
    naver_config = settings.get("naver", {})
    yahoo_config = settings.get("yahoo", {})
    primary = NaverUSProvider(
        timeout=float(naver_config.get("request_timeout_seconds", 15)),
        min_interval=float(naver_config.get("minimum_request_interval_seconds", 0.15)),
        user_agent=str(naver_config.get("user_agent", "Mozilla/5.0 KRXStockScanner/0.1")),
    )
    fallback = YahooProvider(
        timeout=float(yahoo_config.get("request_timeout_seconds", 12)),
        min_interval=float(yahoo_config.get("minimum_request_interval_seconds", 0.10)),
        user_agent=str(yahoo_config.get("user_agent", "Mozilla/5.0 KRXStockScanner/0.1")),
    )
    return USDailyProvider(primary, fallback)


def make_scan_once(root: Path, settings: dict, market: str = "krx", timeframe: str = "daily"):
    is_us = market.lower() in ("us", "nasdaq", "nyse")
    market_tag = "US" if is_us else "KRX"

    if is_us:
        symbols_rel = settings.get("scanner_us", {}).get("symbols_file", "data/reference/symbols_us.csv")
        provider = us_provider_from(settings)
    else:
        symbols_rel = settings["scanner"]["symbols_file"]
        provider = provider_from(settings)

    symbols_path = resolve(root, symbols_rel)
    db_path = resolve(root, settings["scanner"]["database"])
    store = Store(db_path)
    from stock_scanner.tracker import PerformanceTracker
    tracker = PerformanceTracker(db_path)

    telegram_config = settings.get("telegram", {})
    recovery_only = is_daily_profile_enabled(settings)
    monthly_sma10_only = is_monthly_sma10_enabled(settings)
    recovery_cache = {}
    opening_config = settings.get('opening_alerts', {})
    opening_alerts = (recovery_only or monthly_sma10_only) and bool(opening_config.get('enabled', False))
    max_data_attempts = max(1, int(opening_config.get('max_data_attempts', 3)))
    data_attempts = {}
    sender = None
    if telegram_config.get("enabled"):
        sender = TelegramSender(env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID"))

    def scan_once() -> bool:
        symbols = load_symbols(symbols_path) if symbols_path.exists() else []
        funnel = {
            "market": market_tag,
            "timeframe": timeframe,
            "universe": len(symbols),
            "data_valid": 0,
            "evaluations": 0,
            "alerts": 0,
            "already_sent": 0,
            "delivery_failed": 0,
            "delivery_busy": 0,
            "filtered_alerts": 0,
            "errors": [],
        }
        delivery_failed = False
        data_failed = False
        now_kst = datetime.now(KST)
        today = now_kst.date()
        notification_day = now_kst.astimezone(ZoneInfo('America/New_York')).date() if is_us and opening_alerts else today
        batch_period = f'{notification_day.year:04d}-{notification_day.month:02d}' if monthly_sma10_only else notification_day.isoformat()
        batch_identity = f'OPENING_BATCH_V1:{active_daily_policy(settings)}:{market_tag}:{batch_period}'
        if opening_alerts and sender:
            pending = store.get_alert_batch(batch_identity)
            if pending is not None:
                delivery = send_batch(store, sender, batch_identity, pending)
                print(json.dumps(dict(market=market_tag, batch_replay=True,
                                      summary_delivery=delivery['status'], batch_delivery=delivery)), flush=True)
                return delivery['status'] in ('sent', 'already_sent')
        batch_candidates = {}
        if opening_alerts:
            data_attempts.setdefault(notification_day, 0)
            for old_day in list(data_attempts):
                if old_day != notification_day:
                    del data_attempts[old_day]
        scan_date = (
            today + timedelta(days=1)
            if (not is_us and timeframe == "daily" and (now_kst.hour, now_kst.minute) >= (15, 35))
            else today
        )
        for symbol in symbols:
            try:
                if monthly_sma10_only:
                    results = scan_monthly_sma10_symbol(symbol, provider, store, settings, now_kst)
                elif timeframe == "weekly":
                    results = scan_weekly_symbol(symbol, provider, store, settings, today)
                elif timeframe == "monthly":
                    results = scan_monthly_symbol(symbol, provider, store, settings, today)
                else:
                    if recovery_only:
                        key = (symbol.code, expected_session(symbol, now_kst))
                        if key not in recovery_cache:
                            results = scan_symbol(symbol, provider, store, settings, scan_date, now=now_kst)
                            # Failed hourly fetches retry; successful peers need no new calls.
                            recovery_cache[key] = results
                        results = recovery_cache[key]
                        for old_key in [k for k in recovery_cache if k[0] == symbol.code and k != key]:
                            del recovery_cache[old_key]
                    else:
                        results = scan_symbol(symbol, provider, store, settings, scan_date)
                funnel["data_valid"] += 1
                funnel["evaluations"] += len(results)
                for result in results:
                    if result.stage == "DAILY_200_BOUNCE":
                        continue  # the 200 bounce is still evaluated but never alerted or listed
                    if result.stage in {
                        "CANDIDATE", "DAILY_MEDIUM_SWING", "DAILY_WATCH", "DAILY_RECOVERY",
                        "DAILY_EMA30_RISE", "DAILY_RSI2_PULLBACK", "DAILY_TURTLE_BREAKOUT",
                        "MONTHLY_SMA10_UP", "MONTHLY_SMA10_DOWN",
                        "DAILY_COMPRESSION_WATCH", "DAILY_SPRING",
                        "WEEKLY_WATCH", "WEEKLY_COMPRESSION",
                        "MONTHLY_WATCH", "MONTHLY_COMPRESSION",
                    } and not telegram_config.get("candidate_alerts", True):
                        funnel['filtered_alerts'] += 1
                        continue
                    if result.stage == "ENTRY_CONFIRMED" and not telegram_config.get("entry_alerts", True):
                        funnel['filtered_alerts'] += 1
                        continue
                    identity = result.identity()
                    if opening_alerts:
                        batch_candidates[identity] = result
                        continue  # Only the final market-wide report may send.
                    if store.alert_exists(identity):
                        funnel['already_sent'] += 1
                        continue
                    message = render_telegram(result)
                    if sender:
                        delivery_status = send_once(store, sender, identity, message)
                        if delivery_status == 'sent':
                            funnel["alerts"] += 1
                            if not recovery_only:
                                tracker.record_recommendation(result)
                        elif delivery_status == 'already_sent':
                            funnel['already_sent'] += 1
                        else:
                            funnel['delivery_busy' if delivery_status == 'busy' else 'delivery_failed'] += 1
                            delivery_failed = True
                    else:
                        print(message)
                        print()
                        store.record_alert(identity, "stdout", "telegram disabled")
                        funnel["alerts"] += 1
                        if not recovery_only:
                            tracker.record_recommendation(result)
            except Exception as exc:
                data_failed = True
                funnel["errors"].append(f"{symbol.code}:{type(exc).__name__}:{exc}")

        # Report an all-data failure as well: otherwise the US job can run
        # successfully yet stay completely silent when every provider fails.
        data_retry_exhausted = False
        if opening_alerts and data_failed:
            data_attempts[notification_day] += 1
            data_retry_exhausted = data_attempts[notification_day] >= max_data_attempts
        if opening_alerts:
            funnel['data_retry_exhausted'] = data_retry_exhausted
            if data_failed and not data_retry_exhausted:
                funnel['summary_delivery'] = 'WAITING_FOR_DATA_RETRY'
                print(json.dumps(funnel, ensure_ascii=False), flush=True)
                return False
            # No page means nothing to show: stay silent.
            max_per_strategy = settings.get('major_daily', {}).get('max_per_strategy')
            report_label = batch_period if monthly_sma10_only else notification_day
            pages = (render_candidate_batch(market_tag, report_label, list(batch_candidates.values()),
                                            funnel['universe'], funnel['data_valid'],
                                            filtered=funnel['filtered_alerts'],
                                            max_per_strategy=max_per_strategy)
                     if batch_candidates or telegram_config.get('heartbeat_enabled') else [])
            if pages:
                if sender:
                    delivery = send_batch(store, sender, batch_identity, pages)
                    funnel['summary_delivery'] = delivery['status']
                    funnel['batch_delivery'] = delivery
                    funnel['batch_candidate_count'] = len(batch_candidates)
                    funnel['messages_sent'] = delivery['sent']
                    if delivery['status'] == 'sent':
                        funnel['alerts'] = len(batch_candidates)
                    delivery_failed = delivery['status'] not in ('sent', 'already_sent')
                else:
                    for page in pages:
                        print(page)
                    funnel['summary_delivery'] = 'TELEGRAM_DISABLED'
            print(json.dumps(funnel, ensure_ascii=False), flush=True)
            return not delivery_failed
        if (sender and telegram_config.get("heartbeat_enabled") and funnel["alerts"] == 0
                and not (recovery_only and funnel['evaluations'] > 0 and not data_failed)):
            card_timeframe = 'daily-recovery' if recovery_only else timeframe
            heartbeat_id = f"HEARTBEAT:{market_tag}:{card_timeframe.upper()}:{today.isoformat()}"
            if not store.alert_exists(heartbeat_id):
                summary_msg = render_summary(
                    market_tag, funnel["universe"], funnel["data_valid"], funnel["evaluations"], timeframe=card_timeframe,
                )
                if recovery_only and data_failed:
                    summary_msg += '\n⚠️ 일부 데이터 미확인 · 확인 실패 종목은 재시도합니다.'
                delivery_status = send_once(store, sender, heartbeat_id, summary_msg)
                funnel['summary_delivery'] = delivery_status
                if delivery_status not in ('sent', 'already_sent'):
                    delivery_failed = True

        print(json.dumps(funnel, ensure_ascii=False), flush=True)
        # Keep the scheduled job retryable when every provider request failed.
        # The warning identity is deduplicated, so retries do not spam Telegram.
        return funnel["data_valid"] > 0 and not delivery_failed and not (recovery_only and data_failed)

    return scan_once, store, tracker


def make_morning_briefing_once(root: Path, settings: dict, *, force: bool = False):
    from stock_scanner.morning_briefing import generate_live_morning_briefing, render_morning_briefing

    symbols_path = resolve(root, settings["scanner"]["symbols_file"])
    db_path = resolve(root, settings["scanner"]["database"])
    store = Store(db_path)

    telegram_config = settings.get("telegram", {})
    sender = None
    if telegram_config.get("enabled"):
        sender = TelegramSender(env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID"))

    def briefing_once() -> bool:
        symbols = load_symbols(symbols_path) if symbols_path.exists() else []
        today = datetime.now(KST).date()
        briefing_id = f"MORNING_BRIEFING:KRX:{today.isoformat()}"
        if not force and store.alert_exists(briefing_id):
            print(json.dumps({"job": "KRX_MORNING_BRIEFING", "status": "already_sent", "date": today.isoformat()}))
            return True

        report = generate_live_morning_briefing(symbols, settings=settings)
        if report.total_scanned == 0:
            print(json.dumps({"job": "KRX_MORNING_BRIEFING", "status": "no_data", "date": today.isoformat()}))
            return False

        if not force and store.alert_exists(briefing_id):
            print(json.dumps({"job": "KRX_MORNING_BRIEFING", "status": "already_sent", "date": today.isoformat()}))
            return True

        message = render_morning_briefing(report)
        if sender:
            delivery = sender.send(message)
            store.record_alert(briefing_id, "sent" if delivery.ok else "failed", delivery.detail)
            print(json.dumps({
                "job": "KRX_MORNING_BRIEFING",
                "status": "sent" if delivery.ok else "failed",
                "scanned": report.total_scanned,
                "picks": [p.symbol.name for p in report.vdu_picks],
            }, ensure_ascii=False))
            return delivery.ok
        else:
            print(message)
            print()
            store.record_alert(briefing_id, "stdout", "telegram disabled")
            return True

    return briefing_once, store


def command_run(args: argparse.Namespace, root: Path, settings: dict) -> int:
    target_market = getattr(args, "market", "all").lower()
    markets = ["krx", "us"] if target_market == "all" else [target_market]
    us_enabled = bool(settings.get("scanner_us", {}).get("enabled", False))
    if target_market == "us" and not us_enabled:
        print("US scanner is disabled in config/settings.toml", file=sys.stderr)
        return 2
    if not us_enabled:
        markets = [market for market in markets if market != "us"]

    target_timeframe = getattr(args, "timeframe", "daily").lower()
    recovery_only = is_daily_profile_enabled(settings)
    monthly_sma10_only = is_monthly_sma10_enabled(settings)
    if recovery_only and not monthly_sma10_only and target_timeframe != 'daily':
        print('회복/200반등 프로필: --timeframe daily만 사용합니다. 기존 알림은 비활성입니다.', file=sys.stderr)
        return 2
    if monthly_sma10_only:
        timeframes = ["monthly"]
    else:
        timeframes = ["daily", "weekly"] if target_timeframe == "all" else [target_timeframe]
        if "us" in markets and any(tf in ("monthly", "morning") for tf in timeframes):
            if target_market == "us":
                print("Morning/Monthly scans currently support KRX only", file=sys.stderr)
                return 2
            markets = [m for m in markets if m != "us"]

    if args.once:
        all_success = True
        for market in markets:
            for tf in timeframes:
                if tf == "morning":
                    briefing_once, store_mb = make_morning_briefing_once(root, settings, force=True)
                    try:
                        if not briefing_once():
                            all_success = False
                    finally:
                        store_mb.close()
                    continue
                scan_once, store, tracker = make_scan_once(root, settings, market=market, timeframe=tf)
                try:
                    if not scan_once():
                        all_success = False
                finally:
                    tracker.close()
                    store.close()
        return 0 if all_success else 1

    jobs: list[DailyJob] = []
    resources = []
    vdu_only = bool(settings.get("scanner", {}).get("vdu_only", False)) and not recovery_only and not monthly_sma10_only
    try:
        if monthly_sma10_only:
            for market in markets:
                scan_once, store, tracker = make_scan_once(root, settings, market=market, timeframe="monthly")
                resources.append((store, tracker))
                jobs.append(DailyJob(
                    name=f"{market.upper()}_MONTHLY_SMA10",
                    scan_once=scan_once,
                    hour=9,
                    minute=30 if market == "us" else 0,
                    weekdays=frozenset({0, 1, 2, 3, 4}),
                    cadence="monthly",
                    timezone_name="America/New_York" if market == "us" else "Asia/Seoul",
                    end_time=(16, 0) if market == "us" else (15, 30),
                ))
            registered = ", ".join(
                f"{job.name}@{job.hour:02d}:{job.minute:02d} {job.timezone_name} (monthly)"
                for job in jobs
            )
            print(f"[Scheduler] registered jobs={registered}", flush=True)
            run_daily_jobs(jobs, poll_seconds=int(settings.get("scanner", {}).get("poll_seconds", 60)))
            return 0

        if not recovery_only and "krx" in markets and bool(settings.get("morning_briefing", {}).get("enabled", True)):
            mb_cfg = settings.get("morning_briefing", {})
            briefing_once, store_mb = make_morning_briefing_once(root, settings)
            resources.append((store_mb, None))
            jobs.append(DailyJob(
                name="KRX_MORNING_BRIEFING",
                scan_once=briefing_once,
                hour=int(mb_cfg.get("hour", 8)),
                minute=int(mb_cfg.get("minute", 50)),
                weekdays=frozenset({0, 1, 2, 3, 4}),
            ))

        if not vdu_only:
            for market in markets:
                scan_once, store, tracker = make_scan_once(root, settings, market=market, timeframe="daily")
                resources.append((store, tracker))
                scanner_config = settings.get("scanner_us" if market == "us" else "scanner", {})
                hour_key = "daily_scan_hour_kst" if market == "us" else "daily_scan_hour"
                minute_key = "daily_scan_minute_kst" if market == "us" else "daily_scan_minute"
                weekdays = frozenset({1, 2, 3, 4, 5} if market == "us" else {0, 1, 2, 3, 4})
                if recovery_only and settings.get('opening_alerts', {}).get('enabled', False):
                    jobs.append(DailyJob(
                        name=f"{market.upper()}_DAILY", scan_once=scan_once,
                        hour=9, minute=30 if market == 'us' else 0,
                        weekdays=frozenset({0, 1, 2, 3, 4}),
                        timezone_name='America/New_York' if market == 'us' else 'Asia/Seoul',
                        end_time=(16, 0) if market == 'us' else (15, 30),
                    ))
                else:
                    jobs.append(DailyJob(
                        name=f"{market.upper()}_DAILY", scan_once=scan_once,
                        hour=int(scanner_config.get(hour_key, 6 if market == "us" else 15)),
                        minute=int(scanner_config.get(minute_key, 30 if market == "us" else 40)),
                        weekdays=weekdays,
                    ))

            if "us" in markets and not recovery_only:
                scan_weekly_us, store_w_us, tracker_w_us = make_scan_once(root, settings, market="us", timeframe="weekly")
                resources.append((store_w_us, tracker_w_us))
                jobs.append(DailyJob(
                    name="US_WEEKLY", scan_once=scan_weekly_us,
                    hour=6, minute=35,
                    weekdays=frozenset({5}),
                ))

            if "krx" in markets and not recovery_only:
                scan_weekly, store_w, tracker_w = make_scan_once(root, settings, market="krx", timeframe="weekly")
                resources.append((store_w, tracker_w))
                jobs.append(DailyJob(
                    name="KRX_WEEKLY", scan_once=scan_weekly,
                    hour=9, minute=0,
                    weekdays=frozenset({5}),
                ))

                monthly_enabled = bool(
                    settings.get("monthly_watch", {}).get("enabled", False)
                    or settings.get("monthly_compression", {}).get("enabled", False)
                )
                if monthly_enabled:
                    scan_monthly, store_m, tracker_m = make_scan_once(root, settings, market="krx", timeframe="monthly")
                    resources.append((store_m, tracker_m))
                    jobs.append(DailyJob(
                        name="KRX_MONTHLY", scan_once=scan_monthly,
                        hour=16, minute=30,
                        weekdays=frozenset({0, 1, 2, 3, 4}),
                        cadence="monthly",
                    ))

        print("[Scheduler] registered jobs=" + ", ".join(
            f"{job.name}@{job.hour:02d}:{job.minute:02d} {job.timezone_name}" for job in jobs
        ), flush=True)
        run_daily_jobs(jobs, int(settings.get("scanner", {}).get("poll_seconds", 60)))
    finally:
        for store, tracker in resources:
            if tracker is not None:
                tracker.close()
            store.close()
    return 0



def command_import(args: argparse.Namespace, root: Path, settings: dict) -> int:
    store = Store(resolve(root, settings["scanner"]["database"]))
    try:
        bars = load_verified_csv(args.path, args.code.zfill(6), args.timeframe)
        store.upsert_bars(bars)
        print(json.dumps({"imported": len(bars), "symbol": args.code.zfill(6), "timeframe": args.timeframe}))
    finally:
        store.close()
    return 0


def command_sync_today(args: argparse.Namespace, root: Path, settings: dict) -> int:
    symbols = load_symbols(resolve(root, settings["scanner"]["symbols_file"]))
    if args.code:
        symbols = [row for row in symbols if row.code == args.code.zfill(6)]
    provider = provider_from(settings)
    store = Store(resolve(root, settings["scanner"]["database"]))
    today = datetime.now(KST).date()
    summary = {"ok": 0, "errors": []}
    try:
        for symbol in symbols:
            try:
                minute = provider.intraday_minutes(symbol, today)
                store.upsert_bars(minute)
                store.upsert_bars(resample_session(minute, 5))
                store.upsert_bars(resample_session(minute, 15))
                store.upsert_bars(resample_session(minute, 60))
                store.upsert_bars(provider.daily_bars(symbol))
                summary["ok"] += 1
            except DataUnavailable as exc:
                summary["errors"].append(f"{symbol.code}:{exc}")
    finally:
        store.close()
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["ok"] else 1


def command_refresh_universe(args: argparse.Namespace, root: Path, settings: dict) -> int:
    market = getattr(args, "market", "all").lower()
    results = {}

    if market in ("krx", "all"):
        config = settings.get("universe", {})
        provider = NaverUniverseProvider(
            timeout=float(settings["naver"]["request_timeout_seconds"]),
            min_interval=float(settings["naver"]["minimum_request_interval_seconds"]),
            maximum_debt_ratio=float(config.get("maximum_debt_ratio", 300)),
        )
        counts_krx = refresh_symbols_file(
            resolve(root, settings["scanner"]["symbols_file"]), provider,
            minimum_market_cap_krw=int(config.get("minimum_market_cap_krw", 30_000_000_000)),
            minimum_trading_value_krw=int(config.get("minimum_trading_value_krw", 5_000_000_000)),
            limit_per_market=int(args.limit_per_market or config.get("limit_per_market", 120)),
        )
        results["krx"] = counts_krx

    if market in ("us", "all"):
        naver_config = settings.get("naver", {})
        us_provider = NaverUSUniverseProvider(
            timeout=float(naver_config.get("request_timeout_seconds", 15)),
            min_interval=float(naver_config.get("minimum_request_interval_seconds", 0.15)),
        )
        counts_us = refresh_us_symbols_file(
            resolve(root, settings.get("scanner_us", {}).get("symbols_file", "data/reference/symbols_us.csv")),
            us_provider,
            minimum_market_cap_usd=float(settings.get("scanner_us", {}).get("minimum_market_cap_usd", 1_000_000_000)),
            minimum_trading_value_usd=float(settings.get("scanner_us", {}).get("minimum_daily_value_usd", 10_000_000)),
            limit_per_exchange=int(args.limit_per_market or 60),
        )
        results["us"] = counts_us

    print(json.dumps(results if market == "all" else (results.get(market) or results), ensure_ascii=False, indent=2))
    return 0


def command_status(root: Path, settings: dict) -> int:
    krx_symbols_path = resolve(root, settings["scanner"]["symbols_file"])
    us_symbols_path = resolve(root, settings.get("scanner_us", {}).get("symbols_file", "data/reference/symbols_us.csv"))
    krx_symbols = load_symbols(krx_symbols_path) if krx_symbols_path.exists() else []
    us_symbols = load_symbols(us_symbols_path) if us_symbols_path.exists() else []

    store = Store(resolve(root, settings["scanner"]["database"]))
    try:
        counts = dict(store.connection.execute("SELECT timeframe,COUNT(*) FROM bars GROUP BY timeframe").fetchall())
        alerts = store.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
        evaluations = store.connection.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
    finally:
        store.close()
    print(json.dumps({
        "mode": "recommendation-only", "orders": "not implemented",
        "universe_krx": {
            "total": len(krx_symbols),
            "kospi": sum(row.market == "KOSPI" for row in krx_symbols),
            "kosdaq": sum(row.market == "KOSDAQ" for row in krx_symbols),
        },
        "universe_us": {
            "total": len(us_symbols),
            "nasdaq": sum(row.market == "NASDAQ" for row in us_symbols),
            "nyse": sum(row.market == "NYSE" for row in us_symbols),
        },
        "bars": counts, "evaluations": evaluations, "alerts": alerts,
        "telegram_enabled": bool(settings["telegram"].get("enabled")),
        "alert_profile": "DAILY_RECOVERY_V1" if settings.get("daily_recovery", {}).get("enabled") else "legacy",
        "confirmation": ("closed daily + last full regular-session 1h close > EMA9 (30-bar seed)"
                         if settings.get("daily_recovery", {}).get("enabled") else "legacy strategy settings"),
        "historical_intraday": "requires verified CSV or official broker adapter",
        "calendar": "weekday fallback; official holiday adapter pending",
    }, ensure_ascii=False, indent=2))
    return 0


def command_tracker(args: argparse.Namespace, root: Path, settings: dict) -> int:
    from stock_scanner.tracker import PerformanceTracker

    db_path = resolve(root, settings["scanner"]["database"])
    tracker = PerformanceTracker(db_path)
    try:
        report = tracker.render_telegram_report()
        print(report)
        if getattr(args, "telegram", False):
            token = env("TELEGRAM_BOT_TOKEN")
            chat_id = env("TELEGRAM_CHAT_ID")
            if token and chat_id:
                sender = TelegramSender(token, chat_id)
                delivery = sender.send(report)
                print(f"[Tracker] Telegram send: {'SUCCESS' if delivery.ok else 'FAILED'}")
    finally:
        tracker.close()
    return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="KRX & US closed-daily recovery / SMA200 bounce alerts (no trading)"
    )
    result.add_argument("--config", default="config/settings.toml")
    commands = result.add_subparsers(dest="command", required=True)
    probe = commands.add_parser("probe-data", help="verify actual Naver coverage")
    probe.add_argument("--code", default="005930")
    sync = commands.add_parser("sync-today", help="save current regular-session bars")
    sync.add_argument("--code")
    run = commands.add_parser("run", help="scan and optionally send alerts")
    run.add_argument("--market", choices=["krx", "us", "all"], default="all", help="target market (krx, us, or all)")
    run.add_argument("--timeframe", choices=["morning", "daily", "weekly", "monthly", "all"], default="daily", help="scan timeframe: morning, daily, weekly, monthly, or all")
    run.add_argument("--once", action="store_true")
    imported = commands.add_parser("import-csv", help="import verified historical bars")
    imported.add_argument("path")
    imported.add_argument("--code", required=True)
    imported.add_argument("--timeframe", choices=["1m", "5m", "15m", "60m", "1d"], required=True)
    refresh = commands.add_parser("refresh-universe", help="refresh liquid common stocks with financial health checks")
    refresh.add_argument("--market", choices=["krx", "us", "all"], default="all", help="target market (krx, us, or all)")
    refresh.add_argument("--limit-per-market", type=int)
    tr_parser = commands.add_parser("tracker", help="view paper trading performance and PnL logs")
    tr_parser.add_argument("--telegram", action="store_true", help="send tracker report to Telegram")
    commands.add_parser("status")
    return result


def main() -> None:
    args = parser().parse_args()
    root = project_root()
    load_env_file(root / ".env")
    settings = load_settings(resolve(root, args.config))
    if args.command == "probe-data":
        code = command_probe(args, root, settings)
    elif args.command == "sync-today":
        code = command_sync_today(args, root, settings)
    elif args.command == "run":
        code = command_run(args, root, settings)
    elif args.command == "import-csv":
        code = command_import(args, root, settings)
    elif args.command == "refresh-universe":
        code = command_refresh_universe(args, root, settings)
    elif args.command == "tracker":
        code = command_tracker(args, root, settings)
    else:
        code = command_status(root, settings)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
