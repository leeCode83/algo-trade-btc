"""Offline unit tests for todo-optimasi 1.4 micro-capital (50 & 100 USDC) feasibility."""

import pandas as pd
import pytest

from algo_trade_btc.backtest.metrics import TradeRecord
from algo_trade_btc.backtest.micro_capital_audit import (
    audit_day1_drawdown_stress,
    audit_micro_capital_orders,
    compute_min_safe_day1_capital,
    evaluate_micro_capital_feasibility,
)


def _sample_trades(sl_pct: float = 0.025, entry_px: float = 90_000.0) -> list[TradeRecord]:
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    out: list[TradeRecord] = []
    pattern = [1.0, -1.0, 1.0, 1.0, -1.0, 1.0] * 5
    for idx, net_r in enumerate(pattern):
        entry = t0 + pd.Timedelta(hours=idx * 12)
        out.append(
            TradeRecord(
                side="LONG",
                entry_time=entry,
                exit_time=entry + pd.Timedelta(hours=6),
                gross_r=net_r,
                funding_r=0.0,
                slippage_r=0.0,
                net_r=net_r,
                entry_price=entry_px,
                sl_distance_pct=sl_pct,
            )
        )
    return out


def test_micro_capital_feasibility_passes_for_50_and_100_usdc() -> None:
    trades = _sample_trades(sl_pct=0.025, entry_px=90_000.0)
    res = evaluate_micro_capital_feasibility(trades, risk_fraction=0.03, stress_drawdown_pct=0.2167)
    assert res["passed"] is True
    assert res["chronological_50"].failed_trades == 0
    assert res["chronological_100"].failed_trades == 0
    assert res["day1_stress_100"].failed_trades == 0
    assert res["chronological_50"].min_actual_notional_usdc >= 10.0
    assert res["chronological_50"].min_actual_base_btc >= 0.0001


def test_day1_stress_detects_wide_sl_50_usdc_failure_and_computes_safe_cap() -> None:
    trades = _sample_trades(sl_pct=0.08, entry_px=120_000.0)
    stress_50 = audit_day1_drawdown_stress(
        trades, initial_capital=50.0, stress_drawdown_pct=0.2167, risk_fraction=0.03
    )
    assert stress_50.passed is False
    assert stress_50.failed_trades == len(trades)

    safe_cap = compute_min_safe_day1_capital(
        trades, stress_drawdown_pct=0.2167, risk_fraction=0.03
    )
    assert safe_cap > 50.0
    stress_safe = audit_day1_drawdown_stress(
        trades, initial_capital=safe_cap, stress_drawdown_pct=0.2167, risk_fraction=0.03
    )
    assert stress_safe.passed is True


def test_audit_rejects_trades_without_entry_snapshots() -> None:
    t0 = pd.Timestamp("2024-01-01", tz="UTC")
    bare = [TradeRecord("LONG", t0, t0 + pd.Timedelta(hours=1), 1.0, 0.0, 0.0, 1.0)]
    with pytest.raises(ValueError, match="missing entry_price"):
        audit_micro_capital_orders(bare, initial_capital=100.0)
