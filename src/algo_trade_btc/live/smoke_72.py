"""Live Testnet smoke scenarios for the bounded Post-Only chaser (todo 7.2).

The pure pieces below (RecordingSigner, scripted mids, size helpers, check_*) are
unit-tested offline; ``run_scenario`` orchestrates real Testnet API calls and stays
thin. Every entry order is minimum-size and parked below the mid, so nothing fills
unless BTC moves 0.5-1% against the scenario; any accidental fill is closed with a
reduceOnly market order in ``flatten_if_position``.

Usage:
    uv run python -m algo_trade_btc.live.smoke_72 replace   # ~1 min, foreground
    uv run python -m algo_trade_btc.live.smoke_72 timeout   # ~31 min, background
    uv run python -m algo_trade_btc.live.smoke_72 sweep     # cancel leftovers
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any

from algo_trade_btc.execution.market_specs import MarketSpec
from algo_trade_btc.execution.scaling import scale_price, scale_size

ORDER_TYPE_LIMIT = 0
ORDER_TIME_IN_FORCE_POST_ONLY = 2


class RecordingSigner:
    """Delegates every signer call to the real client while recording the shape.

    The records are the client-side evidence for todo 7.2: order types, post-only
    flags, prices, reduce-only bits, client ids, and wall-clock pacing.
    """

    def __init__(self, signer: Any) -> None:
        self._signer = signer
        self.calls: list[dict[str, Any]] = []

    def _stamp(self, op: str, **fields: Any) -> dict[str, Any]:
        record = {"t_ms": int(time.time() * 1000), "op": op}
        record.update(fields)
        self.calls.append(record)
        return record

    async def create_order(self, **kwargs: Any) -> Any:
        self._stamp(
            "create",
            order_type=kwargs.get("order_type"),
            time_in_force=kwargs.get("time_in_force"),
            price_int=kwargs.get("price"),
            reduce_only=bool(kwargs.get("reduce_only", False)),
            client_order_index=kwargs.get("client_order_index"),
        )
        return await self._signer.create_order(**kwargs)

    async def cancel_order(self, **kwargs: Any) -> Any:
        self._stamp("cancel", order_index=kwargs.get("order_index"))
        return await self._signer.cancel_order(**kwargs)

    async def create_market_order(self, **kwargs: Any) -> Any:
        self._stamp(
            "create",
            order_type=1,  # ORDER_TYPE_MARKET
            time_in_force=None,
            price_int=kwargs.get("avg_execution_price"),
            reduce_only=bool(kwargs.get("reduce_only", False)),
            client_order_index=kwargs.get("client_order_index"),
        )
        return await self._signer.create_market_order(**kwargs)

    def create_auth_token_with_expiry(self, **kwargs: Any) -> Any:
        return self._signer.create_auth_token_with_expiry(**kwargs)


def _auth_token(signer: Any) -> str:
    """Normalized auth string (the SDK returns a ``(token, ..., err)`` tuple)."""
    from algo_trade_btc.live.order_tracker import normalize_auth_token

    return normalize_auth_token(signer.create_auth_token_with_expiry())


def ramping_mid(values: list[float]) -> tuple[Callable[[], Awaitable[float]], dict[str, int]]:
    """Scripted mid fn: successive values, repeating the last once exhausted."""
    state = {"n": 0}

    async def mid() -> float:
        index = min(state["n"], len(values) - 1)
        state["n"] += 1
        return values[index]

    return mid, state


def frozen_mid(price: float) -> Callable[[], Awaitable[float]]:
    """Scripted mid fn that never moves: only the wall clock can end the chase."""

    async def mid() -> float:
        return price

    return mid


def smallest_order_size(spec: MarketSpec, price: float) -> float:
    """Smallest BTC size passing min_base_amount and min_quote_amount at ``price``.

    Rounded up to whole ``amount_step`` lots so a partial fill is impossible: the
    order is one lot, so it fills completely or not at all.
    """
    need_base = max(spec.min_base_amount, spec.min_quote_amount / Decimal(str(price)))
    lots = (need_base / spec.amount_step).to_integral_value(rounding=ROUND_CEILING)
    # ponytail: +1 lot absorbs the broker's float round-trip drift (notional is
    # re-derived as float product then floored via Decimal ROUND_DOWN, which can
    # shave one micro-lot; caught live at 47405.2 USDC). Revisit if notional grows.
    lots += 1
    return float(lots * spec.amount_step)


# ------------------------------------------------------------------ evidence


def _entry_creates(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Create records for non-reduceOnly orders (entries; excludes exit fills)."""
    return [c for c in calls if c["op"] == "create" and not c["reduce_only"]]


