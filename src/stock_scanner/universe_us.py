from __future__ import annotations

import csv
import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

from stock_scanner.models import Symbol
from stock_scanner.universe import load_symbols

EXCLUDED_US_NAME_PARTS = (
    "SPAC", "ACQUISITION", "WARRANT", "RIGHTS", "WT", "UNIT", "PFD", "PREFERRED",
    "DEBENTURE", "DEPOSITARY", "INDEX", "ETF", "TRUST"
)


def is_us_common_tradable(item: dict[str, Any]) -> bool:
    code = str(item.get("symbolCode", "")).strip()
    name = str(item.get("stockNameEng", "") or item.get("stockName", "")).strip()
    if not code or not name:
        return False
    if item.get("isEtf") is True:
        return False
    if item.get("stockEndType") != "stock":
        return False
    # Check trade stop status
    t_stop = item.get("tradeStopType")
    if isinstance(t_stop, dict):
        if str(t_stop.get("name", "")).upper() not in {"TRADING", "NORMAL", ""}:
            return False
    elif t_stop not in {None, "", "NORMAL", "TRADING"}:
        return False
    # Exclude warrants, units, preferreds by symbol pattern (e.g. AAPL.WS, BRK/A, BRK B, etc.)
    if any(char in code for char in ("+", "=", "^", " ", "/")):
        return False
    name_upper = name.upper()
    if any(part in name_upper for part in EXCLUDED_US_NAME_PARTS):
        return False
    return True


