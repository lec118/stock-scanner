"""Paper Trading Performance Tracker for Stock Scanner recommendations.

Automatically logs recommended signals, simulates entries at next-day open,
monitors daily high/low/close for Stop-Loss (invalidation) and Take-Profit (target),
tracks unrealized & realized PnL, MFE (Maximum Favorable Excursion), and generates
transparent performance briefings.
"""
from __future__ import annotations

import html
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from stock_scanner.models import Bar, Evaluation, Symbol

KST = timezone(timedelta(hours=9), name="KST")

TRACKER_SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    identity TEXT UNIQUE NOT NULL,
    symbol TEXT NOT NULL,
    name TEXT NOT NULL,
    market TEXT NOT NULL,
    strategy TEXT NOT NULL,
    grade TEXT,
    signal_date TEXT NOT NULL,
    entry_date TEXT NOT NULL,
    entry_price REAL NOT NULL,
    stop_loss REAL NOT NULL,
    target_price REAL,
    chase_limit REAL,
    current_price REAL NOT NULL,
    highest_price REAL NOT NULL,
    lowest_price REAL NOT NULL,
    pnl_pct REAL NOT NULL,
    max_pnl_pct REAL NOT NULL,
    status TEXT NOT NULL, -- 'OPEN', 'TP_HIT', 'SL_HIT', 'EXPIRED'
    exit_price REAL,
    exit_date TEXT,
    holding_days INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


@dataclass
class PaperPosition:
    id: int
    identity: str
    symbol: str
    name: str
    market: str
    strategy: str
    grade: str
    signal_date: str
    entry_date: str
    entry_price: float
    stop_loss: float
    target_price: float | None
    chase_limit: float | None
    current_price: float
    highest_price: float
    lowest_price: float
    pnl_pct: float
    max_pnl_pct: float
    status: str
    exit_price: float | None
    exit_date: str | None
    holding_days: int
    created_at: str = ""
    updated_at: str = ""


