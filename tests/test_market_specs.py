"""Offline unit tests for dynamic Lighter market metadata loading (todo 1.3)."""

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from algo_trade_btc.execution.market_specs import select_perp_market_spec


def _entry(
    symbol: str,
    market_id: int,
    *,
    market_type: str = "perp",
    status: str = "active",
    price_decimals: int = 1,
    size_decimals: int = 5,
    min_base_amount: str = "0.0001",
    min_quote_amount: str = "10",
) -> SimpleNamespace:
    return SimpleNamespace(
        symbol=symbol,
        market_id=market_id,
        market_type=market_type,
        status=status,
        price_decimals=price_decimals,
        size_decimals=size_decimals,
        min_base_amount=min_base_amount,
        min_quote_amount=min_quote_amount,
    )


def test_select_perp_market_spec_returns_active_perp() -> None:
    details = SimpleNamespace(
        order_book_details=[
            _entry("ETH", 0, price_decimals=2, size_decimals=4),
            _entry("BTC", 1, price_decimals=1, size_decimals=5),
        ]
    )

    spec = select_perp_market_spec(details, "btc")

    assert spec.symbol == "BTC"
    assert spec.market_id == 1
    assert spec.price_decimals == 1
    assert spec.size_decimals == 5
    assert spec.price_step == Decimal("0.1")
    assert spec.amount_step == Decimal("0.00001")
    assert spec.min_base_amount == Decimal("0.0001")
    assert spec.min_quote_amount == Decimal("10")


def test_select_perp_market_spec_ignores_spot_and_inactive() -> None:
    details = SimpleNamespace(
        order_book_details=[
            _entry("BTC", 99, market_type="spot", status="active"),
            _entry("BTC", 98, market_type="perp", status="inactive"),
            _entry("BTC", 1, market_type="perp", status="active"),
        ]
    )

    spec = select_perp_market_spec(details, "BTC")

    assert spec.market_id == 1
    assert spec.market_type == "perp"
    assert spec.status == "active"


def test_select_perp_market_spec_raises_when_missing() -> None:
    details = SimpleNamespace(order_book_details=[_entry("ETH", 0)])

    with pytest.raises(ValueError, match="BTC"):
        select_perp_market_spec(details, "BTC")


def test_select_perp_market_spec_raises_when_ambiguous() -> None:
    details = SimpleNamespace(
        order_book_details=[
            _entry("BTC", 1),
            _entry("BTC", 2),
        ]
    )

    with pytest.raises(ValueError, match="Ambiguous"):
        select_perp_market_spec(details, "BTC")


def test_no_hardcoded_market_constants() -> None:
    import ast

    source = (
        Path(__file__).resolve().parent.parent
        / "src"
        / "algo_trade_btc"
        / "execution"
        / "market_specs.py"
    ).read_text(encoding="utf-8")

    tree = ast.parse(source)
    watched_names = {"market_id", "price_decimals", "size_decimals"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in watched_names:
                    raise AssertionError(f"Hardcoded value assigned to {target.id}")
        if isinstance(node, ast.Constant) and node.value in (0.1, 0.00001, "0.1", "0.00001"):
            raise AssertionError(f"Hardcoded step literal found: {node.value!r}")
