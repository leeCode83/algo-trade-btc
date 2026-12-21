"""Boundary unit tests covering all Group 4 risk rules (todo 4.6, 15+ scenarios)."""

import pandas as pd
import pytest

from algo_trade_btc.risk import (
    DailyRiskState,
    HwmRatchetState,
    apply_hwm_ratchet,
    calculate_position_size_usd,
    compute_drawdown_pct,
    drawdown_risk_multiplier,
    evaluate_daily_trade_permission,
    record_trade_outcome,
    validate_order_risk_limits,
)


def _ts(hour: int) -> pd.Timestamp:
    return pd.Timestamp("2022-01-01", tz="UTC") + pd.Timedelta(hours=hour)


def test_1r_sizing_up_to_3_pct_stays_within_cap() -> None:
    size_half = calculate_position_size_usd(
        equity_usd=1000.0, risk_fraction=0.005, sl_distance_pct=0.02
    )
    assert size_half == pytest.approx(250.0)
    assert (size_half * 0.02) / 1000.0 <= 0.03

    size_three_pct = calculate_position_size_usd(
        equity_usd=100.0, risk_fraction=0.03, sl_distance_pct=0.02
    )
    assert size_three_pct == pytest.approx(150.0)
    assert (size_three_pct * 0.02) / 100.0 == pytest.approx(0.03)


def test_1r_sizing_rejects_above_3_pct_or_custom_cap() -> None:
    with pytest.raises(ValueError, match="safe bounds"):
        calculate_position_size_usd(
            equity_usd=100.0, risk_fraction=0.031, sl_distance_pct=0.02
        )
    with pytest.raises(ValueError, match="safe bounds"):
        calculate_position_size_usd(
            equity_usd=100.0, risk_fraction=0.021, sl_distance_pct=0.02, max_risk_fraction=0.02
        )


def test_order_limits_accept_valid_isolated_long_and_short() -> None:
    validate_order_risk_limits(
        side="LONG",
        margin_mode=1,
        leverage=3.0,
        position_margin_usd=250.0,
        free_balance_usd=1000.0,
        entry_price=100.0,
        stop_loss_price=98.0,
        liquidation_price=96.0,  # exactly 2.0x buffer
    )
    validate_order_risk_limits(
        side="SHORT",
        margin_mode=1,
        leverage=5.0,
        position_margin_usd=500.0,
        free_balance_usd=1000.0,
        entry_price=100.0,
        stop_loss_price=102.0,
        liquidation_price=106.0,  # 3.0x buffer
    )


def test_order_limits_reject_cross_margin() -> None:
    with pytest.raises(ValueError, match="Isolated"):
        validate_order_risk_limits(
            side="LONG",
            margin_mode=0,
            leverage=2.0,
            position_margin_usd=100.0,
            free_balance_usd=1000.0,
            entry_price=100.0,
            stop_loss_price=98.0,
            liquidation_price=90.0,
        )


def test_order_limits_reject_long_over_3x() -> None:
    with pytest.raises(ValueError, match="LONG leverage"):
        validate_order_risk_limits(
            side="LONG",
            margin_mode=1,
            leverage=3.1,
            position_margin_usd=100.0,
            free_balance_usd=1000.0,
            entry_price=100.0,
            stop_loss_price=98.0,
            liquidation_price=90.0,
        )


def test_order_limits_reject_short_over_5x() -> None:
    with pytest.raises(ValueError, match="SHORT leverage"):
        validate_order_risk_limits(
            side="SHORT",
            margin_mode=1,
            leverage=5.1,
            position_margin_usd=100.0,
            free_balance_usd=1000.0,
            entry_price=100.0,
            stop_loss_price=102.0,
            liquidation_price=110.0,
        )


def test_order_limits_reject_margin_share_over_50_pct() -> None:
    with pytest.raises(ValueError, match="50.0%"):
        validate_order_risk_limits(
            side="LONG",
            margin_mode=1,
            leverage=2.0,
            position_margin_usd=501.0,
            free_balance_usd=1000.0,
            entry_price=100.0,
            stop_loss_price=98.0,
            liquidation_price=90.0,
        )