def _slippage_cap_int(spec: MarketSpec, entry_price: float, slippage_pct: float) -> int:
    """Highest legal entry price in scaled ints, recomputed with Decimal only."""
    tick = Decimal(10) ** -spec.price_decimals
    cap_price = Decimal(str(entry_price)) * Decimal(str(1.0 + slippage_pct))
    return int((cap_price.quantize(tick, rounding=ROUND_HALF_UP)) / tick)


def check_replace(
    calls: list[dict[str, Any]],
    *,
    spec: MarketSpec,
    entry_price: float,
    slippage_pct: float,
    replaces: int,
    exhausted: bool,
) -> list[tuple[str, bool, str]]:
    """Grade one replace-scenario recording against the todo 7.2 bounds."""
    checks: list[tuple[str, bool, str]] = []
    entries = _entry_creates(calls)

    bad_kind = [
        c for c in entries
        if c["order_type"] != ORDER_TYPE_LIMIT
        or c["time_in_force"] != ORDER_TIME_IN_FORCE_POST_ONLY
    ]
    checks.append((
        "entry_orders_all_limit_post_only",
        not bad_kind,
        f"{len(entries)} entry creates, {len(bad_kind)} non post-only limit",
    ))

    cap_int = _slippage_cap_int(spec, entry_price, slippage_pct)
    worst = max((c["price_int"] for c in entries), default=0)
    checks.append((
        "entry_prices_within_slippage_cap",
        worst <= cap_int,
        f"max_entry_price_int={worst} cap={cap_int}",
    ))

    checks.append((
        "replace_budget_respected",
        replaces <= 5,
        f"replace_decisions={replaces} max=5",
    ))
    checks.append(("chaser_exhausted_as_expected", exhausted, f"exhausted={exhausted}"))

    gaps = [
        b["t_ms"] - a["t_ms"]
        for a, b in zip(entries, entries[1:], strict=False)
    ]
    checks.append((
        "replace_gap_at_least_5s",
        all(gap >= 5000 for gap in gaps),
        f"min_gap_ms={min(gaps) if gaps else None} (n={len(gaps)})",
    ))

    first_create = next(
        (i for i, c in enumerate(calls) if c["op"] == "create" and not c["reduce_only"]),
        None,
    )
    unguarded = []
    for i, c in enumerate(calls):
        if c["op"] == "create" and not c["reduce_only"] and i != first_create:
            if not any(e["op"] == "cancel" for e in calls[:i]):
                unguarded.append(c["client_order_index"])
    checks.append((
        "every_replace_preceded_by_cancel",
        not unguarded,
        f"creates_without_earlier_cancel={unguarded or 'none'}",
    ))

    cancels = sum(1 for c in calls if c["op"] == "cancel")
    checks.append((
        "no_entry_order_left_open",
        len(entries) == cancels,
        f"entry_creates={len(entries)} cancels={cancels}",
    ))
    return checks


def check_timeout(
    calls: list[dict[str, Any]],
    *,
    spec: MarketSpec,
    timeout_ms: int = 1_800_000,
    timed_out: bool,
) -> list[tuple[str, bool, str]]:
    """Grade one timeout-scenario recording against the todo 7.2 bounds."""
    checks: list[tuple[str, bool, str]] = []
    entries = _entry_creates(calls)

    checks.append((
        "single_entry_order",
        len(entries) == 1,
        f"entry_creates={len(entries)}",
    ))
    ok_kind = bool(entries) and (
        entries[0]["order_type"] == ORDER_TYPE_LIMIT
        and entries[0]["time_in_force"] == ORDER_TIME_IN_FORCE_POST_ONLY
    )
    checks.append((
        "entry_order_limit_post_only",
        ok_kind,
        f"order_type={entries[0]['order_type'] if entries else None} "
        f"tif={entries[0]['time_in_force'] if entries else None}",
    ))

    cancel = next((c for c in calls if c["op"] == "cancel"), None)
    gap_ms = (cancel["t_ms"] - entries[0]["t_ms"]) if cancel and entries else -1
    checks.append((
        "cancel_lands_in_timeout_window",
        timeout_ms <= gap_ms <= timeout_ms + 5_000,  # +1 poll interval tolerance
        f"create_to_cancel_ms={gap_ms} window=[{timeout_ms},{timeout_ms + 5_000}]",
    ))
    checks.append(("chaser_timed_out_as_expected", timed_out, f"timed_out={timed_out}"))

    cancels = sum(1 for c in calls if c["op"] == "cancel")
    checks.append((
        "no_entry_order_left_open",
        len(entries) == cancels,
        f"entry_creates={len(entries)} cancels={cancels}",
    ))
    return checks


