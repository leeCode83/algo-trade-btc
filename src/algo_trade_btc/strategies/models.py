"""Validated strategy configuration and signal models (todo 5.4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from algo_trade_btc.router.state_machine import Regime

Side = Literal["LONG", "SHORT"]


@dataclass(frozen=True)
class StrategySpec:
    """Immutable configuration for one directional strategy module."""

    name: str
    family: str
    side: Side
    allowed_regime: Regime
    sl_atr_mult: float
    tp_r_multiple: float
    breakeven_trigger_r: float = 1.0
    time_stop_bars: int | None = None
    time_stop_hours: int | None = None
    reduce_only: bool = True
    enabled: bool = True

    def __post_init__(self) -> None:
        if self.side not in ("LONG", "SHORT"):
            raise ValueError(f"{self.name}: side must be 'LONG' or 'SHORT', got {self.side!r}")
        if not (1.5 <= self.sl_atr_mult <= 2.5):
            raise ValueError(
                f"{self.name}: sl_atr_mult must be in [1.5, 2.5], got {self.sl_atr_mult}"
            )
        if self.tp_r_multiple < 1.5:
            raise ValueError(
                f"{self.name}: tp_r_multiple must be >= 1.5, got {self.tp_r_multiple}"
            )
        if self.breakeven_trigger_r != 1.0:
            raise ValueError(
                f"{self.name}: breakeven_trigger_r must be 1.0, got {self.breakeven_trigger_r}"
            )
        if self.reduce_only is not True:
            raise ValueError(f"{self.name}: exit orders MUST use reduce_only=True")

        valid_bars = self.time_stop_bars is not None and 4 <= self.time_stop_bars <= 8
        valid_hours = self.time_stop_hours is not None and 4 <= self.time_stop_hours <= 24
        if not (valid_bars or valid_hours):
            raise ValueError(
                f"{self.name}: require time_stop_bars in [4, 8] or time_stop_hours in [4, 24]"
            )


@dataclass(frozen=True)
class StrategySignal:
    """Concrete trade instruction generated for a single closed bar."""

    strategy_name: str
    side: Side
    entry_price: float
    stop_loss: float
    take_profit: float
    breakeven_trigger_price: float
    reduce_only: bool = True
