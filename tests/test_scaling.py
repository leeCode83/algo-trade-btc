"""Offline unit tests for exact integer price/size scaling (todo 1.4)."""

from decimal import ROUND_DOWN, ROUND_UP, Decimal

import pytest

from algo_trade_btc.execution.market_specs import MarketSpec
from algo_trade_btc.execution.scaling import (
    scale_price,
    scale_size,
    unscale_price,
    unscale_size,
    validate_min_order_constraints,
)

BTC_SPEC = MarketSpec(
    symbol="BTC",
    market_id=4096,
    price_decimals=1,
    size_decimals=5,
    price_step=Decimal("0.1"),
    amount_step=Decimal("0.00001"),
    min_base_amount=Decimal("0.00020"),
    min_quote_amount=Decimal("10.000000"),
    market_type="perp",
    status="active",
)

ETH_SPEC = MarketSpec(
    symbol="ETH",
    market_id=0,
    price_decimals=2,
    size_decimals=4,
    price_step=Decimal("0.01"),
    amount_step=Decimal("0.0001"),
    min_base_amount=Decimal("0.0010"),
    min_quote_amount=Decimal("10.000000"),
    market_type="perp",
    status="active",
)


def test_scale_price_exact_btc() -> None:
    assert scale_price("95432.1", BTC_SPEC) == 954321
    assert scale_price(Decimal("95432.0"), BTC_SPEC) == 954320


def test_scale_price_rounds_half_up() -> None:
    assert scale_price("95432.15", BTC_SPEC) == 954322
    assert scale_price("95432.14", BTC_SPEC) == 954321


def test_scale_price_handles_float_precision_trap() -> None:
    assert scale_price(90000.3, BTC_SPEC) == 900003
    assert scale_price(0.1 + 0.2, ETH_SPEC) == 30


def test_scale_price_supports_custom_rounding() -> None:
    assert scale_price("95432.19", BTC_SPEC, rounding=ROUND_DOWN) == 954321
    assert scale_price("95432.11", BTC_SPEC, rounding=ROUND_UP) == 954322


def test_scale_price_works_with_different_decimals() -> None:
    assert scale_price("3210.45", ETH_SPEC) == 321045


def test_scale_size_exact_btc() -> None:
    assert scale_size("0.01234", BTC_SPEC) == 1234


def test_scale_size_rounds_down_for_risk_safety() -> None:
    assert scale_size("0.001239", BTC_SPEC) == 123


def test_scale_size_handles_float_precision_trap() -> None:
    assert scale_size(0.00029, BTC_SPEC) == 29


def test_scale_size_rejects_below_min_base_amount() -> None:
    with pytest.raises(ValueError, match="min_base_amount"):
        scale_size("0.00019", BTC_SPEC)


def test_scale_size_allows_below_min_when_disabled() -> None:
    assert scale_size("0.00019", BTC_SPEC, enforce_min=False) == 19


def test_unscale_round_trip_exact() -> None:
    raw_price = Decimal("95432.1")
    raw_size = Decimal("0.01234")
    assert unscale_price(scale_price(raw_price, BTC_SPEC), BTC_SPEC) == raw_price
    assert unscale_size(scale_size(raw_size, BTC_SPEC), BTC_SPEC) == raw_size


@pytest.mark.parametrize(
    "bad_value",
    [0, -1, "-0.5", float("nan"), float("inf"), float("-inf"), True, False, "abc"],
)
def test_rejects_invalid_inputs(bad_value: object) -> None:
    with pytest.raises(ValueError):
        scale_price(bad_value, BTC_SPEC)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        scale_size(bad_value, BTC_SPEC)  # type: ignore[arg-type]


def test_validate_min_order_constraints_checks_rounded_base_and_quote() -> None:
    spec_10 = MarketSpec(
        symbol="BTC",
        market_id=1,
        price_decimals=1,
        size_decimals=5,
        price_step=Decimal("0.1"),
        amount_step=Decimal("0.00001"),
        min_base_amount=Decimal("0.0001"),
        min_quote_amount=Decimal("10"),
        market_type="perp",
        status="active",
    )
    # 15.0 USDC at 100,000 -> 0.00015 BTC (15 lots), notional 15.0 >= 10 -> PASS
    scaled, notional = validate_min_order_constraints(15.0, 100_000.0, spec_10)
    assert scaled == 15
    assert notional == Decimal("15.00000")

    # 10.5 USDC at 100,000 -> raw 0.000105 -> ROUND_DOWN 0.00010 BTC = 10.0 USDC -> PASS
    scaled_edge, notional_edge = validate_min_order_constraints(10.5, 100_000.0, spec_10)
    assert scaled_edge == 10
    assert notional_edge == Decimal("10.00000")

    # 9.99 USDC at 50,000 -> 0.00019 BTC (>= 0.0001 BTC) BUT notional 9.50 < 10 USDC -> FAIL
    with pytest.raises(ValueError, match="min_quote_amount"):
        validate_min_order_constraints(9.99, 50_000.0, spec_10)

    # 11.0 USDC at 120,000 -> raw 0.0000916 -> ROUND_DOWN 0.00009 < 0.0001 BTC -> FAIL
    with pytest.raises(ValueError, match="min_base_amount"):
        validate_min_order_constraints(11.0, 120_000.0, spec_10)
