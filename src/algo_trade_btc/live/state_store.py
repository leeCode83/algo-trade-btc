"""SQLite persistence for the live engine's crash recovery (todo 7.4-7.5)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from algo_trade_btc.live.types import BotState, OpenPosition

EXIT_REASONS = ("stop_loss", "take_profit", "time_stop", "manual")
ORDER_ROLES = ("entry", "sl", "tp")
ORDER_STATUSES = ("pending", "open", "filled", "cancelled")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bot_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_regime TEXT NOT NULL,
    candidate_regime TEXT NULL,
    candidate_streak INTEGER NOT NULL,
    equity_usdc REAL NOT NULL,
    hwm_equity_usdc REAL NOT NULL,
    working_capital_usdc REAL NULL,
    reserve_capital_usdc REAL NULL,
    daily_date_utc TEXT NOT NULL,
    daily_trades INTEGER NOT NULL,
    daily_loss_pct REAL NOT NULL,
    consecutive_losses INTEGER NOT NULL,
    cooldown_until_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    side TEXT,
    entry_price REAL,
    size_base REAL,
    leverage INTEGER,
    stop_loss REAL,
    take_profit REAL,
    breakeven_trigger_price REAL,
    r_distance REAL,
    entry_time_ms INTEGER,
    max_hold_minutes INTEGER,
    liquidation_price REAL,
    entry_order_index INTEGER,
    sl_order_index INTEGER,
    tp_order_index INTEGER,
    closed_at_ms INTEGER NULL,
    exit_reason TEXT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    opened_at_ms INTEGER,
    closed_at_ms INTEGER,
    side TEXT,
    entry_price REAL,
    exit_price REAL,
    size_base REAL,
    gross_usdc REAL,
    funding_usdc REAL,
    slippage_usdc REAL,
    net_usdc REAL,
    exit_reason TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    order_index INTEGER PRIMARY KEY,
    role TEXT CHECK (role IN ('entry','sl','tp')),
    status TEXT CHECK (status IN ('pending','open','filled','cancelled')),
    price REAL,
    size_base REAL,
    created_at_ms INTEGER,
    updated_at_ms INTEGER
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class StateStore:
    """Synchronous SQLite store persisting live-engine state for crash recovery."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying connection (uncommitted writes are lost)."""
        self._conn.close()

    # -- bot state ---------------------------------------------------------

    def save_bot_state(self, state: BotState) -> None:
        """Replace the single ``bot_state`` row (id = 1) in one transaction."""
        self._conn.execute(
            """
            INSERT OR REPLACE INTO bot_state (
                id, active_regime, candidate_regime, candidate_streak, equity_usdc,
                hwm_equity_usdc, working_capital_usdc, reserve_capital_usdc,
                daily_date_utc, daily_trades, daily_loss_pct, consecutive_losses,
                cooldown_until_ms, updated_at_ms
            ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                state.active_regime,
                state.candidate_regime,
                state.candidate_streak,
                state.equity_usdc,
                state.hwm_equity_usdc,
                state.working_capital_usdc,
                state.reserve_capital_usdc,
                state.daily_date_utc,
                state.daily_trades,
                state.daily_loss_pct,
                state.consecutive_losses,
                state.cooldown_until_ms,
                state.updated_at_ms,
            ),
        )
        self._conn.commit()

    def load_bot_state(self) -> BotState | None:
        """Return the persisted engine state, or None when the store is empty."""
        row = self._conn.execute("SELECT * FROM bot_state WHERE id = 1").fetchone()
        if row is None:
            return None
        return BotState(
            active_regime=row["active_regime"],
            candidate_regime=row["candidate_regime"],
            candidate_streak=row["candidate_streak"],
            equity_usdc=row["equity_usdc"],
            hwm_equity_usdc=row["hwm_equity_usdc"],
            working_capital_usdc=row["working_capital_usdc"],
            reserve_capital_usdc=row["reserve_capital_usdc"],
            daily_date_utc=row["daily_date_utc"],
            daily_trades=row["daily_trades"],
            daily_loss_pct=row["daily_loss_pct"],
            consecutive_losses=row["consecutive_losses"],
            cooldown_until_ms=row["cooldown_until_ms"],
            updated_at_ms=row["updated_at_ms"],
        )

    # -- positions ---------------------------------------------------------

    def save_open_position(self, pos: OpenPosition) -> int:
        """Insert one open position and return its row id.

        Raises RuntimeError when an open position already exists: the engine
        tracks at most one position, and a duplicate row would break the
        "0 posisi ganda" crash-recovery target.
        """
        if self.load_open_position() is not None:
            raise RuntimeError("an open position already exists; refusing to save a duplicate")
        cursor = self._conn.execute(
            """
            INSERT INTO positions (
                side, entry_price, size_base, leverage, stop_loss, take_profit,
                breakeven_trigger_price, r_distance, entry_time_ms, max_hold_minutes,
                liquidation_price, entry_order_index, sl_order_index, tp_order_index,
                closed_at_ms, exit_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
            """,
            (
                pos.side,
                pos.entry_price,
                pos.size_base,
                pos.leverage,
                pos.stop_loss,
                pos.take_profit,
                pos.breakeven_trigger_price,
                pos.r_distance,
                pos.entry_time_ms,
                pos.max_hold_minutes,
                pos.liquidation_price,
                pos.entry_order_index,
                pos.sl_order_index,
                pos.tp_order_index,
            ),
        )
        self._conn.commit()
        return int(cursor.lastrowid)

    def load_open_position(self) -> OpenPosition | None:
        """Return the single open position (closed_at_ms IS NULL), or None."""
        row = self._conn.execute(
            """
            SELECT * FROM positions WHERE closed_at_ms IS NULL ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        return OpenPosition(
            side=row["side"],
            entry_price=row["entry_price"],
            size_base=row["size_base"],
            leverage=row["leverage"],
            stop_loss=row["stop_loss"],
            take_profit=row["take_profit"],
            breakeven_trigger_price=row["breakeven_trigger_price"],
            r_distance=row["r_distance"],
            entry_time_ms=row["entry_time_ms"],
            max_hold_minutes=row["max_hold_minutes"],
            liquidation_price=row["liquidation_price"],
            entry_order_index=row["entry_order_index"],
            sl_order_index=row["sl_order_index"],
            tp_order_index=row["tp_order_index"],
        )

    def update_position_protection(
        self, *, position_id: int, sl_order_index: int, tp_order_index: int
    ) -> None:
        """Attach the SL/TP order indexes to an existing position row."""
        cursor = self._conn.execute(
            "UPDATE positions SET sl_order_index = ?, tp_order_index = ? WHERE id = ?",
            (sl_order_index, tp_order_index, position_id),
        )
        if cursor.rowcount == 0:
            raise ValueError(f"position_id={position_id} does not exist in positions")
        self._conn.commit()

    def update_position_stop(self, *, position_id: int, stop_loss: float) -> None:
        """Overwrite the stop loss of an existing position row (breakeven move)."""
        cursor = self._conn.execute(
            "UPDATE positions SET stop_loss = ? WHERE id = ?",
            (stop_loss, position_id),
        )
        if cursor.rowcount == 0:
            raise ValueError(f"position_id={position_id} does not exist in positions")
        self._conn.commit()

    def close_position(self, *, position_id: int, exit_reason: str, closed_at_ms: int) -> None:
        """Mark an open position row as closed with the given exit reason."""
        if exit_reason not in EXIT_REASONS:
            raise ValueError(f"exit_reason must be one of {EXIT_REASONS}, got {exit_reason!r}")
        cursor = self._conn.execute(
            """
            UPDATE positions
            SET closed_at_ms = ?, exit_reason = ?
            WHERE id = ? AND closed_at_ms IS NULL
            """,
            (closed_at_ms, exit_reason, position_id),
        )
        if cursor.rowcount == 0:
            raise ValueError(f"no open position with id={position_id} to close")
        self._conn.commit()

    # -- trades ------------------------------------------------------------

    def record_trade(
        self,
        *,
        opened_at_ms: int,
        closed_at_ms: int,
        side: str,
        entry_price: float,
        exit_price: float,
        size_base: float,
        gross_usdc: float,
        funding_usdc: float,
        slippage_usdc: float,
        net_usdc: float,
        exit_reason: str,
    ) -> None:
        """Append one closed trade to the trade log."""
        self._conn.execute(
            """
            INSERT INTO trades (
                opened_at_ms, closed_at_ms, side, entry_price, exit_price, size_base,
                gross_usdc, funding_usdc, slippage_usdc, net_usdc, exit_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                opened_at_ms,
                closed_at_ms,
                side,
                entry_price,
                exit_price,
                size_base,
                gross_usdc,
                funding_usdc,
                slippage_usdc,
                net_usdc,
                exit_reason,
            ),
        )
        self._conn.commit()

    def load_recent_trades(self, *, since_ms: int) -> list[dict]:
        """Return trades closed at or after ``since_ms``, ordered by close time."""
        rows = self._conn.execute(
            "SELECT * FROM trades WHERE closed_at_ms >= ? ORDER BY closed_at_ms",
            (since_ms,),
        ).fetchall()
        return [dict(row) for row in rows]

    # -- orders ------------------------------------------------------------

    def upsert_order(
        self,
        *,
        order_index: int,
        role: str,
        status: str,
        price: float,
        size_base: float,
        ts_ms: int,
    ) -> None:
        """Insert or replace one tracked order (created_at_ms = updated_at_ms = ts_ms)."""
        if role not in ORDER_ROLES:
            raise ValueError(f"role must be one of {ORDER_ROLES}, got {role!r}")
        if status not in ORDER_STATUSES:
            raise ValueError(f"status must be one of {ORDER_STATUSES}, got {status!r}")
        self._conn.execute(
            """
            INSERT OR REPLACE INTO orders (
                order_index, role, status, price, size_base, created_at_ms, updated_at_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (order_index, role, status, price, size_base, ts_ms, ts_ms),
        )
        self._conn.commit()

    def update_order_status(self, *, order_index: int, status: str, ts_ms: int) -> None:
        """Transition a tracked order to ``status`` at ``ts_ms``."""
        if status not in ORDER_STATUSES:
            raise ValueError(f"status must be one of {ORDER_STATUSES}, got {status!r}")
        cursor = self._conn.execute(
            "UPDATE orders SET status = ?, updated_at_ms = ? WHERE order_index = ?",
            (status, ts_ms, order_index),
        )
        if cursor.rowcount == 0:
            raise ValueError(f"order_index={order_index} is not a known order")
        self._conn.commit()

    def load_active_orders(self) -> list[dict]:
        """Return orders still awaiting resolution (status pending or open)."""
        rows = self._conn.execute(
            """
            SELECT * FROM orders WHERE status IN ('pending', 'open') ORDER BY order_index
            """
        ).fetchall()
        return [dict(row) for row in rows]

    # -- key/value snapshots -------------------------------------------------

    def set_kv(self, key: str, value: str) -> None:
        """Store one JSON-serialized snapshot under a stable key."""
        if not key:
            raise ValueError("kv key must be a non-empty string")
        self._conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def get_kv(self, key: str) -> str | None:
        """Return the stored snapshot for ``key``, or None when absent."""
        row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])
