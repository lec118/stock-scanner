from __future__ import annotations

import csv
import json
import math
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Protocol

from stock_scanner.models import Symbol


NAVER_MARKET_VALUE_URL = "https://m.stock.naver.com/api/stocks/marketValue/{market}"
EXCLUDED_NAME_PARTS = ("스팩", "리츠")
EXCLUDED_NAME_ENDINGS = ("우", "우B", "우C", "1우", "2우B", "3우B")


def load_symbols(path: str | Path) -> list[Symbol]:
    rows: list[Symbol] = []
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        for item in csv.DictReader(handle):
            if item.get("enabled", "1").strip() not in {"1", "true", "TRUE", "yes"}:
                continue
            market = item.get("market", "").strip().upper()
            if market not in {"KOSPI", "KOSDAQ", "NASDAQ", "NYSE", "AMEX"}:
                continue
            if item.get("security_type", "COMMON") != "COMMON":
                continue
            raw_code = item["code"].strip()
            code = raw_code.zfill(6) if raw_code.isdigit() else raw_code.upper()
            rows.append(Symbol(code, item["name"].strip(), market, "COMMON"))
    return rows


def _number(item: dict[str, Any], key: str) -> int:
    try:
        return int(str(item.get(key, 0)).replace(",", ""))
    except (TypeError, ValueError):
        return 0


def is_common_tradable(item: dict[str, Any]) -> bool:
    code = str(item.get("itemCode", "")).strip()
    name = str(item.get("stockName", "")).strip()
    if len(code) != 6 or not code.isdigit() or not name:
        return False
    if item.get("stockEndType") != "stock":
        return False
    if item.get("tradableStatusCode", "ok") != "ok":
        return False
    if any(part in name for part in EXCLUDED_NAME_PARTS):
        return False
    return not name.endswith(EXCLUDED_NAME_ENDINGS)


def eligible_market_records(
    records: Iterable[dict[str, Any]], *, minimum_market_cap_krw: int,
    minimum_trading_value_krw: int, excluded_codes: set[str] | None = None,
) -> list[dict[str, Any]]:
    excluded_codes = excluded_codes or set()
    eligible = [
        item for item in records
        if is_common_tradable(item)
        and str(item.get("itemCode")) not in excluded_codes
        and _number(item, "marketValueRaw") >= minimum_market_cap_krw
        and _number(item, "accumulatedTradingValueRaw") >= minimum_trading_value_krw
    ]
    eligible.sort(
        key=lambda item: (
            _number(item, "accumulatedTradingValueRaw"),
            _number(item, "marketValueRaw"),
        ),
        reverse=True,
    )
    return eligible


def select_market_symbols(
    records: Iterable[dict[str, Any]], market: str, *,
    minimum_market_cap_krw: int, minimum_trading_value_krw: int,
    limit: int, excluded_codes: set[str] | None = None,
) -> list[Symbol]:
    eligible = eligible_market_records(
        records, minimum_market_cap_krw=minimum_market_cap_krw,
        minimum_trading_value_krw=minimum_trading_value_krw,
        excluded_codes=excluded_codes,
    )
    return [
        Symbol(str(item["itemCode"]), str(item["stockName"]), market, "COMMON")
        for item in eligible[:limit]
    ]


