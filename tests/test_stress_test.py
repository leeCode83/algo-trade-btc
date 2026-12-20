"""Offline unit tests for todo 6.5 pessimistic 2x slippage stress test."""

from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.stress_test import (
    build_pessimistic_cost_model,
    evaluate_stress_gate,
)


def test_build_pessimistic_cost_model_applies_10_bps_to_all_sides() -> None:
    base = load_cost_model()
    stress = build_pessimistic_cost_model(base)
    assert stress.slippage_bps_per_side == 10.0
    assert stress.effective_entry_slippage_bps == 10.0
    assert stress.effective_exit_slippage_bps == 10.0
    assert stress.effective_tp_slippage_bps == 10.0
    assert stress.risk_per_trade_pct == base.risk_per_trade_pct


def test_evaluate_stress_gate_enforces_expectancy_and_pf() -> None:
    assert evaluate_stress_gate(expectancy_r=0.05, profit_factor=1.10)["passed"] is True
    assert evaluate_stress_gate(expectancy_r=0.0, profit_factor=1.10)["passed"] is False
    assert evaluate_stress_gate(expectancy_r=0.05, profit_factor=1.04)["passed"] is False
