from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta, time as clock_time, timezone

from stock_scanner.data.provider import DataCoverage, DataUnavailable
from stock_scanner.data.naver_us import ET_ZONE, is_us_daily_bar_complete
from stock_scanner.data.validation import validate_bars
from stock_scanner.models import Bar, Symbol


def us_week_start_date(timestamp: int) -> date:
    """Map a UTC-midnight Monday weekly label to its US trading week.

    Yahoo can label a Monday weekly interval at 00:00 UTC, which is still
    Sunday in New York. That Sunday belongs to the *following* US week.
    """
    local_date = datetime.fromtimestamp(timestamp, tz=timezone.utc).astimezone(ET_ZONE).date()
    return local_date + timedelta(days=1) if local_date.weekday() == 6 else local_date


def is_us_weekly_bar_complete(bar_date: date, now: datetime) -> bool:
    local_now = now.astimezone(ET_ZONE)
    now_week = local_now.date().isocalendar()[:2]
    bar_week = bar_date.isocalendar()[:2]
    if bar_week < now_week:
        return True
    if bar_week == now_week:
        return (local_now.weekday() > 4) or (local_now.weekday() == 4 and local_now.time() >= clock_time(16, 15))
    return False


class YahooProvider:
    """Yahoo Finance v8 public chart reader without third-party dependencies."""

    CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"

    def __init__(
        self,
        timeout: float = 12.0,
        min_interval: float = 0.1,
        user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        now_fn: Callable[[], datetime] | None = None,
    ):
        self.timeout = timeout
        self.min_interval = min_interval
        self.user_agent = user_agent
        self._now_fn = now_fn or (lambda: datetime.now(ET_ZONE))
        self._last_request = 0.0

    def _get(self, url: str, params: dict[str, object] | None = None) -> bytes:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
        except Exception as exc:
            raise DataUnavailable(f"Yahoo request failed for {url}: {type(exc).__name__}: {exc}") from exc
        finally:
            self._last_request = time.monotonic()
        return payload

    def daily_bars(self, symbol: Symbol, count: int = 250) -> list[Bar]:
        ticker = symbol.code
        if ticker.endswith((".O", ".N", ".A")):
            ticker = ticker.rsplit(".", 1)[0]
        ticker = ticker.replace(".", "-")
        url = self.CHART_URL.format(ticker=ticker)
        # Determine range parameter based on requested count (approx 250 trading days per year)
        query_range = "2y" if count > 200 else ("1y" if count > 80 else "6mo")
        payload = self._get(url, {"range": query_range, "interval": "1d"})
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise DataUnavailable(f"Yahoo response not valid JSON for {symbol.code}: {exc}") from exc

        chart_result = data.get("chart", {}).get("result")
        if not chart_result:
            error = data.get("chart", {}).get("error")
            raise DataUnavailable(f"Yahoo chart error for {symbol.code}: {error}")

        result_item = chart_result[0]
        timestamps = result_item.get("timestamp", [])
        quote = result_item.get("indicators", {}).get("quote", [{}])[0]
        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        closes = quote.get("close", [])
        volumes = quote.get("volume", [])

        rows: list[Bar] = []
        now = self._now_fn()
        for i, ts in enumerate(timestamps):
            o = opens[i] if i < len(opens) else None
            h = highs[i] if i < len(highs) else None
            l = lows[i] if i < len(lows) else None
            c = closes[i] if i < len(closes) else None
            v = volumes[i] if i < len(volumes) else None

            # Skip rows with missing or zero OHLC
            if None in (o, h, l, c, v) or min(o, h, l, c) <= 0:
                continue

            dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(ET_ZONE)
            # Normalize to midnight ET for daily bars
            bar_date = dt.date()
            bar_timestamp = datetime(bar_date.year, bar_date.month, bar_date.day, tzinfo=ET_ZONE)

            traded_val = float(c) * float(v)
            rows.append(
                Bar(
                    symbol=symbol.code,
                    timeframe="1d",
                    timestamp=bar_timestamp,
                    open=float(o),
                    high=float(h),
                    low=float(l),
                    close=float(c),
                    volume=float(v),
                    traded_value=traded_val,
                    estimated_traded_value=traded_val,
                    value_quality="close_x_volume",
                    is_complete=is_us_daily_bar_complete(bar_date, now),
                    source="yahoo:v8-chart",
                )
            )

        if not rows:
            raise DataUnavailable(f"No valid daily bars parsed from Yahoo for {symbol.code}")

        valid = validate_bars(rows)
        return valid[-count:] if len(valid) > count else valid

    def weekly_bars(self, symbol: Symbol, count: int = 260) -> list[Bar]:
        ticker = symbol.code
        if ticker.endswith((".O", ".N", ".A")):
            ticker = ticker.rsplit(".", 1)[0]
        ticker = ticker.replace(".", "-")
        url = self.CHART_URL.format(ticker=ticker)
        query_range = "5y" if count > 150 else ("2y" if count > 80 else "1y")
        payload = self._get(url, {"range": query_range, "interval": "1wk"})
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise DataUnavailable(f"Yahoo response not valid JSON for {symbol.code}: {exc}") from exc

        chart_result = data.get("chart", {}).get("result")
        if not chart_result:
            error = data.get("chart", {}).get("error")
            raise DataUnavailable(f"Yahoo chart error for {symbol.code}: {error}")

        result_item = chart_result[0]
        timestamps = result_item.get("timestamp", [])
        quote = result_item.get("indicators", {}).get("quote", [{}])[0]
        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        closes = quote.get("close", [])
        volumes = quote.get("volume", [])

        rows: list[Bar] = []
        now = self._now_fn()
        for i, ts in enumerate(timestamps):
            o = opens[i] if i < len(opens) else None
            h = highs[i] if i < len(highs) else None
            l = lows[i] if i < len(lows) else None
            c = closes[i] if i < len(closes) else None
            v = volumes[i] if i < len(volumes) else None

            if None in (o, h, l, c, v) or min(o, h, l, c) <= 0:
                continue

            bar_date = us_week_start_date(ts)
            bar_timestamp = datetime(bar_date.year, bar_date.month, bar_date.day, tzinfo=ET_ZONE)
            traded_val = float(c) * float(v)

            rows.append(
                Bar(
                    symbol=symbol.code,
                    timeframe="1w",
                    timestamp=bar_timestamp,
                    open=float(o),
                    high=float(h),
                    low=float(l),
                    close=float(c),
                    volume=float(v),
                    traded_value=traded_val,
                    estimated_traded_value=traded_val,
                    value_quality="close_x_volume",
                    is_complete=is_us_weekly_bar_complete(bar_date, now),
                    source="yahoo:v8-chart:week",
                )
            )

        if not rows:
            raise DataUnavailable(f"No valid weekly bars parsed from Yahoo for {symbol.code}")

        valid = validate_bars(rows)
        return valid[-count:] if len(valid) > count else valid

    def monthly_bars(self, symbol: Symbol, count: int = 150) -> list[Bar]:
        ticker = symbol.code
        if ticker.endswith((".O", ".N", ".A")):
            ticker = ticker.rsplit(".", 1)[0]
        ticker = ticker.replace(".", "-")
        url = self.CHART_URL.format(ticker=ticker)
        query_range = "15y" if count > 120 else ("10y" if count > 60 else "5y")
        payload = self._get(url, {"range": query_range, "interval": "1mo"})
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise DataUnavailable(f"Yahoo response not valid JSON for {symbol.code}: {exc}") from exc

        chart_result = data.get("chart", {}).get("result")
        if not chart_result:
            error = data.get("chart", {}).get("error")
            raise DataUnavailable(f"Yahoo chart error for {symbol.code}: {error}")

        result_item = chart_result[0]
        timestamps = result_item.get("timestamp", [])
        quote = result_item.get("indicators", {}).get("quote", [{}])[0]
        opens = quote.get("open", [])
        highs = quote.get("high", [])
        lows = quote.get("low", [])
        closes = quote.get("close", [])
        volumes = quote.get("volume", [])

        rows: list[Bar] = []
        now_et = self._now_fn().astimezone(ET_ZONE)
        now_ym = (now_et.year, now_et.month)
        seen_ym: set[tuple[int, int]] = set()
        for i, ts in enumerate(timestamps):
            o = opens[i] if i < len(opens) else None
            h = highs[i] if i < len(highs) else None
            l = lows[i] if i < len(lows) else None
            c = closes[i] if i < len(closes) else None
            v = volumes[i] if i < len(volumes) else None
            if None in (o, h, l, c, v) or min(o, h, l, c) <= 0:
                continue
            dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(ET_ZONE)
            ym = (dt.year, dt.month)
            if ym in seen_ym:
                continue
            seen_ym.add(ym)
            bar_timestamp = datetime(dt.year, dt.month, 1, tzinfo=ET_ZONE)
            traded_val = float(c) * float(v)
            rows.append(
                Bar(
                    symbol=symbol.code,
                    timeframe="1M",
                    timestamp=bar_timestamp,
                    open=float(o),
                    high=float(h),
                    low=float(l),
                    close=float(c),
                    volume=float(v),
                    traded_value=traded_val,
                    estimated_traded_value=traded_val,
                    value_quality="close_x_volume",
                    is_complete=ym < now_ym,
                    source="yahoo:v8-chart:month",
                )
            )

        if not rows:
            raise DataUnavailable(f"No valid monthly bars parsed from Yahoo for {symbol.code}")

        valid = validate_bars(rows)
        return valid[-count:] if len(valid) > count else valid

    def intraday_minutes(self, symbol: Symbol, session_date: date) -> list[Bar]:
        # Not needed for daily-only US scanner profile
        raise DataUnavailable("Intraday minutes not implemented for YahooProvider (daily-only profile)")

    def hourly_bars(self, symbol: Symbol, as_of: date) -> list[Bar]:
        from stock_scanner.data.closed_hourly import yahoo_hourly
        return yahoo_hourly(self, symbol, as_of)

    def probe(self, symbol: Symbol, session_date: date) -> list[DataCoverage]:
        daily = self.daily_bars(symbol, 10)
        return [
            DataCoverage(
                source="yahoo:v8-chart",
                interval="1d",
                start=daily[0].timestamp.isoformat() if daily else None,
                end=daily[-1].timestamp.isoformat() if daily else None,
                rows=len(daily),
                historical=True,
                notes=("volume available", "traded_value estimated close_x_volume"),
            )
        ]
