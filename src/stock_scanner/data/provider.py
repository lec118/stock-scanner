from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol, Sequence

from stock_scanner.models import Bar, Symbol


class DataUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class DataCoverage:
    source: str
    interval: str
    start: str | None
    end: str | None
    rows: int
    historical: bool
    notes: tuple[str, ...] = ()


class MarketDataProvider(Protocol):
    def daily_bars(self, symbol: Symbol, count: int = 520) -> Sequence[Bar]: ...

    def intraday_minutes(self, symbol: Symbol, session_date: date) -> Sequence[Bar]: ...