async def flatten_if_position(
    signer: Any,
    spec: MarketSpec,
    position_size_base: float,
    bound_price: float,
) -> bool:
    """Close a LONG with one reduceOnly market order; True when an order was sent.

    ``bound_price`` is the worst acceptable execution price; the exchange fills the
    market order against the book inside that bound.
    """
    if position_size_base <= 0:
        return False
    await signer.create_market_order(
        market_index=spec.market_id,
        client_order_index=int(time.time() * 1000),
        base_amount=scale_size(position_size_base, spec),
        avg_execution_price=scale_price(bound_price, spec),
        is_ask=True,  # the smoke only ever opens LONG entries
        reduce_only=True,
    )
    return True


# ------------------------------------------------------------- orchestration
# Thin live-only glue (no unit tests): every branch below hits the real Testnet.


def _print_checks(checks: list[tuple[str, bool, str]]) -> bool:
    all_passed = True
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
        all_passed = all_passed and ok
    return all_passed


def _signed_position_size(positions: list[Any], market_id: int) -> float:
    total = 0.0
    for pos in positions:
        if int(pos.market_id) == market_id:
            sign = 1 if int(getattr(pos, "sign", 1)) >= 0 else -1
            total += sign * float(pos.position or 0)
    return total


async def _read_snapshot(
    account_api: Any, order_api: Any, token: str, settings: Any, spec: MarketSpec
) -> tuple[float, list[Any]]:
    """Return (signed BTC position on this market, active orders on this market)."""
    account = await account_api.account(
        by="index", value=str(settings.account_index), active_only=False
    )
    positions = list(getattr(account.accounts[0], "positions", None) or [])
    orders = await order_api.account_active_orders(
        authorization=token, account_index=settings.account_index, market_id=spec.market_id
    )
    return _signed_position_size(positions, spec.market_id), list(orders.orders or [])


async def _anchor_mid(order_api: Any, market_id: int) -> float:
    """One REST order-book read; mid = (best_bid + best_ask) / 2."""
    book = await order_api.order_book_orders(market_id, 1)
    return (float(book.bids[0].price) + float(book.asks[0].price)) / 2.0


async def _cancel_market_actives(
    signer: Any, order_api: Any, token: str, settings: Any, spec: MarketSpec
) -> int:
    active = await order_api.account_active_orders(
        authorization=token, account_index=settings.account_index, market_id=spec.market_id
    )
    cancelled = 0
    for order in list(getattr(active, "orders", None) or []):
        await signer.cancel_order(
            market_index=spec.market_id, order_index=int(order.order_index)
        )
        cancelled += 1
    return cancelled


def _intent_for(name: str, entry: float, size: float, now_ms: int) -> Any:
    from algo_trade_btc.live.types import OrderIntent

    return OrderIntent(
        side="LONG",
        entry_price=entry,
        stop_loss=entry * 0.99,
        take_profit=entry * 1.01,
        breakeven_trigger_price=entry,
        r_distance=entry * 0.01,
        max_hold_minutes=35,
        size_base=size,
        leverage=5,
        created_at_ms=now_ms,
    )


async def run_scenario(name: str) -> int:
    """Run one live Testnet scenario; returns the process exit code."""
    import asyncio

    import lighter
    import pandas as pd

    from algo_trade_btc.backtest.sample_check import (
        DEFAULT_EXPERIMENT_LOG,
        _next_trial_id,
        append_experiment_log,
    )
    from algo_trade_btc.execution.margin_guard import (
        enforce_isolated_leverage,
        load_margin_settings,
    )
    from algo_trade_btc.execution.market_specs import fetch_market_spec
    from algo_trade_btc.live.config import load_live_config
    from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter
    from algo_trade_btc.live.runner import build_testnet_broker
    from algo_trade_btc.live.signer import build_testnet_signer
    from algo_trade_btc.live.testnet_broker import ChaserExhausted, ChaserTimeout

    settings = load_margin_settings()
    spec = await fetch_market_spec(base_url=settings.base_url, symbol=settings.symbol)
    live_config = load_live_config()
    print(
        f"[smoke72:{name}] preflight market={spec.symbol} market_id={spec.market_id} "
        f"url={settings.base_url} (Testnet-only, enforced by the signer factory)"
    )
    verified = await enforce_isolated_leverage(settings)
    print(
        f"[smoke72:{name}] leverage read-back: {verified['leverage']}x "
        f"margin_mode={verified['margin_mode']}"
    )

    limiter = SlidingWindowRateLimiter(
        max_requests=live_config.rest_max_requests_per_min, window_seconds=60.0
    )
    configuration = lighter.Configuration(host=settings.base_url.rstrip("/"))
    async with lighter.ApiClient(configuration) as api_client:
        order_api = lighter.OrderApi(api_client)
        account_api = lighter.AccountApi(api_client)
        signer = build_testnet_signer(settings)
        try:
            outcome_code = await _run_scenario_inner(
                name, settings, spec, live_config, limiter, order_api, account_api, signer
            )
        finally:
            await signer.close()
        return outcome_code


