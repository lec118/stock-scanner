from __future__ import annotations

from datetime import date

from stock_scanner.data.naver_us import NaverUSProvider
from stock_scanner.data.provider import DataCoverage, DataUnavailable
from stock_scanner.data.validation import DataValidationError
from stock_scanner.data.yahoo import YahooProvider
from stock_scanner.models import Bar, Symbol


class USDailyProvider:
    """Naver-first US daily data with an explicit Yahoo read-only fallback."""

    def __init__(self, primary: NaverUSProvider, fallback: YahooProvider):
        self.primary = primary
        self.fallback = fallback

    def daily_bars(self, symbol: Symbol, count: int = 250) -> list[Bar]:
        try:
            return self.primary.daily_bars(symbol, count)
        except (DataUnavailable, DataValidationError):
            return self.fallback.daily_bars(symbol, count)

    def weekly_bars(self, symbol: Symbol, count: int = 260) -> list[Bar]:
        return self.fallback.weekly_bars(symbol, count)

    def monthly_bars(self, symbol: Symbol, count: int = 150) -> list[Bar]:
        return self.fallback.monthly_bars(symbol, count)

    def intraday_minutes(self, symbol: Symbol, session_date: date) -> list[Bar]:
        raise DataUnavailable("US scanner is daily-only")

    def hourly_bars(self, symbol: Symbol, as_of: date) -> list[Bar]:
        return self.fallback.hourly_bars(symbol, as_of)

    def probe(self, symbol: Symbol, session_date: date) -> list[DataCoverage]:
        try:
            return self.primary.probe(symbol, session_date)
        except (DataUnavailable, DataValidationError):
            return self.fallback.probe(symbol, session_date)