class NaverUniverseProvider:
    """Undocumented Naver stock list reader with fail-closed validation."""

    def __init__(
        self, timeout: float = 15, min_interval: float = 0.20,
        maximum_debt_ratio: float = 300.0,
    ):
        self.timeout = timeout
        self.min_interval = min_interval
        self.maximum_debt_ratio = maximum_debt_ratio
        self._last_request = 0.0

    def _get_json(self, url: str) -> Any:
        for attempt in range(3):
            wait = self.min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 KRXStockScanner/0.1",
                    "Referer": "https://stock.naver.com/",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except (OSError, ValueError) as exc:
                if attempt == 2:
                    raise RuntimeError(f"Naver request failed after retries: {type(exc).__name__}") from exc
                time.sleep(0.5 * (2 ** attempt))
            finally:
                self._last_request = time.monotonic()
        raise AssertionError("unreachable")

    def _get_page(self, market: str, page: int, page_size: int = 100) -> dict[str, Any]:
        query = urllib.parse.urlencode({"page": page, "pageSize": page_size})
        payload = self._get_json(f"{NAVER_MARKET_VALUE_URL.format(market=market)}?{query}")
        if payload.get("stockListCategoryType") != market or not isinstance(payload.get("stocks"), list):
            raise RuntimeError(f"unexpected Naver universe payload for {market}")
        return payload

    def market_records(self, market: str) -> list[dict[str, Any]]:
        first = self._get_page(market, 1)
        page_size = int(first.get("pageSize") or 100)
        total = int(first.get("totalCount") or len(first["stocks"]))
        records = list(first["stocks"])
        for page in range(2, math.ceil(total / page_size) + 1):
            records.extend(self._get_page(market, page, page_size)["stocks"])
        unique = {str(row.get("itemCode")): row for row in records if row.get("itemCode")}
        if not unique:
            raise RuntimeError(f"Naver returned an empty universe for {market}")
        return list(unique.values())

    def risk_codes(self) -> set[str]:
        base = "https://stock.naver.com/api/domestic/market/stock/default"
        specs = [
            ("statusTag", None), ("tradeStopYn", None),
            ("marketAlertType", "01"), ("marketAlertType", "02"),
            ("marketAlertType", "03"),
        ]
        codes: set[str] = set()
        for order_type, alert_type in specs:
            start = 0
            seen_pages: set[tuple[str, ...]] = set()
            for _ in range(50):
                params = {
                    "tradeType": "KRX", "marketType": "ALL", "orderType": order_type,
                    "startIdx": start, "pageSize": 100,
                }
                if alert_type:
                    params["alertType"] = alert_type
                payload = self._get_json(f"{base}?{urllib.parse.urlencode(params)}")
                if not isinstance(payload, list):
                    raise RuntimeError(f"unexpected Naver risk-list payload: {order_type}")
                page_codes = tuple(str(row.get("itemcode")) for row in payload if row.get("itemcode"))
                if page_codes in seen_pages:
                    raise RuntimeError(f"Naver risk-list pagination repeated: {order_type}")
                seen_pages.add(page_codes)
                codes.update(page_codes)
                if len(payload) < 100:
                    break
                start += len(payload)
            else:
                raise RuntimeError(f"Naver risk-list pagination exceeded safety limit: {order_type}")
        return codes

    def financially_healthy(self, code: str) -> bool:
        payload = self._get_json(f"https://m.stock.naver.com/api/stock/{code}/finance/annual")
        return financial_health_ok(payload, self.maximum_debt_ratio)


class UniverseProvider(Protocol):
    def market_records(self, market: str) -> list[dict[str, Any]]: ...
    def risk_codes(self) -> set[str]: ...
    def financially_healthy(self, code: str) -> bool: ...


def _financial_values(rows: dict[str, Any], title: str, keys: list[str]) -> list[float]:
    row = rows.get(title, {})
    columns = row.get("columns", {}) if isinstance(row, dict) else {}
    values: list[float] = []
    for key in keys:
        cell = columns.get(key, {})
        raw = cell.get("value") if isinstance(cell, dict) else cell
        if raw in {None, "", "-"}:
            continue
        try:
            values.append(float(str(raw).replace(",", "")))
        except ValueError:
            continue
    return values