async def _run_scenario_inner(
    name: str,
    settings: Any,
    spec: MarketSpec,
    live_config: Any,
    limiter: Any,
    order_api: Any,
    account_api: Any,
    signer: Any,
) -> int:
    recording = RecordingSigner(signer)
    token = _auth_token(recording)

        mid = await _anchor_mid(order_api, spec.market_id)
        size, actives = await _read_snapshot(account_api, order_api, token, settings, spec)
        if size != 0.0 or actives:
            print(
                f"[smoke72:{name}] account not flat (position={size}, "
                f"actives={len(actives)}); run 'sweep' first"
            )
            return 3

        entry = round(mid * (0.995 if name == "replace" else 0.99), spec.price_decimals)
        intent = _intent_for(
            name, entry, smallest_order_size(spec, entry), int(time.time() * 1000)
        )
        print(
            f"[smoke72:{name}] mid={mid} entry={entry} size={intent.size_base} "
            "(min lot; parked 0.5-1% below the mid)"
        )

        if name == "replace":
            # Mid walks above the entry every poll: forces replace decisions until
            # the budget exhausts. The cap binds, so later polls repeat the cap price.
            step_pct = live_config.chaser.max_slippage_pct
            values = [entry * (1 + step_pct * 1.2)] + [
                entry * f for f in (1.002, 1.004, 1.006, 1.008, 1.010, 1.012, 1.014)
            ]
            mid_fn, _state = ramping_mid(values)
        else:
            mid_fn = frozen_mid(entry)  # no drift: only the 30-min wall clock ends it

        broker = build_testnet_broker(
            settings=settings,
            market_spec=spec,
            live_config=live_config,
            rate_limiter=limiter,
            order_api=order_api,
            mid_price_fn=mid_fn,
            signer=recording,
        )

        print(
            f"[smoke72:{name}] chase started (timeout_minutes="
            f"{live_config.chaser.timeout_minutes})"
        )
        outcome = "filled"
        filled_index: int | None = None
        try:
            filled_index = await broker.submit_entry_chase(intent)
        except ChaserExhausted:
            outcome = "exhausted"
        except ChaserTimeout:
            outcome = "timed_out"
        print(
            f"[smoke72:{name}] outcome={outcome} filled_index={filled_index} "
            f"stats={broker.stats}"
        )

        # Safety net: close any accidental fill, cancel anything still open.
        position_size, _ = await _read_snapshot(account_api, order_api, token, settings, spec)
        if position_size > 0:
            print(f"[smoke72:{name}] entry FILLed ({position_size} BTC); flattening")
            await flatten_if_position(recording, spec, position_size, entry * 0.95)
            await asyncio.sleep(2.0)
        await _cancel_market_actives(
            recording, order_api, _auth_token(recording), settings, spec
        )
        final_size, final_actives = await _read_snapshot(
            account_api, order_api, token, settings, spec
        )

        client_ids = [c["client_order_index"] for c in _entry_creates(recording.calls)]
        exchange_orders: list[dict[str, Any]] = []
        if client_ids:
            orders_resp = await order_api.account_orders(
                authorization=_auth_token(recording),
                client_order_indexes=",".join(str(i) for i in client_ids[:20]),
                account_index=settings.account_index,
            )
            exchange_orders = [
                {
                    "order_index": int(o.order_index),
                    "client_order_index": int(o.client_order_index),
                    "type": str(o.type),
                    "time_in_force": str(o.time_in_force),
                    "status": str(o.status),
                }
                for o in (orders_resp.orders or [])
            ]

        if name == "replace":
            checks = check_replace(
                recording.calls,
                spec=spec,
                entry_price=entry,
                slippage_pct=live_config.chaser.max_slippage_pct,
                replaces=broker.stats["replaces"],
                exhausted=outcome == "exhausted",
            )
        else:
            checks = check_timeout(
                recording.calls,
                spec=spec,
                timeout_ms=int(live_config.chaser.timeout_minutes * 60_000),
                timed_out=outcome == "timed_out",
            )

        print(f"[smoke72:{name}] --- evidence ({len(recording.calls)} signer calls) ---")
        all_passed = _print_checks(checks)
        for order in exchange_orders:
            print(f"[smoke72:{name}] exchange order: {order}")

        passed = all_passed and final_size == 0.0 and not final_actives
        if final_size != 0.0 or final_actives:
            print(
                f"[smoke72:{name}] LEFTOVERS: position={final_size} "
                f"actives={len(final_actives)}"
            )
            passed = False
        print(f"[smoke72:{name}] result: {'PASS' if passed else 'FAIL'}")

        append_experiment_log(
            {
                "trial_id": _next_trial_id(DEFAULT_EXPERIMENT_LOG),
                "timestamp_utc": pd.Timestamp.now(tz="UTC").isoformat(),
                "split": f"live_testnet_smoke_72_{name}",
                "holdout_access_count": 0,
                "note": "Live Testnet broker smoke (scripted mid, min lot size); "
                "market-behaviour evidence is todo 7.6, not 7.2",
                "params": {
                    "scenario": name,
                    "symbol": spec.symbol,
                    "market_id": spec.market_id,
                    "entry_price": entry,
                    "size_base": intent.size_base,
                    "mid_anchor": mid,
                    "chaser": {
                        "max_slippage_pct": live_config.chaser.max_slippage_pct,
                        "max_replace_count": live_config.chaser.max_replace_count,
                        "replace_delay_s": live_config.chaser.replace_delay_s,
                        "timeout_minutes": live_config.chaser.timeout_minutes,
                    },
                },
                "diagnostics": {
                    "outcome": outcome,
                    "checks": [
                        {"name": n, "passed": ok, "detail": d} for n, ok, d in checks
                    ],
                    "broker_stats": dict(broker.stats),
                    "signer_calls": recording.calls,
                    "exchange_orders": exchange_orders,
                    "final_position": final_size,
                    "final_actives": len(final_actives),
                },
            }
        )
        return 0 if passed else 1