def test_order_limits_reject_liquidation_buffer_below_2x() -> None:
    with pytest.raises(ValueError, match="Liquidation buffer"):
        validate_order_risk_limits(
            side="LONG",
            margin_mode=1,
            leverage=2.0,
            position_margin_usd=100.0,
            free_balance_usd=1000.0,
            entry_price=100.0,
            stop_loss_price=98.0,  # SL distance = 2.0
            liquidation_price=96.2,  # Liq distance = 3.8 (< 4.0 = 1.9x)
        )


def test_daily_guard_enforces_user_override_5_trades_per_24h() -> None:
    state = DailyRiskState()
    for i in range(5):
        allowed, _ = evaluate_daily_trade_permission(state, _ts(i))
        assert allowed is True
        record_trade_outcome(state, _ts(i), 0.005)

    allowed_6th, reason = evaluate_daily_trade_permission(state, _ts(6))
    assert allowed_6th is False
    assert "5/5" in reason


def test_daily_guard_allows_single_3_pct_sl_and_pauses_24h_after_6_pct_loss() -> None:
    state = DailyRiskState()
    # One full 3.0% Stop-Loss (even with minor slippage) must NOT trigger 24h cooldown.
    record_trade_outcome(state, _ts(0), -0.031)
    allowed_after_one, _ = evaluate_daily_trade_permission(state, _ts(1))
    assert allowed_after_one is True

    # A second Stop-Loss reaching <= -6.0% within 24h triggers the 24h cooldown.
    record_trade_outcome(state, _ts(2), -0.029)
    allowed_during, reason = evaluate_daily_trade_permission(state, _ts(12))
    assert allowed_during is False
    assert "Cooldown" in reason

    allowed_after, _ = evaluate_daily_trade_permission(state, _ts(27))
    assert allowed_after is True


def test_daily_guard_respects_custom_3_pct_limit() -> None:
    state = DailyRiskState()
    record_trade_outcome(state, _ts(0), -0.031, max_daily_loss_pct=0.03)
    allowed_during, reason = evaluate_daily_trade_permission(
        state, _ts(12), max_daily_loss_pct=0.03
    )
    assert allowed_during is False
    assert "Cooldown" in reason


def test_daily_guard_pauses_6h_after_4_consecutive_losses() -> None:
    state = DailyRiskState()
    for i in range(4):
        record_trade_outcome(state, _ts(i), -0.005)

    allowed_during, reason = evaluate_daily_trade_permission(state, _ts(6))
    assert allowed_during is False
    assert "Cooldown" in reason

    allowed_after, _ = evaluate_daily_trade_permission(state, _ts(9))
    assert allowed_after is True


def test_hwm_ratchet_zero_skim_below_hwm() -> None:
    initial = HwmRatchetState(hwm_equity=1200.0, working_capital=1120.0, reserve_capital=80.0)
    updated = apply_hwm_ratchet(initial, 1150.0, reserve_ratio=0.4)
    assert updated == initial


def test_hwm_ratchet_skims_40_pct_above_new_hwm() -> None:
    initial = HwmRatchetState(hwm_equity=1000.0, working_capital=1000.0, reserve_capital=0.0)
    updated = apply_hwm_ratchet(initial, 1200.0, reserve_ratio=0.4)
    assert updated.hwm_equity == pytest.approx(1200.0)
    assert updated.reserve_capital == pytest.approx(80.0)
    assert updated.working_capital == pytest.approx(1120.0)


@pytest.mark.parametrize(
    ("dd", "expected_mult"),
    [
        (0.0, 1.00),
        (0.0499, 1.00),
        (0.05, 0.75),
        (0.0999, 0.75),
        (0.10, 0.50),
        (0.1499, 0.50),
        (0.15, 0.00),
        (0.151, 0.00),
    ],
)
def test_drawdown_throttle_steps_and_hard_stop_at_15_1_pct(
    dd: float, expected_mult: float
) -> None:
    assert drawdown_risk_multiplier(dd) == expected_mult


def test_compute_drawdown_pct_15_1_stops_new_trades() -> None:
    dd = compute_drawdown_pct(current_equity=849.0, hwm_equity=1000.0)
    assert dd == pytest.approx(0.151)
    assert drawdown_risk_multiplier(dd) == 0.0