def financial_health_ok(payload: dict[str, Any], maximum_debt_ratio: float = 300.0) -> bool:
    info = (payload.get("financeInfo") or {}) if isinstance(payload, dict) else {}
    periods = info.get("trTitleList", [])
    actual_keys = sorted(str(row.get("key")) for row in periods if row.get("isConsensus") == "N")
    if len(actual_keys) < 2:
        return False
    rows = {str(row.get("title")): row for row in info.get("rowList", [])}
    debt = _financial_values(rows, "부채비율", actual_keys[-1:])
    bps = _financial_values(rows, "BPS", actual_keys[-1:])
    operating = _financial_values(rows, "영업이익", actual_keys[-3:])
    net_income = _financial_values(rows, "당기순이익", actual_keys[-3:])
    if debt and debt[-1] > maximum_debt_ratio:
        return False
    if bps and bps[-1] <= 0:
        return False
    if len(operating) >= 2 and len(net_income) >= 2:
        if all(value <= 0 for value in operating) and all(value <= 0 for value in net_income):
            return False
    return bool(debt or bps or operating or net_income)


def refresh_symbols_file(
    path: str | Path, provider: UniverseProvider, *,
    minimum_market_cap_krw: int = 30_000_000_000,
    minimum_trading_value_krw: int = 5_000_000_000,
    limit_per_market: int = 120,
) -> dict[str, int]:
    target = Path(path)
    existing = load_symbols(target) if target.exists() else []
    selected: list[Symbol] = []
    risk_codes = provider.risk_codes()
    health_cache: dict[str, bool] = {}
    base_eligible_codes: set[str] = set()

    def healthy(code: str) -> bool:
        if code not in health_cache:
            health_cache[code] = provider.financially_healthy(code)
        return health_cache[code]

    for market in ("KOSPI", "KOSDAQ"):
        market_records = provider.market_records(market)
        eligible_records = eligible_market_records(
            market_records, minimum_market_cap_krw=minimum_market_cap_krw,
            minimum_trading_value_krw=minimum_trading_value_krw,
            excluded_codes=risk_codes,
        )
        base_eligible_codes.update(str(item["itemCode"]) for item in eligible_records)
        pool_size = limit_per_market + max(40, limit_per_market // 3)
        candidates = [
            Symbol(str(item["itemCode"]), str(item["stockName"]), market, "COMMON")
            for item in eligible_records[:pool_size]
        ]
        symbols = [symbol for symbol in candidates if healthy(symbol.code)][:limit_per_market]
        if not symbols:
            raise RuntimeError(
                f"Naver returned no eligible {market} symbols; run refresh after trading data is available"
            )
        selected.extend(symbols)
    selected_codes = {symbol.code for symbol in selected}
    selected.extend(
        symbol for symbol in existing
        if symbol.code not in selected_codes and symbol.code in base_eligible_codes and healthy(symbol.code)
    )
    counts = {
        "KOSPI": sum(symbol.market == "KOSPI" for symbol in selected),
        "KOSDAQ": sum(symbol.market == "KOSDAQ" for symbol in selected),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("code", "name", "market", "security_type", "enabled"))
        for symbol in selected:
            writer.writerow((symbol.code, symbol.name, symbol.market, symbol.security_type, 1))
    os.replace(temporary, target)
    counts["total"] = len(selected)
    counts["risk_codes_excluded"] = len(risk_codes)
    counts["financial_checks"] = len(health_cache)
    return counts


_SECTOR_MAP_CACHE: dict[str, str] | None = None


def load_stock_sectors(path: str | Path | None = None) -> dict[str, str]:
    """Load stock code to sector name mapping from reference json file."""
    global _SECTOR_MAP_CACHE
    if path is None and _SECTOR_MAP_CACHE is not None:
        return _SECTOR_MAP_CACHE
    if path is None:
        path = Path(__file__).resolve().parents[2] / "data" / "reference" / "stock_sectors.json"
    p = Path(path)
    if not p.exists():
        return {}
    try:
        with p.open("r", encoding="utf-8") as f:
            data = json.load(f)
            if path is None:
                _SECTOR_MAP_CACHE = data
            return data
    except Exception:
        return {}


def get_stock_sector(code: str, path: str | Path | None = None) -> str | None:
    """Retrieve sector name for a given stock code (6-digit format)."""
    mapping = load_stock_sectors(path)
    clean_code = code.strip().zfill(6) if code.strip().isdigit() else code.strip()
    return mapping.get(clean_code)

