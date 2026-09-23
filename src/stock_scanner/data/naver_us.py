from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, time as clock_time, timedelta, timezone
from typing import Any

try:
    import zoneinfo
    ET_ZONE = zoneinfo.ZoneInfo("America/New_York")
except Exception:
    ET_ZONE = timezone(timedelta(hours=-4), name="EDT")

from stock_scanner.data.provider import DataCoverage, DataUnavailable
from stock_scanner.data.validation import validate_bars
from stock_scanner.models import Bar, Symbol


def to_reuters_code(symbol: Symbol) -> str:
    return symbol.code.strip()


def is_us_daily_bar_complete(bar_date: date, now: datetime) -> bool:
    """Mark the current ET trading day complete only after a finality buffer."""
    local_now = now.astimezone(ET_ZONE)
    if bar_date < local_now.date():
        return True
    return bar_date == local_now.date() and local_now.time() >= clock_time(16, 15)


class NaverUSProvider:
    """Naver Finance overseas daily chart reader."""

    CHART_URL = "https://api.stock.naver.com/chart/foreign/item/{reuters_code}/day"

    def __init__(
        self,
        timeout: float = 15.0,
        min_interval: float = 0.15,
        user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        now_fn: Callable[[], datetime] | None = None,
    ):
        self.timeout = timeout
        self.min_interval = min_interval
        self.user_agent = user_agent
        self._now_fn = now_fn or (lambda: datetime.now(ET_ZONE))
        self._last_request = 0.0

    def _get_json(self, url: str) -> Any:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": self.user_agent,
                "Referer": "https://m.stock.naver.com/",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
                return json.loads(payload)
        except Exception as exc:
            raise DataUnavailable(f"Naver US request failed for {url}: {type(exc).__name__}: {exc}") from exc
        finally:
            self._last_request = time.monotonic()

    def daily_bars(self, symbol: Symbol, count: int = 250) -> list[Bar]:
        reuters_code = to_reuters_code(symbol)
        today = date.today()
        # Look back approx count trading days (calendar days * 1.6)
        days_back = int(count * 1.6) + 30
        start_date = today - timedelta(days=days_back)
        start_str = start_date.strftime("%Y%m%d")
        end_str = today.strftime("%Y%m%d")

        url = f"{self.CHART_URL.format(reuters_code=reuters_code)}?startDateTime={start_str}&endDateTime={end_str}"
        data = self._get_json(url)

        if not isinstance(data, list):
            raise DataUnavailable(f"Unexpected Naver US chart response for {symbol.code}: {data}")

        rows: list[Bar] = []
        now = self._now_fn()
        for item in data:
            if not isinstance(item, dict):
                continue
            date_str = str(item.get("localDate", "")).strip()
            if len(date_str) != 8 or not date_str.isdigit():
                continue

            o = float(item.get("openPrice", 0))
            h = float(item.get("highPrice", 0))
            l = float(item.get("lowPrice", 0))
            c = float(item.get("closePrice", 0))
            v = float(item.get("accumulatedTradingVolume", 0))

            if min(o, h, l, c) <= 0:
                continue

            dt = datetime.strptime(date_str, "%Y%m%d").replace(tzinfo=ET_ZONE)
            traded_val = c * v
            rows.append(
                Bar(
                    symbol=symbol.code,
                    timeframe="1d",
                    timestamp=dt,
                    open=o,
                    high=h,
                    low=l,
                    close=c,
                    volume=v,
                    traded_value=traded_val,
                    estimated_traded_value=traded_val,
                    value_quality="close_x_volume",
                    is_complete=is_us_daily_bar_complete(dt.date(), now),
                    source="naver:foreign-day",
                )
            )

        if not rows:
            raise DataUnavailable(f"No valid daily bars parsed from Naver US for {symbol.code}")

        valid = validate_bars(rows)
        return valid[-count:] if len(valid) > count else valid

    def intraday_minutes(self, symbol: Symbol, session_date: date) -> list[Bar]:
        raise DataUnavailable("Intraday minute scanning not supported for US stock daily profile")

    def probe(self, symbol: Symbol, session_date: date) -> list[DataCoverage]:
        daily = self.daily_bars(symbol, 10)
        return [
            DataCoverage(
                source="naver:foreign-day",
                interval="1d",
                start=daily[0].timestamp.isoformat() if daily else None,
                end=daily[-1].timestamp.isoformat() if daily else None,
                rows=len(daily),
                historical=True,
                notes=("volume available", "traded_value estimated close_x_volume"),
            )
        ]
