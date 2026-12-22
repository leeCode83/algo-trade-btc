"""Offline unit tests for Purged Walk-Forward (6.2) and Monte Carlo (6.3)."""

import pandas as pd
import pytest

from algo_trade_btc.backtest.metrics import TradeRecord
from algo_trade_btc.backtest.monte_carlo import run_monte_carlo_dd95
from algo_trade_btc.backtest.walk_forward import compute_trade_metrics


def _ts(hour: int) -> pd.Timestamp:
    return pd.Timestamp("2022-01-01", tz="UTC") + pd.Timedelta(hours=hour)


def test_compute_trade_metrics_exact_values() -> None:
    trades = [
        TradeRecord("LONG", _ts(0), _ts(4), 2.0, 0.0, 0.0, 2.0),
        TradeRecord("SHORT", _ts(8), _ts(12), -1.0, 0.0, 0.0, -1.0),
        TradeRecord("LONG", _ts(16), _ts(20), 2.0, 0.0, 0.0, 2.0),
    ]
    m = compute_trade_metrics(trades, risk_per_trade_pct=0.01, years=1.0)
    assert m["trades"] == 3.0
    assert m["total_net_r"] == pytest.approx(3.0)
    assert m["expectancy_r"] == pytest.approx(1.0)
    assert m["profit_factor"] == pytest.approx(4.0)
    assert m["max_drawdown_pct"] == pytest.approx(100.0 / 102.0, abs=1e-3)


def test_compute_trade_metrics_handles_empty_trades() -> None:
    m = compute_trade_metrics([], risk_per_trade_pct=0.005, years=1.0)
    assert m["trades"] == 0.0
    assert m["expectancy_r"] == 0.0
    assert m["profit_factor"] == 0.0


def test_monte_carlo_deterministic_and_computes_dd95() -> None:
    net_rs = [1.5, -1.0, 2.0, -1.0, -1.0, 1.2, 0.8, -1.0, 1.8, -0.5] * 10
    r1 = run_monte_carlo_dd95(net_rs, risk_per_trade_pct=0.005, iterations=1000, seed=42)
    r2 = run_monte_carlo_dd95(net_rs, risk_per_trade_pct=0.005, iterations=1000, seed=42)
    assert r1 == r2
    assert r1["dd50_pct"] <= r1["dd95_pct"] <= r1["dd99_pct"]


def test_monte_carlo_recommends_lower_1r_when_dd95_above_25_pct() -> None:
    losing_streak = [-1.0] * 40 + [0.5] * 10
    res = run_monte_carlo_dd95(losing_streak, risk_per_trade_pct=0.01, iterations=1000, seed=42)
    assert res["dd95_pct"] > 25.0
    assert res["needs_risk_reduction"] is True
    assert res["calibrated_risk_pct"] < res["risk_per_trade_pct"]


def test_monte_carlo_rejects_fewer_than_1000_iterations() -> None:
    with pytest.raises(ValueError, match="1000"):
        run_monte_carlo_dd95([1.0, -1.0], risk_per_trade_pct=0.005, iterations=500)


def test_monte_carlo_accepts_3_pct_and_rejects_above_3_pct() -> None:
    res = run_monte_carlo_dd95([1.0, -1.0] * 10, risk_per_trade_pct=0.03, iterations=1000, seed=42)
    assert res["risk_per_trade_pct"] == pytest.approx(3.0)
    with pytest.raises(ValueError, match="risk_per_trade_pct"):
        run_monte_carlo_dd95([1.0, -1.0], risk_per_trade_pct=0.031, iterations=1000, seed=42)
