"""Offline unit tests for the todo 7.2 Testnet smoke scenario helpers."""

import asyncio
from decimal import Decimal

from algo_trade_btc.execution.market_specs import MarketSpec
from algo_trade_btc.live import smoke_72
from algo_trade_btc.live.smoke_72 import (
    RecordingSigner,
    check_replace,
    check_timeout,
    frozen_mid,
    ramping_mid,
    smallest_order_size,
)


def make_spec() -> MarketSpec:
    return MarketSpec(
        symbol="BTC-PERP",
        market_id=4,
        price_decimals=1,
        size_decimals=3,
        price_step=Decimal("0.1"),
        amount_step=Decimal("0.001"),
        min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("10"),
        market_type="perp",
        status="active",
    )


class InnerSigner:
    """Minimal real-signer shape the recorder delegates to."""

    def __init__(self) -> None:
        self.create_kwargs: list[dict] = []
        self.cancel_kwargs: list[dict] = []
        self.market_kwargs: list[dict] = []

    async def create_order(self, **kwargs):
        self.create_kwargs.append(dict(kwargs))
        return "create-result"

    async def cancel_order(self, **kwargs):
        self.cancel_kwargs.append(dict(kwargs))
        return "cancel-result"

    async def create_market_order(self, **kwargs):
        self.market_kwargs.append(dict(kwargs))
        return "market-result"

    def create_auth_token_with_expiry(self, **kwargs):
        return "auth-token"


def test_recording_signer_records_and_delegates_create_cancel_and_token():
    inner = InnerSigner()
    recorder = RecordingSigner(inner)

    create_result = asyncio.run(
        recorder.create_order(
            market_index=4,
            client_order_index=7,
            base_amount=1,
            price=999_500,
            is_ask=False,
            order_type=0,
            time_in_force=2,
            reduce_only=False,
            trigger_price=0,
        )
    )
    cancel_result = asyncio.run(recorder.cancel_order(market_index=4, order_index=9001))
    market_result = asyncio.run(
        recorder.create_market_order(
            market_index=4,
            client_order_index=8,
            base_amount=1,
            avg_execution_price=900_000,
            is_ask=True,
            reduce_only=True,
        )
    )

    assert (create_result, cancel_result, market_result) == (
        "create-result",
        "cancel-result",
        "market-result",
    )
    assert inner.create_kwargs and inner.cancel_kwargs and inner.market_kwargs
    assert recorder.calls[0]["op"] == "create"
    assert recorder.calls[0]["order_type"] == 0
    assert recorder.calls[0]["time_in_force"] == 2
    assert recorder.calls[0]["price_int"] == 999_500
    assert recorder.calls[0]["reduce_only"] is False
    assert recorder.calls[0]["client_order_index"] == 7
    assert recorder.calls[1]["op"] == "cancel"
    assert recorder.calls[1]["order_index"] == 9001
    assert recorder.calls[2]["op"] == "create"
    assert recorder.calls[2]["order_type"] == 1  # market
    assert recorder.calls[2]["reduce_only"] is True
    assert recorder.create_auth_token_with_expiry() == "auth-token"


def test_ramping_mid_returns_values_in_order_then_repeats_the_last():
    mid_fn, state = ramping_mid([10.0, 20.0, 30.0])

    values = asyncio.run(_gather(mid_fn, 5))

    assert values == [10.0, 20.0, 30.0, 30.0, 30.0]
    assert state["n"] == 5


def test_frozen_mid_always_returns_the_same_price():
    mid_fn = frozen_mid(99_500.0)

    assert asyncio.run(_gather(mid_fn, 3)) == [99_500.0] * 3


async def _gather(fn, count):
    return [await fn() for _ in range(count)]


def test_smallest_order_size_meets_min_quote_at_low_prices():
    spec = make_spec()

    # min_quote/price (0.002) needs 2 lots; +1 headroom lot -> 3.
    assert smallest_order_size(spec, 5_000.0) == 0.003


def test_smallest_order_size_rounds_up_to_the_lot_step():
    spec = make_spec()

    # 10 / 3333 = 0.0030003 base needs 4 lots; +1 headroom lot -> 0.005.
    assert smallest_order_size(spec, 3_333.0) == 0.005


def test_smallest_order_size_uses_min_base_when_it_is_larger():
    spec = make_spec()

    # At high prices the quote minimum shrinks below min_base_amount
    # (1 lot); +1 headroom lot -> 0.002.
    assert smallest_order_size(spec, 100_000.0) == 0.002


# --------------------------------------------------------------- check_replace

ENTRY = 100_000.0


def _replace_calls() -> list[dict]:
    return [
        {"t_ms": 0, "op": "create", "order_type": 0, "time_in_force": 2,
         "price_int": 999_500, "reduce_only": False, "client_order_index": 1},
        {"t_ms": 5000, "op": "cancel", "order_index": 9001},
        {"t_ms": 5001, "op": "create", "order_type": 0, "time_in_force": 2,
         "price_int": 1_000_500, "reduce_only": False, "client_order_index": 2},
        {"t_ms": 10001, "op": "cancel", "order_index": 9002},
        {"t_ms": 10002, "op": "create", "order_type": 0, "time_in_force": 2,
         "price_int": 1_000_500, "reduce_only": False, "client_order_index": 3},
        {"t_ms": 15001, "op": "cancel", "order_index": 9003},
    ]


def _failed(checks) -> dict:
    return {name: detail for name, ok, detail in checks if not ok}


def _run_check_replace(calls: list[dict], **overrides):
    kwargs = dict(
        spec=make_spec(),
        entry_price=ENTRY,
        slippage_pct=0.0005,
        replaces=5,
        exhausted=True,
    )
    kwargs.update(overrides)
    return check_replace(calls, **kwargs)


