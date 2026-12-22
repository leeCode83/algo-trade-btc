"""Offline unit tests for the five position guardrails (todo 7.4)."""

import pytest

from algo_trade_btc.live.config import GuardrailConfig
from algo_trade_btc.live.guardrails import (
    check_funding_bleed,
    check_liq_proximity,
    check_margin_usage,
    check_no_tpsl,
    check_stale_order,
    evaluate_position_guardrails,
)

CONFIG = GuardrailConfig()


class TestLiqProximity:
    def test_far_distance_returns_none(self):
        action = check_liq_proximity(
            mark_price=100_000.0, liquidation_price=80_000.0, config=CONFIG
        )
        assert action is None

    def test_warn_reduce_close_ladder(self):
        liq = 80_000.0
        warn = check_liq_proximity(mark_price=88_000.0, liquidation_price=liq, config=CONFIG)
        assert warn is not None and warn.severity == "warn"

        reduce = check_liq_proximity(mark_price=84_000.0, liquidation_price=liq, config=CONFIG)
        assert reduce is not None and reduce.severity == "reduce"

        close = check_liq_proximity(mark_price=81_500.0, liquidation_price=liq, config=CONFIG)
        assert close is not None and close.severity == "close"

    def test_invalid_prices_rejected(self):
        with pytest.raises(ValueError, match="> 0"):
            check_liq_proximity(mark_price=0.0, liquidation_price=80_000.0, config=CONFIG)


def test_no_tpsl_requires_max_window_before_action():
    assert check_no_tpsl(missing_since_ms=None, now_ms=1_000, config=CONFIG) is None
    assert (
        check_no_tpsl(missing_since_ms=0, now_ms=290_000, config=CONFIG) is None
    )  # 290s < 300s
    action = check_no_tpsl(missing_since_ms=0, now_ms=310_000, config=CONFIG)
    assert action is not None and action.severity == "reprotect"
    with pytest.raises(ValueError, match="before missing_since_ms"):
        check_no_tpsl(missing_since_ms=1_000, now_ms=500, config=CONFIG)


def test_margin_usage_blocks_above_ceiling_only():
    assert check_margin_usage(
        margin_used_usdc=79.0, equity_usdc=100.0, config=CONFIG
    ) is None
    action = check_margin_usage(margin_used_usdc=85.0, equity_usdc=100.0, config=CONFIG)
    assert action is not None and action.severity == "block"
    with pytest.raises(ValueError, match="equity_usdc"):
        check_margin_usage(margin_used_usdc=1.0, equity_usdc=0.0, config=CONFIG)


def test_funding_bleed_trims_above_33pct_of_1r():
    r = 3.0  # USDC
    assert check_funding_bleed(
        projected_funding_1h_usdc=0.9, r_usdc=r, config=CONFIG
    ) is None  # 30% of 1R
    action = check_funding_bleed(projected_funding_1h_usdc=1.1, r_usdc=r, config=CONFIG)
    assert action is not None and action.severity == "reduce"


def test_stale_order_cancels_on_distance_or_age():
    mid = 100_000.0
    fresh = check_stale_order(
        order_price=100_200.0,
        mid_price=mid,
        created_at_ms=0,
        now_ms=3_600_000,
        config=CONFIG,
    )
    assert fresh is None  # 0.2% away, 1h old

    far = check_stale_order(
        order_price=103_100.0, mid_price=mid, created_at_ms=0, now_ms=3_600_000, config=CONFIG
    )
    assert far is not None and far.severity == "cancel"  # 3.1% from mid

    old = check_stale_order(
        order_price=100_100.0,
        mid_price=mid,
        created_at_ms=0,
        now_ms=13 * 3_600_000,
        config=CONFIG,
    )
    assert old is not None and old.severity == "cancel"  # > 12h


def test_evaluate_position_guardrails_orders_by_escalation():
    actions = evaluate_position_guardrails(
        liquidation_price=80_000.0,
        sl_missing_since_ms=0,
        margin_used_usdc=90.0,
        equity_usdc=100.0,
        projected_funding_1h_usdc=1.5,
        r_usdc=3.0,
        now_ms=400_000,
        config=CONFIG,
        mark_price=81_500.0,  # 1.84% from liquidation -> close severity
    )
    severities = [action.severity for action in actions]
    # close-level liq proximity must outrank everything; warn would come last.
    assert severities[0] == "close"
    assert "reprotect" in severities
    assert "block" in severities
    assert "reduce" in severities