async def sweep() -> int:
    """Cancel every active order on the smoke market and flatten any position."""
    import asyncio

    import lighter

    from algo_trade_btc.execution.margin_guard import load_margin_settings
    from algo_trade_btc.execution.market_specs import fetch_market_spec
    from algo_trade_btc.live.signer import build_testnet_signer

    settings = load_margin_settings()
    spec = await fetch_market_spec(base_url=settings.base_url, symbol=settings.symbol)
    configuration = lighter.Configuration(host=settings.base_url.rstrip("/"))
    async with lighter.ApiClient(configuration) as api_client:
        order_api = lighter.OrderApi(api_client)
        account_api = lighter.AccountApi(api_client)
        signer = build_testnet_signer(settings)
        try:
            recording = RecordingSigner(signer)
            token = _auth_token(recording)

            mid = await _anchor_mid(order_api, spec.market_id)
            position_size, actives = await _read_snapshot(
                account_api, order_api, token, settings, spec
            )
            cancelled = await _cancel_market_actives(recording, order_api, token, settings, spec)
            if position_size != 0.0:
                await flatten_if_position(recording, spec, position_size, mid * 0.9)
                await asyncio.sleep(2.0)
            final_size, final_actives = await _read_snapshot(
                account_api, order_api, token, settings, spec
            )
            print(
                f"[smoke72:sweep] cancelled={cancelled} flattened={position_size != 0.0} "
                f"final: position={final_size} actives={len(final_actives)}"
            )
            return 0 if final_size == 0.0 and not final_actives else 4
        finally:
            await signer.close()


def main() -> None:
    """CLI entry: replace | timeout | sweep."""
    import asyncio
    import sys

    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in {"replace", "timeout", "sweep"}:
        print("usage: python -m algo_trade_btc.live.smoke_72 replace|timeout|sweep")
        sys.exit(2)
    try:
        code = asyncio.run(sweep() if command == "sweep" else run_scenario(command))
    except ValueError as exc:  # missing .env credentials, bad config
        print(f"smoke72 setup refused: {exc}")
        code = 2
    except Exception as exc:  # noqa: BLE001 - infra failures are reported, never hidden
        print(f"smoke72 infra error: {type(exc).__name__}: {exc}")
        code = 2
    sys.exit(code)


if __name__ == "__main__":
    main()