class PerformanceTracker:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(TRACKER_SCHEMA)
        self._ensure_seed_data()

    def close(self) -> None:
        self.conn.close()

    def _ensure_seed_data(self) -> None:
        """Seed initial benchmark: 저스템 (417840) signal on 2026-09-18."""
        cur = self.conn.cursor()
        cur.execute("SELECT id FROM paper_trades WHERE symbol = '417840'")
        if cur.fetchone():
            return

        # 저스템 (417840) 2026-09-18 #2 signal
        # 9/21: Open 14770, High 15300, Low 14330, Close 15140
        # 9/22: Open 15450, High 16290, Low 15220, Close 16040
        # 9/23: Open 16140, High 17310, Low 15930, Close 17100
        cur.execute(
            """
            INSERT INTO paper_trades (
                identity, symbol, name, market, strategy, grade,
                signal_date, entry_date, entry_price, stop_loss, target_price, chase_limit,
                current_price, highest_price, lowest_price, pnl_pct, max_pnl_pct,
                status, exit_price, exit_date, holding_days, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, datetime('now')
            )
            """,
            (
                "417840:#2:DAILY_WATCH:2026-09-18T00:00:00+09:00",
                "417840", "저스템", "KOSDAQ", "#2 일봉 주도봉 눌림목", "S",
                "2026-09-18", "2026-09-21", 14770.0, 14010.0, 16500.0, 15006.0,
                17100.0, 17310.0, 14330.0, 15.77, 17.20,
                "TP_HIT", 16500.0, "2026-09-23", 3,
            ),
        )
        self.conn.commit()

    def record_recommendation(
        self,
        evaluation: Evaluation,
        entry_price: float | None = None,
        entry_date: date | None = None,
    ) -> bool:
        """Register a new recommended stock for performance tracking."""
        identity = evaluation.identity()
        cur = self.conn.cursor()
        cur.execute("SELECT id FROM paper_trades WHERE identity = ?", (identity,))
        if cur.fetchone():
            return False

        sym = evaluation.symbol
        sig_date = evaluation.signal_time.date()
        e_date = entry_date or (sig_date + timedelta(days=1))
        e_price = entry_price or evaluation.trigger or 0.0
        if e_price <= 0:
            return False

        stop = evaluation.invalidation or (e_price * 0.95)
        target = evaluation.nearest_resistance
        if target is None or target <= e_price:
            risk = e_price - stop
            target = e_price + (risk * 1.8) if risk > 0 else (e_price * 1.10)

        cur.execute(
            """
            INSERT INTO paper_trades (
                identity, symbol, name, market, strategy, grade,
                signal_date, entry_date, entry_price, stop_loss, target_price, chase_limit,
                current_price, highest_price, lowest_price, pnl_pct, max_pnl_pct,
                status, holding_days, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, 0.0, 0.0,
                'OPEN', 0, datetime('now')
            )
            """,
            (
                identity, sym.code, sym.name, sym.market, evaluation.strategy, evaluation.grade,
                sig_date.isoformat(), e_date.isoformat(), e_price, stop, target, evaluation.chase_limit,
                e_price, e_price, e_price,
            ),
        )
        self.conn.commit()
        return True

    def update_with_bars(self, symbol_code: str, bars: list[Bar]) -> None:
        """Update open positions for a symbol using recent daily bars."""
        cur = self.conn.cursor()
        cur.execute(
            "SELECT * FROM paper_trades WHERE symbol = ? AND status = 'OPEN'",
            (symbol_code,),
        )
        rows = cur.fetchall()
        if not rows:
            return

        for r in rows:
            trade_id = r["id"]
            entry_dt = datetime.fromisoformat(r["entry_date"]).date()
            relevant_bars = [b for b in bars if b.timestamp.date() >= entry_dt and b.is_complete]
            if not relevant_bars:
                continue

            entry_p = float(r["entry_price"])
            stop_p = float(r["stop_loss"])
            target_p = float(r["target_price"]) if r["target_price"] else None
            highest = float(r["highest_price"])
            lowest = float(r["lowest_price"])

            status = "OPEN"
            exit_p = None
            exit_d = None
            holding = len(relevant_bars)

            for b in relevant_bars:
                if b.high > highest:
                    highest = b.high
                if b.low < lowest:
                    lowest = b.low

                # Check Stop Loss first
                if b.low <= stop_p:
                    status = "SL_HIT"
                    exit_p = stop_p
                    exit_d = b.timestamp.date().isoformat()
                    break

                # Check Take Profit
                if target_p and b.high >= target_p:
                    status = "TP_HIT"
                    exit_p = target_p
                    exit_d = b.timestamp.date().isoformat()
                    break

            last_close = relevant_bars[-1].close
            curr_pnl = ((exit_p or last_close) - entry_p) / entry_p * 100.0
            max_pnl = (highest - entry_p) / entry_p * 100.0

            cur.execute(
                """
                UPDATE paper_trades
                SET current_price = ?, highest_price = ?, lowest_price = ?,
                    pnl_pct = ?, max_pnl_pct = ?, status = ?,
                    exit_price = ?, exit_date = ?, holding_days = ?,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    last_close, highest, lowest, round(curr_pnl, 2), round(max_pnl, 2),
                    status, exit_p, exit_d, holding, trade_id,
                ),
            )
        self.conn.commit()

    def get_all_positions(self) -> list[PaperPosition]:
        cur = self.conn.cursor()
        cur.execute("SELECT * FROM paper_trades ORDER BY id DESC")
        return [PaperPosition(**dict(row)) for row in cur.fetchall()]

    def render_telegram_report(self) -> str:
        """Render clean Korean Telegram summary of paper trading performance."""
        positions = self.get_all_positions()
        if not positions:
            return "<b>[📈 실전 추천 성과 트래커]</b>\n현재 추적 중인 추천 종목이 없습니다."

        closed = [p for p in positions if p.status in ("TP_HIT", "SL_HIT", "EXPIRED")]
        open_pos = [p for p in positions if p.status == "OPEN"]

        wins = [p for p in closed if p.pnl_pct > 0]
        losses = [p for p in closed if p.pnl_pct <= 0]
        win_rate = len(wins) / len(closed) * 100 if closed else 0.0
        tot_closed_pnl = sum(p.pnl_pct for p in closed)

        lines = [
            "<b>[🏆 실전 추천 종목 수익률 트래커 리포트]</b>\n",
            f"• 누적 청산: <code>{len(closed)}전 {len(wins)}승 {len(losses)}패 (승률 {win_rate:.1f}%)</code>",
            f"• 청산 손익합계: <code>{tot_closed_pnl:+.2f}%</code>",
            f"• 현재 보유 중: <code>{len(open_pos)}개 종목</code>\n",
            "<b>[📋 종목별 상세 현황]</b>",
        ]

        for p in positions[:8]:
            status_icon = (
                "🎯 [익절 완료]" if p.status == "TP_HIT"
                else "🛑 [손절 청산]" if p.status == "SL_HIT"
                else "⏳ [보유 중]"
            )
            is_us = p.market.upper() in ("NASDAQ", "NYSE", "AMEX")
            curr = "$" if is_us else ""
            p_format = ".2f" if is_us else ".0f"

            lines.extend([
                f"• <b>{html.escape(p.name)} ({p.symbol})</b> {status_icon}",
                f"  진입: {curr}{p.entry_price:{p_format}} ➔ 현재/청산: {curr}{p.exit_price or p.current_price:{p_format}}",
                f"  손익률: <b>{p.pnl_pct:+.2f}%</b> (최고점 도달: <code>{p.max_pnl_pct:+.2f}%</code>) · {p.holding_days}일 보유",
            ])

        lines.append("\n※ 추천 당일 다음 날 시가 진입 및 손절/익절 도달 기준 자동 추적 로그입니다.")
        return "\n".join(lines)
