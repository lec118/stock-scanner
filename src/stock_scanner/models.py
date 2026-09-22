from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class Symbol:
    code: str
    name: str
    market: str
    security_type: str = "COMMON"


@dataclass(frozen=True, slots=True)
class Bar:
    symbol: str
    timeframe: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    traded_value: float | None = None
    estimated_traded_value: float | None = None
    value_quality: str = "missing"
    is_complete: bool = True
    is_short_session_bar: bool = False
    contains_closing_auction: bool = False
    source: str = ""

    @property
    def activity_value(self) -> float | None:
        return self.traded_value if self.traded_value is not None else self.estimated_traded_value


@dataclass(slots=True)
class Evaluation:
    symbol: Symbol
    strategy: str
    stage: str
    grade: str | None
    signal_time: datetime
    trigger: float | None
    chase_limit: float | None
    invalidation: float | None
    nearest_resistance: float | None
    rr: float | None
    reasons: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)

    def identity(self) -> str:
        return f"{self.symbol.code}:{self.strategy}:{self.stage}:{self.signal_time.isoformat()}"

    def as_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["signal_time"] = self.signal_time.isoformat()
        return result

