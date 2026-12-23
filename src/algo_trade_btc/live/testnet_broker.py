"""Bounded Post-Only chaser and protected exits on Lighter Testnet (todo 7.2-7.3)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from algo_trade_btc.execution.market_specs import MarketSpec
from algo_trade_btc.execution.scaling import (
    scale_price,
    scale_size,
    validate_min_order_constraints,
)
from algo_trade_btc.live.config import LiveConfig
from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter, wait_for_slot
from algo_trade_btc.live.types import OpenPosition, OrderIntent

# Constants mirrored 1:1 from lighter.SignerClient (verified offline in
# .venv/Lib/site-packages/lighter/signer_client.py):
#   ORDER_TYPE_LIMIT=0, ORDER_TYPE_MARKET=1, ORDER_TYPE_STOP_LOSS=2,
#   ORDER_TYPE_TAKE_PROFIT=4, ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL=0,
#   ORDER_TIME_IN_FORCE_GOOD_TILL_TIME=1, ORDER_TIME_IN_FORCE_POST_ONLY=2,
#   NIL_TRIGGER_PRICE=0.
ORDER_TYPE_LIMIT = 0
ORDER_TYPE_STOP_LOSS = 2
ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL = 0
ORDER_TIME_IN_FORCE_GOOD_TILL_TIME = 1
ORDER_TIME_IN_FORCE_POST_ONLY = 2
NIL_TRIGGER_PRICE = 0

STATUS_FILLED = "filled"
STATUS_OPEN = "open"
STATUS_CANCELLED = "cancelled"


class ChaserExhausted(RuntimeError):
    """The bounded chaser spent its replace budget; the live order was cancelled."""


class ChaserTimeout(RuntimeError):
    """The bounded chaser hit its wall-clock ceiling; the live order was cancelled."""


def _default_now_ms() -> int:
    """Epoch milliseconds, matching the injected ``now_fn`` contract."""
    return int(time.time() * 1000)


async def _default_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


async def _unwired_order_status(order_index: int) -> str:
    raise NotImplementedError(
        "order_status_fn is not wired: inject an async callable(order_index) -> "
        "'open' | 'filled' | 'cancelled' (e.g. AccountApi polling); the engine/runner "
        "owns that wiring and this module never builds API clients itself."
    )


async def _unwired_mid_price() -> float:
    raise NotImplementedError(
        "mid_price_fn is not wired: inject an async callable() -> float (e.g. the "
        "book mid from the WebSocket client); the engine/runner owns that wiring."
    )


async def _unwired_resolve_order_index(client_order_index: int) -> int:
    raise NotImplementedError(
        "resolve_order_index_fn is not wired: inject an async "
        "callable(client_order_index) -> int that resolves the exchange order_index "
        "(e.g. AccountOrderTracker.order_index); the send response carries no id."
    )


def _error_from_response(response: Any) -> str | None:
    """Extract the SDK error string from a ``(tx, resp, err)`` tuple, else ``None``."""
    if isinstance(response, tuple) and len(response) == 3:
        error = response[2]
        if isinstance(error, str) and error:
            return error
    return None


class TestnetBroker:
    """Places bounded Post-Only entries and reduceOnly SL/TP on Lighter Testnet.

    The Lighter ``SignerClient`` is always injected (never built here) and every
    exchange-bound call is gated by the injected ``SlidingWindowRateLimiter``.
    Market orders are structurally impossible: entries are LIMIT + POST_ONLY and
    exits are STOP_LOSS (triggered) or a resting reduceOnly LIMIT.
    """

    # pytest must not try to collect this "Test*" library class when tests import it.
    __test__ = False

    def __init__(
        self,
        *,
        signer: Any,
        market_spec: MarketSpec,
        rate_limiter: SlidingWindowRateLimiter,
        config: LiveConfig,
        now_fn: Callable[[], int] | None = None,
        sleep_fn: Callable[[float], Awaitable[None]] | None = None,
        order_status_fn: Callable[[int], Awaitable[str]] | None = None,
        mid_price_fn: Callable[[], Awaitable[float]] | None = None,
        resolve_order_index_fn: Callable[[int], Awaitable[int]] | None = None,
    ) -> None:
        for method_name in ("create_order", "cancel_order"):
            if not callable(getattr(signer, method_name, None)):
                raise ValueError(
                    f"signer must expose an async {method_name}(...) matching "
                    f"lighter.SignerClient's signature; got {type(signer).__name__}"
                )
        if not isinstance(market_spec, MarketSpec):
            raise ValueError(
                f"market_spec must be a MarketSpec, got {type(market_spec).__name__}"
            )
        if market_spec.market_id < 0:
            raise ValueError(
                f"market_spec.market_id must be >= 0, got {market_spec.market_id}"
            )
        if not callable(getattr(rate_limiter, "try_acquire", None)) or not callable(
            getattr(rate_limiter, "seconds_until_slot", None)
        ):
            raise ValueError("rate_limiter must expose try_acquire() and seconds_until_slot()")
        if not isinstance(config, LiveConfig):
            raise ValueError(f"config must be a LiveConfig, got {type(config).__name__}")

        self._signer = signer
        self._spec = market_spec
        self._rate_limiter = rate_limiter
        self._config = config
        self._chaser = config.chaser
        self._now_fn = now_fn or _default_now_ms
        self._sleep_fn = sleep_fn or _default_sleep
        self._order_status_fn = order_status_fn or _unwired_order_status
        self._mid_price_fn = mid_price_fn or _unwired_mid_price
        self._resolve_order_index_fn = (
            resolve_order_index_fn or _unwired_resolve_order_index
        )
        self._client_order_index = max(1, self._now_fn())
        # Counters for tests and engine observability (todo 7.2-7.3).
        self.stats: dict[str, int] = {
            "orders_placed": 0,
            "cancels": 0,
            "replaces": 0,
            "waits": 0,
        }

    # ------------------------------------------------------------------ plumbing

    def _next_client_order_index(self) -> int:
        # Monotonic ids seeded from the wall clock so a restarted process never
        # reuses ids from an older session (the tracker resolves orders by client id).
        self._client_order_index = max(self._client_order_index + 1, self._now_fn())
        return self._client_order_index

    async def _call_with_rate_limit(self, send: Callable[[], Awaitable[Any]]) -> Any:
        """Sleep until the limiter admits a slot, then issue exactly one signer call."""
        if await wait_for_slot(self._rate_limiter, self._sleep_fn):
            self.stats["waits"] += 1
        return await send()

    async def _place_order(
        self,
        *,
        price_int: int,
        size_int: int,
        is_ask: bool,
        order_type: int,
        time_in_force: int,
        reduce_only: bool,
        trigger_price: int,
    ) -> int:
        """Sign one create_order through the rate limiter; return the exchange order id."""
        client_order_index = self._next_client_order_index()

        async def send() -> Any:
            return await self._signer.create_order(
                market_index=self._spec.market_id,
                client_order_index=client_order_index,
                base_amount=size_int,
                price=price_int,
                is_ask=is_ask,
                order_type=order_type,
                time_in_force=time_in_force,
                reduce_only=reduce_only,
                trigger_price=trigger_price,
            )

        response = await self._call_with_rate_limit(send)
        error = _error_from_response(response)
        if error is not None:
            raise RuntimeError(
                f"create_order failed (client_order_index={client_order_index}, "
                f"market_id={self._spec.market_id}): {error}"
            )
        self.stats["orders_placed"] += 1
        # The send response carries no exchange order id; resolve it from the
        # signed client_order_index so cancels/status target the right order (7.2).
        return await self._resolve_order_index_fn(client_order_index)

    # ------------------------------------------------------------------ todo 7.2

    async def submit_entry_chase(self, intent: OrderIntent) -> int:
        """Place a Post-Only limit entry and chase it within hard config bounds.

        Returns the FILLED order's exchange order_index. ChaserExhausted and
        ChaserTimeout are raised after cancelling the live order cleanly. The chase
        always reconciles (fresh status AND mid price) before any replace, so no
        duplicate orders can be created (todo 7.2: "0 order ganda").
        """
        if not isinstance(intent, OrderIntent):
            raise ValueError(f"intent must be an OrderIntent, got {type(intent).__name__}")

        # Pre-flight min base/quote enforcement for this intent's notional (the helper's
        # (notional, price, spec) signature fits the intent's already-scaled size).
        validate_min_order_constraints(
            intent.size_base * intent.entry_price, intent.entry_price, self._spec
        )
        price_int = scale_price(intent.entry_price, self._spec)
        size_int = scale_size(intent.size_base, self._spec)
        is_ask = intent.side == "SHORT"

        current_price_int = price_int
        current_price = intent.entry_price
        live_index = await self._place_order(
            price_int=current_price_int,
            size_int=size_int,
            is_ask=is_ask,
            order_type=ORDER_TYPE_LIMIT,
            time_in_force=ORDER_TIME_IN_FORCE_POST_ONLY,
            reduce_only=False,
            trigger_price=NIL_TRIGGER_PRICE,
        )

        start_ms = self._now_fn()
        timeout_ms = self._chaser.timeout_minutes * 60_000.0  # wall-clock ceiling (ms)
        drift_tolerance = self._chaser.max_slippage_pct
        step = float(self._spec.price_step)  # one price_step of passive offset
        replaces = 0

        while True:
            # replace_delay_s >= 5s between checks (enforced by ChaserConfig), clamped
            # to the remaining budget so the deadline poll lands exactly on time.
            remaining_s = (timeout_ms - (self._now_fn() - start_ms)) / 1000.0
            await self._sleep_fn(min(self._chaser.replace_delay_s, max(0.0, remaining_s)))
            # Reconcile FIRST, never blind-replace: fresh status AND mid in one pass.
            try:
                status = await self._order_status_fn(live_index)
                if status == STATUS_FILLED:
                    return live_index
                mid = await self._mid_price_fn()
            except Exception:
                # A reconcile that cannot answer leaves the order unwatched; cancel
                # it so no fill can appear outside the bounded chase.
                await self.cancel_order(live_index)
                raise
            if status == STATUS_CANCELLED:
                raise RuntimeError(
                    f"entry order {live_index} was externally cancelled mid-chase "
                    "(unexpected during a bounded chase)"
                )
            if mid <= 0:
                raise RuntimeError(f"mid_price_fn returned a non-positive mid price: {mid}")

            timed_out = self._now_fn() - start_ms >= timeout_ms
            drifted = (
                mid > current_price * (1.0 + drift_tolerance)
                if intent.side == "LONG"
                else mid < current_price * (1.0 - drift_tolerance)
            )
            # No replacement after the deadline: the next block cancels instead.
            if drifted and not timed_out:
                # Replace budget is consumed per drift-triggered replace decision;
                # exceeding the ceiling cancels cleanly and fails loudly.
                if replaces + 1 > self._chaser.max_replace_count:
                    await self.cancel_order(live_index)
                    raise ChaserExhausted(
                        f"entry chase exceeded max_replace_count="
                        f"{self._chaser.max_replace_count} for order_index={live_index}; "
                        "live order cancelled cleanly"
                    )
                if intent.side == "LONG":
                    # Follow the mid from one step below it, capped by the slippage
                    # ceiling; both bounds keep the buy limit strictly below the mid.
                    desired = min(
                        mid - step,
                        intent.entry_price * (1.0 + self._chaser.max_slippage_pct),
                    )
                else:
                    # Mirror: sell limit stays one step above the mid, floored by the
                    # slippage bound.
                    desired = max(
                        mid + step,
                        intent.entry_price * (1.0 - self._chaser.max_slippage_pct),
                    )
                new_price_int = scale_price(desired, self._spec)
                if new_price_int != current_price_int:
                    # Cancel-then-place keeps exactly one live order at any moment.
                    await self.cancel_order(live_index)
                    live_index = await self._place_order(
                        price_int=new_price_int,
                        size_int=size_int,
                        is_ask=is_ask,
                        order_type=ORDER_TYPE_LIMIT,
                        time_in_force=ORDER_TIME_IN_FORCE_POST_ONLY,
                        reduce_only=False,
                        trigger_price=NIL_TRIGGER_PRICE,
                    )
                    current_price_int = new_price_int
                    current_price = new_price_int / (10.0 ** self._spec.price_decimals)
                replaces += 1
                self.stats["replaces"] = replaces

            if timed_out:
                # The deadline poll above already returned any last-window fill;
                # nothing remains but a clean cancel of the still-open order.
                await self.cancel_order(live_index)
                raise ChaserTimeout(
                    f"entry chase exceeded timeout_minutes={self._chaser.timeout_minutes} "
                    f"for order_index={live_index}; live order cancelled cleanly"
                )

    # ------------------------------------------------------------------ todo 7.3

    async def submit_protection(self, position: OpenPosition) -> tuple[int, int]:
        """Attach reduceOnly SL (markPrice trigger) and reduceOnly TP to a position.

        Returns ``(sl_order_index, tp_order_index)``. Exactly two orders are sent and
        neither can open exposure (reduce_only=True on both).
        """
        if not isinstance(position, OpenPosition):
            raise ValueError(f"position must be an OpenPosition, got {type(position).__name__}")
        if position.side == "LONG":
            # LONG exits: sell-stop below entry, sell-limit above entry.
            if not position.stop_loss < position.entry_price < position.take_profit:
                raise ValueError(
                    f"LONG exits must satisfy stop_loss < entry_price < take_profit, got "
                    f"sl={position.stop_loss} entry={position.entry_price} "
                    f"tp={position.take_profit}"
                )
            is_ask = True
        else:
            # SHORT exits: buy-limit below entry, buy-stop above entry.
            if not position.take_profit < position.entry_price < position.stop_loss:
                raise ValueError(
                    f"SHORT exits must satisfy take_profit < entry_price < stop_loss, got "
                    f"tp={position.take_profit} entry={position.entry_price} "
                    f"sl={position.stop_loss}"
                )
            is_ask = False

        stop_price_int = scale_price(position.stop_loss, self._spec)
        tp_price_int = scale_price(position.take_profit, self._spec)
        size_int = scale_size(position.size_base, self._spec)

        # SL: STOP_LOSS (2) + IOC (0), mirroring SignerClient.create_sl_order (POST_ONLY
        # is rejected for trigger orders); the trigger fires on markPrice and the signed
        # price bound reuses the trigger value (stop-market semantics).
        sl_index = await self._place_order(
            price_int=stop_price_int,
            size_int=size_int,
            is_ask=is_ask,
            order_type=ORDER_TYPE_STOP_LOSS,
            time_in_force=ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
            reduce_only=True,
            trigger_price=stop_price_int,
        )
        # TP: resting reduceOnly LIMIT (0) + GOOD_TILL_TIME at take_profit with no
        # trigger (NIL_TRIGGER_PRICE) -- the spec's reduceOnly limit-exit; the SDK's
        # create_tp_order wraps TP as a triggered IOC order, unneeded for a resting exit.
        tp_index = await self._place_order(
            price_int=tp_price_int,
            size_int=size_int,
            is_ask=is_ask,
            order_type=ORDER_TYPE_LIMIT,
            time_in_force=ORDER_TIME_IN_FORCE_GOOD_TILL_TIME,
            reduce_only=True,
            trigger_price=NIL_TRIGGER_PRICE,
        )
        return sl_index, tp_index

    # ------------------------------------------------------------------ todo 7.2

    async def cancel_order(self, order_index: int) -> None:
        """Cancel one order through the rate limiter; exchange errors raise RuntimeError."""
        if isinstance(order_index, bool) or not isinstance(order_index, int) or order_index <= 0:
            raise ValueError(f"order_index must be a positive int, got {order_index!r}")

        async def send() -> Any:
            return await self._signer.cancel_order(
                market_index=self._spec.market_id,
                order_index=order_index,
            )

        response = await self._call_with_rate_limit(send)
        error = _error_from_response(response)
        if error is not None:
            raise RuntimeError(
                f"cancel_order failed for order_index={order_index} "
                f"(market_id={self._spec.market_id}): {error}"
            )
        self.stats["cancels"] += 1