def _number(item: dict[str, Any], key: str) -> float:
    try:
        return float(str(item.get(key, 0)).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def us_financial_health_ok(payload: dict[str, Any]) -> bool:
    """Validate US company annual financial statements."""
    if not isinstance(payload, dict):
        return False
    periods = payload.get("trTitleList", [])
    actual_keys = sorted(str(row.get("key")) for row in periods if row.get("isConsensus") == "N")
    # Need at least 1-2 confirmed annual reports
    if not actual_keys:
        return False

    rows = {str(row.get("title")): row for row in payload.get("rowList", [])}

    def _extract_values(title: str) -> list[float]:
        row = rows.get(title, {})
        columns = row.get("columns", {}) if isinstance(row, dict) else {}
        vals: list[float] = []
        for key in actual_keys:
            cell = columns.get(key, {})
            val = cell.get("value") if isinstance(cell, dict) else cell
            if val in {None, "", "-"}:
                continue
            try:
                vals.append(float(str(val).replace(",", "")))
            except ValueError:
                continue
        return vals

    net_income = _extract_values("당기순이익")
    pretax_income = _extract_values("세전손익")
    pbr_values = _extract_values("PBR")

    # Capital impairment check (negative PBR usually indicates negative book value)
    if pbr_values and pbr_values[-1] < 0:
        return False

    # Check for chronic multi-year losses
    if len(net_income) >= 2:
        if all(val <= 0 for val in net_income[-2:]):
            return False
    elif len(pretax_income) >= 2:
        if all(val <= 0 for val in pretax_income[-2:]):
            return False

    return bool(net_income or pretax_income or pbr_values)


class NaverUSUniverseProvider:
    """Fetches and filters US stocks from Naver's overseas market ranking and financial APIs."""

    MARKET_VALUE_URL = "https://api.stock.naver.com/stock/exchange/{exchange}/marketValue"
    FINANCE_ANNUAL_URL = "https://api.stock.naver.com/stock/{reuters_code}/finance/annual"

    def __init__(self, timeout: float = 12.0, min_interval: float = 0.15):
        self.timeout = timeout
        self.min_interval = min_interval
        self._last_request = 0.0

    def _get_json(self, url: str) -> Any:
        for attempt in range(3):
            wait = self.min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                    "Referer": "https://m.stock.naver.com/",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return json.load(response)
            except (OSError, ValueError) as exc:
                if attempt == 2:
                    raise RuntimeError(
                        f"Naver US request failed after retries: {type(exc).__name__}"
                    ) from exc
                time.sleep(0.5 * (2 ** attempt))
            finally:
                self._last_request = time.monotonic()
        raise AssertionError("unreachable")

    def market_records(self, exchange: str, minimum_market_cap: float = 1_000_000_000.0, max_pages: int = 25) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        seen_pages: set[tuple[str, ...]] = set()
        page = 1
        while page <= max_pages:
            url = f"{self.MARKET_VALUE_URL.format(exchange=exchange)}?page={page}&pageSize=100"
            payload = self._get_json(url)
            stocks = payload.get("stocks", [])
            if not isinstance(stocks, list) or not stocks:
                break
            page_codes = tuple(str(item.get("symbolCode", "")) for item in stocks)
            if page_codes in seen_pages:
                raise RuntimeError(f"Naver US pagination repeated for {exchange}")
            seen_pages.add(page_codes)
            records.extend(stocks)
            total = int(payload.get("totalCount") or 0)
            last_cap = _number(stocks[-1], "marketValueRaw")
            if (last_cap > 0 and last_cap < minimum_market_cap) or (page * 100 >= total):
                break
            page += 1
        unique = {str(item.get("symbolCode")): item for item in records if item.get("symbolCode")}
        if not unique:
            raise RuntimeError(f"Naver US returned an empty universe for {exchange}")
        return list(unique.values())

    def financially_healthy(self, reuters_code: str) -> bool:
        url = self.FINANCE_ANNUAL_URL.format(reuters_code=reuters_code)
        return us_financial_health_ok(self._get_json(url))


def refresh_us_symbols_file(
    path: str | Path,
    provider: NaverUSUniverseProvider | None = None,
    *,
    minimum_market_cap_usd: float = 1_000_000_000.0,
    minimum_trading_value_usd: float = 10_000_000.0,
    limit_per_exchange: int = 100,
) -> dict[str, int]:
    provider = provider or NaverUSUniverseProvider()
    target = Path(path)
    existing = load_symbols(target) if target.exists() else []
    existing_by_code = {symbol.code: symbol for symbol in existing}
    selected: list[Symbol] = []
    selected_codes: set[str] = set()
    health_cache: dict[str, bool | None] = {}
    financial_errors = 0

    for exchange in ("NASDAQ", "NYSE"):
        raw_records = provider.market_records(exchange, minimum_market_cap=minimum_market_cap_usd)
        eligible = [
            item for item in raw_records
            if is_us_common_tradable(item)
            and _number(item, "marketValueRaw") >= minimum_market_cap_usd
            and _number(item, "accumulatedTradingValueRaw") >= minimum_trading_value_usd
        ]

        # Prioritize by trading value then market cap
        eligible.sort(
            key=lambda item: (_number(item, "accumulatedTradingValueRaw"), _number(item, "marketValueRaw")),
            reverse=True,
        )

        added = 0
        for item in eligible:
            code = str(item.get("symbolCode", "")).strip().upper()
            reuters_code = str(item.get("reutersCode", "")).strip() or f"{code}.{'O' if exchange == 'NASDAQ' else 'N'}"
            name = str(item.get("stockNameEng", "") or item.get("stockName", "")).strip()

            if reuters_code not in health_cache:
                try:
                    health_cache[reuters_code] = provider.financially_healthy(reuters_code)
                except RuntimeError:
                    health_cache[reuters_code] = None
                    financial_errors += 1

            health = health_cache[reuters_code]
            preserved = existing_by_code.get(reuters_code) if health is None else None
            if health is True or (preserved is not None and preserved.market == exchange):
                symbol = preserved or Symbol(reuters_code, name, exchange, "COMMON")
                if symbol.code in selected_codes:
                    continue
                selected.append(symbol)
                selected_codes.add(symbol.code)
                added += 1
                if added >= limit_per_exchange:
                    break
        if added == 0:
            raise RuntimeError(
                f"Naver US returned no eligible {exchange} symbols; existing universe preserved"
            )

    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(target.suffix + ".tmp")
    with temp.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("code", "name", "market", "security_type", "enabled"))
        for sym in selected:
            writer.writerow((sym.code, sym.name, sym.market, sym.security_type, 1))
    os.replace(temp, target)

    counts = {
        "NASDAQ": sum(s.market == "NASDAQ" for s in selected),
        "NYSE": sum(s.market == "NYSE" for s in selected),
        "total": len(selected),
        "financial_checks": len(health_cache),
        "financial_errors": financial_errors,
    }
    return counts
