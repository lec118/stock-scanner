from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone, time as clock_time

from stock_scanner.data.provider import DataCoverage, DataUnavailable
from stock_scanner.data.validation import validate_bars
from stock_scanner.models import Bar, Symbol

KST = timezone(timedelta(hours=9), name="KST")


class NaverProvider:
    """Undocumented Naver Finance reader.

    The endpoint is intentionally isolated here because it is not an official,
    versioned public API. It has no order/account capability.
    """

    DAILY_URL = "https://fchart.stock.naver.com/sise.nhn"
    MINUTE_URL = "https://api.stock.naver.com/chart/domestic/item/{code}/minute"

    def __init__(self, timeout: float = 15, min_interval: float = 0.2, user_agent: str = "KRXStockScanner/0.1"):
        self.timeout = timeout
        self.min_interval = min_interval
        self.user_agent = user_agent
        self._last_request = 0.0

    def _get(self, base: str, params: dict[str, object]) -> bytes:
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        url = f"{base}?{urllib.parse.urlencode(params)}"
        request = urllib.request.Request(
            url,
            headers={"User-Agent": self.user_agent, "Referer": "https://finance.naver.com/"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
        except Exception as exc:
            raise DataUnavailable(f"Naver request failed: {type(exc).__name__}: {exc}") from exc
        finally:
            self._last_request = time.monotonic()
        return payload

    def _parse_fchart_bars(
        self, payload: bytes, symbol: Symbol, timeframe: str, source: str
    ) -> list[Bar]:
        root = ET.fromstring(payload.decode("euc-kr"))
        rows = []
        for item in root.findall(".//item"):
            stamp, opened, high, low, close, volume = item.attrib["data"].split("|")
            o, h, l, c, v = float(opened), float(high), float(low), float(close), float(volume)
            # When trading is suspended (corporate split, capital reduction, etc.),
            # Naver FChart often returns high=0, low=0, volume=0 with close > 0.
            # Normalize zero/flat values to preserve envelope and continuity.
            if c > 0:
                if o <= 0:
                    o = c
                if h < max(o, c):
                    h = max(o, c)
                if l <= 0 or l > min(o, c):
                    l = min(o, c)
            if min(o, h, l, c) <= 0:
                continue
            rows.append(
                Bar(
                    symbol=symbol.code,
                    timeframe=timeframe,
                    timestamp=datetime.strptime(stamp, "%Y%m%d").replace(tzinfo=KST),
                    open=o, high=h, low=l, close=c,
                    volume=v, source=source, value_quality="missing",
                )
            )
        return validate_bars(rows)

    def daily_bars(self, symbol: Symbol, count: int = 520) -> list[Bar]:
        payload = self._get(
            self.DAILY_URL,
            {"symbol": symbol.code, "timeframe": "day", "count": count, "requestType": 0},
        )
        try:
            return self._parse_fchart_bars(payload, symbol, "1d", "naver:fchart")
        except (ET.ParseError, KeyError, ValueError) as exc:
            raise DataUnavailable(f"Naver daily payload changed: {exc}") from exc

    def hourly_bars(self, symbol: Symbol, as_of: date) -> list[Bar]:
        from stock_scanner.data.closed_hourly import naver_hourly
        return naver_hourly(self, symbol, as_of)

    def weekly_bars(self, symbol: Symbol, count: int = 260) -> list[Bar]:
        payload = self._get(
            self.DAILY_URL,
            {"symbol": symbol.code, "timeframe": "week", "count": count, "requestType": 0},
        )
        try:
            return self._parse_fchart_bars(payload, symbol, "1w", "naver:fchart:week")
        except (ET.ParseError, KeyError, ValueError) as exc:
            raise DataUnavailable(f"Naver weekly payload changed: {exc}") from exc

    def monthly_bars(self, symbol: Symbol, count: int = 120) -> list[Bar]:
        payload = self._get(
            self.DAILY_URL,
            {"symbol": symbol.code, "timeframe": "month", "count": count, "requestType": 0},
        )
        try:
            return self._parse_fchart_bars(payload, symbol, "1m", "naver:fchart:month")
        except (ET.ParseError, KeyError, ValueError) as exc:
            raise DataUnavailable(f"Naver monthly payload changed: {exc}") from exc


    def intraday_minutes(self, symbol: Symbol, session_date: date) -> list[Bar]:
        # The endpoint currently returns only the latest/current session even if
        # another date is supplied. Validation below prevents accidental use as
        # historical data and therefore prevents look-ahead/cross-date corruption.
        payload = self._get(
            self.MINUTE_URL.format(code=symbol.code),
            {"startTime": f"{session_date:%Y%m%d}0900", "endTime": f"{session_date:%Y%m%d}1530"},
        )
        try:
            raw = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise DataUnavailable("Naver minute payload is not JSON") from exc
        rows: list[Bar] = []
        previous_cumulative = 0.0
        previous_date: date | None = None
        for item in raw:
            stamp = datetime.strptime(item["localDateTime"], "%Y%m%d%H%M%S").replace(tzinfo=KST)
            if stamp.date() != previous_date:
                previous_cumulative = 0.0
                previous_date = stamp.date()
            cumulative = float(item["accumulatedTradingVolume"])
            interval_volume = max(0.0, cumulative - previous_cumulative) if cumulative >= previous_cumulative else cumulative
            previous_cumulative = cumulative
            if not (clock_time(9, 0) <= stamp.time() <= clock_time(15, 30)):
                continue
            typical = (float(item["highPrice"]) + float(item["lowPrice"]) + float(item["currentPrice"])) / 3.0
            rows.append(
                Bar(
                    symbol=symbol.code, timeframe="1m", timestamp=stamp,
                    open=float(item["openPrice"]), high=float(item["highPrice"]),
                    low=float(item["lowPrice"]), close=float(item["currentPrice"]),
                    volume=interval_volume,
                    estimated_traded_value=typical * interval_volume,
                    value_quality="estimated_typical_price_x_volume",
                    is_complete=True, source="naver:minute-current-session",
                )
            )
        try:
            return validate_bars(rows, expected_date=session_date)
        except ValueError as exc:
            raise DataUnavailable(
                f"Naver minute history is current-session only; requested {session_date}: {exc}"
            ) from exc

    def probe(self, symbol: Symbol, session_date: date) -> list[DataCoverage]:
        daily = self.daily_bars(symbol, 10)
        reports = [DataCoverage(
            source="naver:fchart", interval="1d", start=daily[0].timestamp.isoformat(),
            end=daily[-1].timestamp.isoformat(), rows=len(daily), historical=True,
            notes=("volume available", "exact traded value unavailable"),
        )]
        try:
            minute = self.intraday_minutes(symbol, session_date)
            reports.append(DataCoverage(
                source="naver:minute-current-session", interval="1m",
                start=minute[0].timestamp.isoformat(), end=minute[-1].timestamp.isoformat(),
                rows=len(minute), historical=False,
                notes=("regular session filtered", "traded value is explicitly estimated"),
            ))
        except DataUnavailable as exc:
            reports.append(DataCoverage(
                source="naver:minute-current-session", interval="1m", start=None, end=None,
                rows=0, historical=False, notes=(str(exc),),
            ))
        return reports
