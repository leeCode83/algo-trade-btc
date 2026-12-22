"""Local order simulation for DRY_RUN paper trading (todo 7.6)."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from typing import TypeVar

from algo_trade_btc.backtest.costs import is_entry_limit_filled
from algo_trade_btc.live.types import FillRecord, OpenPosition, OrderIntent
from algo_trade_btc.risk.limits import LIGHTER_BTC_MMR, estimate_isolated_liquidation_price

_DataclassT = TypeVar("_DataclassT")


def _default_now_ms() -> int:
    """Wall-clock epoch milliseconds; the default injectable ``now_fn``."""
    return int(time.time() * 1000)


@dataclass(frozen=True)
class _PendingEntry:
    """Internal pairing of a queued entry intent with its allocated order index."""

    intent: OrderIntent
    order_index: int


def _rebuild_dataclass(cls: type[_DataclassT], raw: dict, label: str) -> _DataclassT:
    """Rebuild ``cls`` from a flat snapshot dict, failing loudly on malformed state."""
    if not isinstance(raw, dict):
        raise ValueError(f"restored {label} must be a dict, got {type(raw).__name__}")
    field_names = {f.name for f in fields(cls)}
    absent = sorted(field_names - raw.keys())
    if absent:
        raise ValueError(f"restored {label} is missing fields: {absent}")
    kwargs = {name: raw[name] for name in field_names}
    try:
        return cls(**kwargs)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"restored {label} is invalid: {exc}") from exc


class PaperBroker:
    """Simulate Lighter fills locally from live mark-price ticks (DRY_RUN paper mode).

    Fill assumptions mirror the backtest (README "Honest Backtest Assumptions"):

    - Passive Post-Only entries fill only when a tick trades through the limit price
      plus an adverse touch buffer. The backtest ``touch_limit`` rule is reused
      (``is_entry_limit_filled``) with the tick as a high==low bar, so paper fills match
      backtest fills exactly. The fill price is the intent's limit price (maker fill).
    - Take-Profit exits fill at their maker limit level; Stop-Loss exits fill at their
      trigger level. When a single tick touches both, SL wins (conservative intra-tick
      rule). No bps slippage is re-applied on exits: paper mode feeds real market ticks,
      so the observed mark already carries live-book prices (``apply_taker_slippage``
      models the latency/quote-staleness gap the paper feed does not have).
    - Time stops exit at the observed mark price (taker market exit).
    """

    def __init__(
        self,
        *,
        initial_equity_usdc: float,
        touch_buffer_bps: float = 1.0,
        mmr: float = LIGHTER_BTC_MMR,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        if not math.isfinite(initial_equity_usdc) or initial_equity_usdc <= 0:
            raise ValueError(
                f"initial_equity_usdc must be a finite number > 0, got {initial_equity_usdc!r}"
            )
        if not math.isfinite(touch_buffer_bps) or touch_buffer_bps < 0:
            raise ValueError(
                f"touch_buffer_bps must be a finite number >= 0, got {touch_buffer_bps!r}"
            )
        if not (0.0 <= mmr < 1.0):
            raise ValueError(f"mmr must be in [0, 1), got {mmr!r}")

        self._equity_usdc = float(initial_equity_usdc)
        self._touch_buffer_bps = float(touch_buffer_bps)
        self._mmr = float(mmr)
        self._now_fn: Callable[[], int] = now_fn if now_fn is not None else _default_now_ms
        self._pending_entry: _PendingEntry | None = None
        self._position: OpenPosition | None = None
        self._fills: list[FillRecord] = []
        self._next_order_index = 1

    @property
    def equity_usdc(self) -> float:
        """Cash equity after realized pnl and funding."""
        return self._equity_usdc

    @property
    def position(self) -> OpenPosition | None:
        """Open paper position, or None when flat (stop updates replace the object)."""
        return self._position

    @property
    def pending_entry_order_index(self) -> int | None:
        """Index of the queued entry intent, or None when nothing is pending."""
        pending = self._pending_entry
        return None if pending is None else pending.order_index

    def submit_entry(self, intent: OrderIntent) -> int:
        """Queue one risk-approved entry intent; returns its allocated order index."""
        if self._pending_entry is not None:
            raise RuntimeError("pending entry already active; cancel it before submitting another")
        if self._position is not None:
            raise RuntimeError("cannot enter while a position is open")
        order_index = self._next_order_index
        self._next_order_index += 1
        self._pending_entry = _PendingEntry(intent=intent, order_index=order_index)
        return order_index

    def cancel_pending_entry(self, order_index: int) -> None:
        """Clear the pending entry when ``order_index`` matches; ValueError otherwise."""
        pending = self._pending_entry
        pending_index = None if pending is None else pending.order_index
        if pending is None or pending.order_index != order_index:
            raise ValueError(
                f"cancel_pending_entry mismatch: requested order_index={order_index}, "
                f"pending order_index={pending_index}"
            )
        self._pending_entry = None

    def poll_fills(self) -> list[FillRecord]:
        """Return queued fills in emission order and drain the queue."""
        drained = self._fills
        self._fills = []
        return drained

    def reduce_position(
        self, fraction: float, *, mark_price: float, ts_ms: int | None = None
    ) -> FillRecord:
        """Trim the open position by ``fraction`` (0, 1) at the mark price (guardrails)."""
        position = self._position
        if position is None:
            raise RuntimeError("cannot reduce when no position is open")
        if not math.isfinite(fraction) or not 0.0 < fraction < 1.0:
            raise ValueError(f"fraction must be in (0, 1), got {fraction!r}")
        trimmed_size = position.size_base * fraction
        remaining = position.size_base - trimmed_size
        pnl = self._exit_pnl(position, mark_price) * fraction
        self._equity_usdc += pnl
        fill = FillRecord(
            order_index=position.entry_order_index,
            kind="manual",
            price=mark_price,
            size_base=trimmed_size,
            ts_ms=ts_ms if ts_ms is not None else self._now_fn(),
        )
        # OpenPosition is frozen: publish the trimmed position as a replaced snapshot.
        self._position = replace(position, size_base=remaining)
        self._fills.append(fill)
        return fill

    def close_position_at_market(
        self, *, mark_price: float, ts_ms: int | None = None
    ) -> FillRecord:
        """Exit the whole open position at the mark price (guardrail close / manual)."""
        position = self._position
        if position is None:
            raise RuntimeError("cannot close when no position is open")
        pnl = self._exit_pnl(position, mark_price)
        self._equity_usdc += pnl
        fill = FillRecord(
            order_index=position.entry_order_index,
            kind="manual",
            price=mark_price,
            size_base=position.size_base,
            ts_ms=ts_ms if ts_ms is not None else self._now_fn(),
        )
        self._position = None
        self._fills.append(fill)
        return fill

    def on_market_tick(self, mark_price: float, ts_ms: int | None = None) -> None:
        """Advance the simulation by one live mark-price tick."""
        if not math.isfinite(mark_price) or mark_price <= 0:
            raise ValueError(f"mark_price must be a finite number > 0, got {mark_price!r}")
        if ts_ms is None:
            ts_ms = self._now_fn()
        if ts_ms < 0:
            raise ValueError(f"ts_ms must be >= 0, got {ts_ms!r}")

        self._fill_pending_entry(mark_price=mark_price, ts_ms=ts_ms)

        position = self._position
        if position is not None:
            exit_fill = self._resolve_exit(position, mark_price=mark_price, ts_ms=ts_ms)
            if exit_fill is not None:
                self._equity_usdc += self._exit_pnl(position, exit_fill.price)
                self._position = None
                self._fills.append(exit_fill)

        position = self._position
        if position is not None:
            self._ratchet_breakeven(position, mark_price=mark_price)

    def accrue_funding(
        self,
        *,
        funding_rate_1h: float,
        hours_elapsed: float,
        mark_price: float,
        ts_ms: int | None = None,
    ) -> float:
        """Apply funding over ``hours_elapsed`` to the open position; returns signed USDC.

        Convention matches perpetual futures and the backtest: with a positive rate the
        LONG pays and the SHORT receives (sign flips, so a negative rate pays LONGs).
        ``ts_ms`` is accepted for call-site symmetry with :meth:`on_market_tick`.
        """
        if not math.isfinite(hours_elapsed) or hours_elapsed < 0:
            raise ValueError(
                f"hours_elapsed must be a finite number >= 0, got {hours_elapsed!r}"
            )
        if not math.isfinite(funding_rate_1h):
            raise ValueError(f"funding_rate_1h must be finite, got {funding_rate_1h!r}")
        if not math.isfinite(mark_price) or mark_price <= 0:
            raise ValueError(f"mark_price must be a finite number > 0, got {mark_price!r}")
        if ts_ms is not None and ts_ms < 0:
            raise ValueError(f"ts_ms must be >= 0, got {ts_ms!r}")

        position = self._position
        if position is None:
            return 0.0
        notional_usdc = mark_price * position.size_base
        direction_sign = -1.0 if position.side == "LONG" else 1.0
        funding_usdc = direction_sign * funding_rate_1h * hours_elapsed * notional_usdc
        self._equity_usdc += funding_usdc
        return funding_usdc

    def export_state(self) -> dict:
        """JSON-able snapshot of equity, pending entry, open position, and order counter."""
        pending_raw = None
        if self._pending_entry is not None:
            pending_raw = {"order_index": self._pending_entry.order_index}
            pending_raw.update(asdict(self._pending_entry.intent))
        return {
            "equity_usdc": self._equity_usdc,
            "next_order_index": self._next_order_index,
            "pending_entry": pending_raw,
            "position": None if self._position is None else asdict(self._position),
        }

    def restore_state(self, state: dict) -> None:
        """Rebuild broker state from :meth:`export_state` output (crash recovery, todo 7.5).

        The transient fill queue is reset; drain fills before snapshotting.
        """
        if not isinstance(state, dict):
            raise ValueError(f"state must be a dict, got {type(state).__name__}")
        required = ("equity_usdc", "next_order_index", "pending_entry", "position")
        missing = [key for key in required if key not in state]
        if missing:
            raise ValueError(f"state is missing required keys: {missing}")

        equity = state["equity_usdc"]
        if (
            isinstance(equity, bool)
            or not isinstance(equity, (int, float))
            or not math.isfinite(equity)
            or equity <= 0
        ):
            raise ValueError(f"restored equity_usdc must be a finite number > 0, got {equity!r}")
        next_index = state["next_order_index"]
        if isinstance(next_index, bool) or not isinstance(next_index, int) or next_index < 1:
            raise ValueError(f"restored next_order_index must be an int >= 1, got {next_index!r}")

        pending_raw = state["pending_entry"]
        position_raw = state["position"]
        if pending_raw is not None and position_raw is not None:
            raise ValueError("corrupt state: a pending entry and an open position cannot coexist")

        pending = None
        if pending_raw is not None:
            intent = _rebuild_dataclass(OrderIntent, pending_raw, "pending_entry intent")
            order_index = pending_raw.get("order_index")
            valid_index = (
                isinstance(order_index, int)
                and not isinstance(order_index, bool)
                and order_index >= 1
            )
            if not valid_index:
                raise ValueError(
                    f"restored pending_entry.order_index must be an int >= 1, got {order_index!r}"
                )
            pending = _PendingEntry(intent=intent, order_index=order_index)

        position = None
        if position_raw is not None:
            position = _rebuild_dataclass(OpenPosition, position_raw, "position")

        self._equity_usdc = float(equity)
        self._next_order_index = int(next_index)
        self._pending_entry = pending
        self._position = position
        self._fills = []

    # -- internals ---------------------------------------------------------------

    def _fill_pending_entry(self, *, mark_price: float, ts_ms: int) -> None:
        """Open the position when the tick trades through the buffered limit."""
        pending = self._pending_entry
        if pending is None:
            return
        intent = pending.intent
        # Same touch_limit rule as the backtest; a tick is a bar with high == low.
        filled = is_entry_limit_filled(
            side=intent.side,
            limit_price=intent.entry_price,
            bar_high=mark_price,
            bar_low=mark_price,
            entry_fill_mode="touch_limit",
            touch_buffer_bps=self._touch_buffer_bps,
        )
        if not filled:
            return
        liquidation_price = estimate_isolated_liquidation_price(
            side=intent.side,
            entry_price=intent.entry_price,
            leverage=intent.leverage,
            mmr=self._mmr,
        )
        # sl/tp_order_index stay 0: attaching protection orders is the engine's job.
        self._position = OpenPosition(
            side=intent.side,
            entry_price=intent.entry_price,
            size_base=intent.size_base,
            leverage=intent.leverage,
            stop_loss=intent.stop_loss,
            take_profit=intent.take_profit,
            breakeven_trigger_price=intent.breakeven_trigger_price,
            r_distance=intent.r_distance,
            entry_time_ms=intent.created_at_ms,
            max_hold_minutes=intent.max_hold_minutes,
            liquidation_price=liquidation_price,
            entry_order_index=pending.order_index,
        )
        self._pending_entry = None
        self._fills.append(
            FillRecord(
                order_index=pending.order_index,
                kind="entry",
                price=intent.entry_price,
                size_base=intent.size_base,
                ts_ms=ts_ms,
            )
        )

    def _resolve_exit(
        self,
        position: OpenPosition,
        *,
        mark_price: float,
        ts_ms: int,
    ) -> FillRecord | None:
        """Resolve one exit rule per tick: SL first (conservative), then TP, then time."""
        if position.side == "LONG":
            sl_hit = mark_price <= position.stop_loss
            tp_hit = mark_price >= position.take_profit
        else:
            sl_hit = mark_price >= position.stop_loss
            tp_hit = mark_price <= position.take_profit

        if sl_hit:
            # Conservative intra-tick rule: a tick touching both SL and TP exits at SL.
            exit_price, kind = position.stop_loss, "stop_loss"
        elif tp_hit:
            exit_price, kind = position.take_profit, "take_profit"
        elif ts_ms - position.entry_time_ms >= position.max_hold_minutes * 60_000:
            exit_price, kind = mark_price, "time_stop"
        else:
            return None
        return FillRecord(
            order_index=position.entry_order_index,
            kind=kind,
            price=exit_price,
            size_base=position.size_base,
            ts_ms=ts_ms,
        )

    @staticmethod
    def _exit_pnl(position: OpenPosition, exit_price: float) -> float:
        if position.side == "LONG":
            return (exit_price - position.entry_price) * position.size_base
        return (position.entry_price - exit_price) * position.size_base

    def _ratchet_breakeven(self, position: OpenPosition, *, mark_price: float) -> None:
        """Move the stop to entry once the breakeven trigger is touched (one-way)."""
        if position.side == "LONG":
            triggered = mark_price >= position.breakeven_trigger_price
            not_yet_at_entry = position.stop_loss < position.entry_price
        else:
            triggered = mark_price <= position.breakeven_trigger_price
            not_yet_at_entry = position.stop_loss > position.entry_price
        if triggered and not_yet_at_entry:
            # OpenPosition is frozen: publish the ratcheted stop as a replaced snapshot.
            self._position = replace(position, stop_loss=position.entry_price)
