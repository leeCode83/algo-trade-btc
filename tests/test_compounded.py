"""Offline unit tests for compounded equity simulation and MC2000 (todo-optimasi 1.2)."""

import pytest

from algo_trade_btc.backtest.compounded import (
    format_compounded_report,
    simulate_compounded_equity,
)
from algo_trade_btc.backtest.monte_carlo import run_compounded_monte_carlo
from algo_trade_btc.risk.throttle import DrawdownThrottleConfig


def test_compounded_simulation_is_100_pct_deterministic_with_zero_usdc_diff() -> None:
    net_rs = [1.0, -1.0, 1.0, 1.0, -0.8, 1.0, -1.0, 1.0, 1.0, 0.5] * 20
    rep_1 = simulate_compounded_equity(
        net_rs, initial_capital=100.0, risk_per_trade_pct=0.03, years=4.94, reserve_ratio=0.40
    )
    rep_2 = simulate_compounded_equity(
        net_rs, initial_capital=100.0, risk_per_trade_pct=0.03, years=4.94, reserve_ratio=0.40
    )
    assert rep_1 == rep_2
    assert abs(rep_1.final_total_equity - rep_2.final_total_equity) == 0.0
    assert rep_1.final_reserve_capital > 0.0
    assert "COMPOUNDED EQUITY REPORT" in format_compounded_report(rep_1)


def test_compounded_simulation_enforces_hwm_ratchet_and_30_pct_throttle_stop() -> None:
    # 5 shocks of -3.5R step down through 1.00x -> 0.75x -> 0.50x and cross 30% DD,
    # triggering the 0.00x hard stop so the remaining winning trades are blocked.
    shocks = [-3.5, -3.5, -3.5, -3.5, -3.5, 1.0, 1.0]
    rep = simulate_compounded_equity(
        shocks,
        initial_capital=100.0,
        risk_per_trade_pct=0.03,
        reserve_ratio=0.40,
        throttle_config=DrawdownThrottleConfig(0.10, 1.00, 0.20, 0.75, 0.30, 0.50),
    )
    assert rep.stopped_by_throttle is True
    assert rep.executed_trades == 5
    assert rep.max_drawdown_pct >= 30.0


def test_compounded_monte_carlo_2000_passes_dd95_and_50_pct_ruin_targets() -> None:
    # Synthetic stream matching Research baseline (~58% WR, +0.123R expectancy, 401 trades).
    net_rs = ([0.81] * 232 + [-0.82] * 169)
    res = run_compounded_monte_carlo(
        net_rs,
        risk_per_trade_pct=0.03,
        initial_capital=100.0,
        reserve_ratio=0.40,
        iterations=2000,
        seed=42,
    )
    assert res["iterations"] == 2000
    assert res["dd95_pct"] <= 35.0
    assert res["prob_dd_ge_50_pct"] <= 0.5
    assert res["passed"] is True
    assert res["median_final_equity"] > 100.0


def test_compounded_monte_carlo_rejects_fewer_than_1000_iterations() -> None:
    with pytest.raises(ValueError, match="1000"):
        run_compounded_monte_carlo([1.0, -1.0], risk_per_trade_pct=0.03, iterations=500)
