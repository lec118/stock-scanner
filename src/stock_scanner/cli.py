from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from stock_scanner.config import env, load_env_file, load_settings
from stock_scanner.data.naver import NaverProvider
from stock_scanner.data.provider import DataUnavailable
from stock_scanner.data.resample import resample_session
from stock_scanner.research.replay import load_verified_csv
from stock_scanner.scanner import scan_symbol
from stock_scanner.scheduler import run_loop
from stock_scanner.signals import render_telegram
from stock_scanner.storage import Store
from stock_scanner.telegram import TelegramSender
from stock_scanner.universe import NaverUniverseProvider, load_symbols, refresh_symbols_file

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


def make_scan_once(root: Path, settings: dict):
    symbols_path = resolve(root, settings["scanner"]["symbols_file"])
    store = Store(resolve(root, settings["scanner"]["database"]))
    provider = provider_from(settings)
    telegram_config = settings["telegram"]
    sender = None
    if telegram_config.get("enabled"):
        sender = TelegramSender(env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID"))

    def scan_once() -> bool:
        symbols = load_symbols(symbols_path)
        funnel = {"universe": len(symbols), "data_valid": 0, "evaluations": 0, "alerts": 0, "errors": []}
        delivery_failed = False
        today = datetime.now(KST).date()
        for symbol in symbols:
            try:
                results = scan_symbol(symbol, provider, store, settings, today)
                funnel["data_valid"] += 1
                funnel["evaluations"] += len(results)
                for result in results:
                    if result.stage in {"CANDIDATE", "DAILY_WATCH", "DAILY_COMPRESSION_WATCH"} and not telegram_config.get("candidate_alerts", True):
                        continue
                    if result.stage == "ENTRY_CONFIRMED" and not telegram_config.get("entry_alerts", True):
                        continue
                    identity = result.identity()
                    if store.alert_exists(identity):
                        continue
                    message = render_telegram(result)
                    if sender:
                        delivery = sender.send(message)
                        store.record_alert(identity, "sent" if delivery.ok else "failed", delivery.detail)
                        if delivery.ok:
                            funnel["alerts"] += 1
                        else:
                            delivery_failed = True
                    else:
                        print(message)
                        print()
                        store.record_alert(identity, "stdout", "telegram disabled")
                        funnel["alerts"] += 1
            except Exception as exc:
                funnel["errors"].append(f"{symbol.code}:{type(exc).__name__}:{exc}")
        print(json.dumps(funnel, ensure_ascii=False))
        return not delivery_failed

    return scan_once, store


def command_run(args: argparse.Namespace, root: Path, settings: dict) -> int:
    scan_once, store = make_scan_once(root, settings)
    try:
        if args.once:
            if not scan_once():
                return 1
        else:
            scanner_config = settings["scanner"]
            run_loop(
                scan_once,
                int(scanner_config["poll_seconds"]),
                daily_only=bool(scanner_config.get("daily_only", False)),
                daily_scan_hour=int(scanner_config.get("daily_scan_hour", 9)),
                daily_scan_minute=int(scanner_config.get("daily_scan_minute", 5)),
            )
    finally:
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
    config = settings.get("universe", {})
    provider = NaverUniverseProvider(
        timeout=float(settings["naver"]["request_timeout_seconds"]),
        min_interval=float(settings["naver"]["minimum_request_interval_seconds"]),
        maximum_debt_ratio=float(config.get("maximum_debt_ratio", 300)),
    )
    counts = refresh_symbols_file(
        resolve(root, settings["scanner"]["symbols_file"]), provider,
        minimum_market_cap_krw=int(config.get("minimum_market_cap_krw", 30_000_000_000)),
        minimum_trading_value_krw=int(config.get("minimum_trading_value_krw", 5_000_000_000)),
        limit_per_market=int(args.limit_per_market or config.get("limit_per_market", 120)),
    )
    print(json.dumps(counts, ensure_ascii=False, indent=2))
    return 0


def command_status(root: Path, settings: dict) -> int:
    symbols = load_symbols(resolve(root, settings["scanner"]["symbols_file"]))
    store = Store(resolve(root, settings["scanner"]["database"]))
    try:
        counts = dict(store.connection.execute("SELECT timeframe,COUNT(*) FROM bars GROUP BY timeframe").fetchall())
        alerts = store.connection.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]
        evaluations = store.connection.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
    finally:
        store.close()
    print(json.dumps({
        "mode": "recommendation-only", "orders": "not implemented",
        "universe": {
            "total": len(symbols),
            "kospi": sum(row.market == "KOSPI" for row in symbols),
            "kosdaq": sum(row.market == "KOSDAQ" for row in symbols),
        },
        "bars": counts, "evaluations": evaluations, "alerts": alerts,
        "telegram_enabled": bool(settings["telegram"].get("enabled")),
        "historical_intraday": "requires verified CSV or official broker adapter",
        "calendar": "weekday fallback; official holiday adapter pending",
    }, ensure_ascii=False, indent=2))
    return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="KRX completed-daily #2/#4 recommender (no trading)"
    )
    result.add_argument("--config", default="config/settings.toml")
    commands = result.add_subparsers(dest="command", required=True)
    probe = commands.add_parser("probe-data", help="verify actual Naver coverage")
    probe.add_argument("--code", default="005930")
    sync = commands.add_parser("sync-today", help="save current regular-session bars")
    sync.add_argument("--code")
    run = commands.add_parser("run", help="scan and optionally send alerts")
    run.add_argument("--once", action="store_true")
    imported = commands.add_parser("import-csv", help="import verified historical bars")
    imported.add_argument("path")
    imported.add_argument("--code", required=True)
    imported.add_argument("--timeframe", choices=["1m", "5m", "15m", "60m", "1d"], required=True)
    refresh = commands.add_parser("refresh-universe", help="refresh liquid KOSPI/KOSDAQ common stocks from Naver")
    refresh.add_argument("--limit-per-market", type=int)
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
    else:
        code = command_status(root, settings)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
