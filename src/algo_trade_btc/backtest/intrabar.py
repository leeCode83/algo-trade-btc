"""Pessimistic intra-bar Stop-Loss / Take-Profit resolver (todo 3.2)."""

from __future__ import annotations

from typing import Literal

Side = Literal["LONG", "SHORT"]
ExitReason = Literal["SL", "TP"]


def resolve_intrabar_exit(
    *,
    side: Side,
    bar_open: float,
    bar_high: float,
    bar_low: float,
    stop_loss: float,
    take_profit: float,
) -> tuple[ExitReason | None, float | None]:
    """Resolve SL/TP within one bar using pessimistic ordering (SL always beats TP).

    When a bar gaps past the stop-loss on its open, fills at ``bar_open`` rather than
    the idealized ``stop_loss`` price so backtests never understate gap risk.
    """
    if bar_high < bar_low:
        raise ValueError(f"Invalid OHLC bar: bar_high ({bar_high}) < bar_low ({bar_low})")

    side_norm = side.upper()
    if side_norm == "LONG":
        if not (stop_loss < take_profit):
            raise ValueError(
                f"LONG requires stop_loss ({stop_loss}) < take_profit ({take_profit})"
            )
        if bar_open <= stop_loss:
            return ("SL", float(bar_open))
        sl_hit = bar_low <= stop_loss
        tp_hit = bar_high >= take_profit
        if sl_hit:
            return ("SL", float(stop_loss))
        if tp_hit:
            return ("TP", float(take_profit))
        return (None, None)

    if side_norm == "SHORT":
        if not (stop_loss > take_profit):
            raise ValueError(
                f"SHORT requires stop_loss ({stop_loss}) > take_profit ({take_profit})"
            )
        if bar_open >= stop_loss:
            return ("SL", float(bar_open))
        sl_hit = bar_high >= stop_loss
        tp_hit = bar_low <= take_profit
        if sl_hit:
            return ("SL", float(stop_loss))
        if tp_hit:
            return ("TP", float(take_profit))
        return (None, None)

    raise ValueError(f"side must be 'LONG' or 'SHORT', got {side!r}")