def test_check_replace_passes_a_clean_bounded_chase():
    checks = _run_check_replace(_replace_calls())

    assert _failed(checks) == {}
    assert {name for name, _, _ in checks} == {
        "entry_orders_all_limit_post_only",
        "entry_prices_within_slippage_cap",
        "replace_budget_respected",
        "chaser_exhausted_as_expected",
        "replace_gap_at_least_5s",
        "every_replace_preceded_by_cancel",
        "no_entry_order_left_open",
    }


def test_check_replace_flags_a_market_entry_order():
    calls = _replace_calls()
    calls[0] = {**calls[0], "order_type": 1, "time_in_force": 0}

    assert "entry_orders_all_limit_post_only" in _failed(_run_check_replace(calls))


def test_check_replace_flags_gap_shorter_than_5s():
    calls = _replace_calls()
    calls[2] = {**calls[2], "t_ms": 4002}

    assert "replace_gap_at_least_5s" in _failed(_run_check_replace(calls))


def test_check_replace_flags_replace_without_preceding_cancel():
    calls = _replace_calls()
    del calls[1]  # the cancel that should precede the second create

    assert "every_replace_preceded_by_cancel" in _failed(_run_check_replace(calls))


def test_check_replace_flags_price_beyond_the_slippage_cap():
    calls = _replace_calls()
    calls[2] = {**calls[2], "price_int": 1_001_000}  # > 100_050 * 10^1

    assert "entry_prices_within_slippage_cap" in _failed(_run_check_replace(calls))


def test_check_replace_flags_budget_overshoot():
    checks = _run_check_replace(_replace_calls(), replaces=6)

    assert "replace_budget_respected" in _failed(checks)


def test_check_replace_flags_missing_final_cancel():
    calls = _replace_calls()[:-1]  # the last live order was never cancelled

    assert "no_entry_order_left_open" in _failed(_run_check_replace(calls))


# --------------------------------------------------------------- check_timeout


def _timeout_calls() -> list[dict]:
    return [
        {"t_ms": 0, "op": "create", "order_type": 0, "time_in_force": 2,
         "price_int": 990_000, "reduce_only": False, "client_order_index": 1},
        {"t_ms": 1_800_200, "op": "cancel", "order_index": 9001},
    ]


def _run_check_timeout(calls: list[dict], **overrides):
    kwargs = dict(spec=make_spec(), timeout_ms=1_800_000, timed_out=True)
    kwargs.update(overrides)
    return check_timeout(calls, **kwargs)


def test_check_timeout_passes_a_clean_deadline_cancel():
    assert _failed(_run_check_timeout(_timeout_calls())) == {}


def test_check_timeout_flags_cancel_outside_the_window():
    calls = _timeout_calls()
    calls[1] = {**calls[1], "t_ms": 1_790_000}  # cancelled 10s early: not the deadline

    assert "cancel_lands_in_timeout_window" in _failed(_run_check_timeout(calls))


def test_check_timeout_flags_extra_entry_creates():
    calls = _timeout_calls() + [
        {"t_ms": 1_800_300, "op": "create", "order_type": 0, "time_in_force": 2,
         "price_int": 990_000, "reduce_only": False, "client_order_index": 2},
    ]

    failed = _failed(_run_check_timeout(calls))
    assert "single_entry_order" in failed
    assert "no_entry_order_left_open" in failed


def test_check_timeout_flags_missing_timeout_exception():
    checks = _run_check_timeout(_timeout_calls(), timed_out=False)

    assert "chaser_timed_out_as_expected" in _failed(checks)


# -------------------------------------------------------- flatten_if_position


def test_flatten_sends_one_reduce_only_market_order_selling_the_position():
    inner = InnerSigner()
    recorder = RecordingSigner(inner)
    spec = make_spec()

    sent = asyncio.run(smoke_72.flatten_if_position(recorder, spec, 0.002, 99_000.0))

    assert sent is True
    assert len(inner.market_kwargs) == 1
    call = inner.market_kwargs[0]
    assert call["market_index"] == spec.market_id
    assert call["is_ask"] is True  # LONG position exits by selling
    assert call["reduce_only"] is True
    assert call["base_amount"] == 2  # scale_size(0.002, spec)
    assert call["avg_execution_price"] == 990_000  # worst-case market bound
    assert recorder.calls[-1]["order_type"] == 1


def test_flatten_is_skipped_when_the_account_is_already_flat():
    inner = InnerSigner()
    recorder = RecordingSigner(inner)
    spec = make_spec()

    sent = asyncio.run(smoke_72.flatten_if_position(recorder, spec, 0.0, 99_000.0))

    assert sent is False
    assert inner.market_kwargs == []
    assert recorder.calls == []


def test_smallest_order_size_survives_the_broker_notional_round_trip():
    from algo_trade_btc.execution.scaling import validate_min_order_constraints

    spec = MarketSpec(
        symbol="BTC-PERP",
        market_id=4096,
        price_decimals=1,
        size_decimals=5,
        price_step=Decimal("0.1"),
        amount_step=Decimal("0.00001"),
        min_base_amount=Decimal("0.0001"),
        min_quote_amount=Decimal("10"),
        market_type="perp",
        status="active",
    )
    price = 47_405.2  # live Testnet anchor from the first replace attempt

    size = smallest_order_size(spec, price)

    # The broker re-derives notional via float product then Decimal division with
    # ROUND_DOWN; the chosen lot count must survive that exact round trip.
    validate_min_order_constraints(size * price, price, spec)
