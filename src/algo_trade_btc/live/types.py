"""Shared data contracts for the live/paper execution engine (todo Kelompok 7)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OrderIntent:
    """A risk-approved entry the engine hands to a broker (paper or testnet)."""

    side: str  # "LONG" | "SHORT"
    entry_price: float  # Post-Only limit price
    stop_loss: float
    take_profit: float
    breakeven_trigger_price: float
    r_distance: float  # 1R price distance (equals the SL distance)
    max_hold_minutes: int
    size_base: float  # BTC size, already scaled to the exchange lot step
    leverage: int
    created_at_ms: int

    def __post_init__(self) -> None:
        if self.side not in ("LONG", "SHORT"):
            raise ValueError(f"side must be 'LONG' or 'SHORT', got {self.side!r}")
        for name, value in (
            ("entry_price", self.entry_price),
            ("stop_loss", self.stop_loss),
            ("take_profit", self.take_profit),
            ("r_distance", self.r_distance),
            ("size_base", self.size_base),
            ("created_at_ms", self.created_at_ms),
        ):
            if value <= 0:
                raise ValueError(f"{name} must be > 0, got {value}")
        if self.max_hold_minutes <= 0:
            raise ValueError(f"max_hold_minutes must be > 0, got {self.max_hold_minutes}")
        if self.leverage <= 0:
            raise ValueError(f"leverage must be > 0, got {self.leverage}")
        if self.side == "LONG":
            if not self.stop_loss < self.entry_price < self.take_profit:
                raise ValueError(
                    f"LONG requires stop_loss < entry_price < take_profit, got "
                    f"sl={self.stop_loss} entry={self.entry_price} tp={self.take_profit}"
                )
        else:
            if not self.take_profit < self.entry_price < self.stop_loss:
                raise ValueError(
                    f"SHORT requires take_profit < entry_price < stop_loss, got "
                    f"tp={self.take_profit} entry={self.entry_price} sl={self.stop_loss}"
                )


@dataclass(frozen=True)
class OpenPosition:
    """One open position as tracked by the engine, brokers, and the state store."""

    side: str  # "LONG" | "SHORT"
    entry_price: float
    size_base: float
    leverage: int
    stop_loss: float
    take_profit: float
    breakeven_trigger_price: float
    r_distance: float
    entry_time_ms: int
    max_hold_minutes: int
    liquidation_price: float
    entry_order_index: int = 0
    sl_order_index: int = 0  # 0 = not yet attached (guardrail no_tpsl watches this)
    tp_order_index: int = 0

    def __post_init__(self) -> None:
        if self.side not in ("LONG", "SHORT"):
            raise ValueError(f"side must be 'LONG' or 'SHORT', got {self.side!r}")
        if self.size_base <= 0 or self.entry_price <= 0 or self.r_distance <= 0:
            raise ValueError("size_base, entry_price and r_distance must be > 0")
        if self.leverage <= 0 or self.max_hold_minutes <= 0:
            raise ValueError("leverage and max_hold_minutes must be > 0")


@dataclass(frozen=True)
class FillRecord:
    """One executed fill (entry or exit) emitted by a broker."""

    order_index: int
    kind: str  # "entry" | "stop_loss" | "take_profit" | "time_stop"
    price: float
    size_base: float
    ts_ms: int

    def __post_init__(self) -> None:
        kinds = ("entry", "stop_loss", "take_profit", "time_stop", "manual")
        if self.kind not in kinds:
            raise ValueError(f"kind must be one of {kinds}, got {self.kind!r}")
        if self.price <= 0 or self.size_base <= 0 or self.ts_ms < 0:
            raise ValueError("price, size_base must be > 0 and ts_ms >= 0")


@dataclass
class BotState:
    """Mutable engine state persisted to SQLite for crash recovery (todo 7.5)."""

    active_regime: str
    candidate_regime: str | None
    candidate_streak: int
    equity_usdc: float
    hwm_equity_usdc: float
    working_capital_usdc: float | None
    reserve_capital_usdc: float | None
    daily_date_utc: str  # "YYYY-MM-DD" bucket for daily guard counters
    daily_trades: int
    daily_loss_pct: float
    consecutive_losses: int
    cooldown_until_ms: int
    updated_at_ms: int
