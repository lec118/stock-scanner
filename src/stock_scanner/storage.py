from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Iterable

from stock_scanner.models import Bar, Evaluation


SCHEMA = """
CREATE TABLE IF NOT EXISTS bars (
 symbol TEXT NOT NULL, timeframe TEXT NOT NULL, timestamp TEXT NOT NULL,
 open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
 volume REAL NOT NULL, traded_value REAL, estimated_traded_value REAL,
 value_quality TEXT NOT NULL, is_complete INTEGER NOT NULL,
 is_short_session_bar INTEGER NOT NULL, contains_closing_auction INTEGER NOT NULL,
 source TEXT NOT NULL, PRIMARY KEY(symbol, timeframe, timestamp)
);
CREATE TABLE IF NOT EXISTS evaluations (
 identity TEXT PRIMARY KEY, symbol TEXT NOT NULL, strategy TEXT NOT NULL,
 stage TEXT NOT NULL, signal_time TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
 identity TEXT PRIMARY KEY, sent_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 delivery_status TEXT NOT NULL, detail TEXT
);
CREATE TABLE IF NOT EXISTS forward_results (
 identity TEXT PRIMARY KEY, return_1d REAL, return_3d REAL, return_5d REAL,
 mfe REAL, mae REAL, invalidation_hit INTEGER
);
CREATE TABLE IF NOT EXISTS alert_leases (
 identity TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS alert_batches (
 identity TEXT PRIMARY KEY, pages TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str | Path):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(target)
        self.connection.executescript(SCHEMA)

    def close(self) -> None:
        self.connection.close()

    @staticmethod
    def _validate_report_pages(pages) -> list[str]:
        if (not isinstance(pages, list) or not pages
                or any(not isinstance(page, str) or not page.strip() for page in pages)):
            raise ValueError('Nonempty report page list required')
        return pages

    def get_alert_batch(self, identity: str) -> list[str] | None:
        row = self.connection.execute('SELECT pages FROM alert_batches WHERE identity=?', (identity,)).fetchone()
        return self._validate_report_pages(json.loads(row[0])) if row else None

    def prepare_alert_batch(self, identity: str, pages: list[str]) -> list[str]:
        """Freeze the first complete report so page retries survive process restarts."""
        self._validate_report_pages(pages)
        with self.connection:
            self.connection.execute('INSERT OR IGNORE INTO alert_batches(identity,pages) VALUES(?,?)',
                                    (identity, json.dumps(pages, ensure_ascii=False)))
        return self.get_alert_batch(identity)

    def upsert_bars(self, bars: Iterable[Bar]) -> None:
        self.connection.executemany(
            """INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [(
                row.symbol, row.timeframe, row.timestamp.isoformat(), row.open, row.high,
                row.low, row.close, row.volume, row.traded_value, row.estimated_traded_value,
                row.value_quality, int(row.is_complete), int(row.is_short_session_bar),
                int(row.contains_closing_auction), row.source,
            ) for row in bars],
        )
        self.connection.commit()

    def record_evaluation(self, result: Evaluation) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO evaluations VALUES (?,?,?,?,?,?)",
            (result.identity(), result.symbol.code, result.strategy, result.stage,
             result.signal_time.isoformat(), json.dumps(result.as_dict(), ensure_ascii=False, default=str)),
        )
        self.connection.commit()

    def alert_exists(self, identity: str) -> bool:
        return self.connection.execute(
            "SELECT 1 FROM alerts WHERE identity=? AND delivery_status IN ('sent','stdout')",
            (identity,),
        ).fetchone() is not None

    def claim_alert(self, identity: str, *, now: float | None = None) -> str | None:
        """Atomic cross-process claim; crash leases expire after five minutes."""
        stamp = time.time() if now is None else now
        owner = uuid.uuid4().hex
        with self.connection:
            changed = self.connection.execute(
                """INSERT INTO alert_leases(identity,owner,expires_at)
                   SELECT ?,?,? WHERE NOT EXISTS (
                       SELECT 1 FROM alerts WHERE identity=? AND delivery_status IN ('sent','stdout'))
                   ON CONFLICT(identity) DO UPDATE SET owner=excluded.owner,expires_at=excluded.expires_at
                   WHERE alert_leases.expires_at<=?""",
                (identity, owner, stamp+300, identity, stamp),
            ).rowcount
        return owner if changed else None

    def finish_alert(self, identity: str, owner: str, status: str, detail: str = '') -> bool:
        """Only the current lease owner can finalize; a late worker cannot overwrite."""
        with self.connection:
            changed = self.connection.execute(
                'DELETE FROM alert_leases WHERE identity=? AND owner=?', (identity, owner),
            ).rowcount
            if not changed:
                return False
            self.connection.execute(
                "INSERT OR REPLACE INTO alerts(identity,delivery_status,detail) VALUES(?,?,?)",
                (identity, status, detail),
            )
        return True

    def record_alert(self, identity: str, status: str, detail: str = "") -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO alerts(identity,delivery_status,detail) VALUES(?,?,?)",
            (identity, status, detail),
        )
        self.connection.commit()
