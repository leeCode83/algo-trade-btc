"""Offline unit tests for hourly funding, slippage, and latency cost model (todo 3.3)."""

from pathlib import Path

import pandas as pd
import pytest

from algo_trade_btc.backtest.costs import (
    BacktestCostModel,
    apply_taker_slippage,
    collect_position_funding_rates,
    compute_execution_timestamp,
    compute_funding_payment,
    load_cost_model,
)


def test_load_cost_model_reads_default_yaml() -> None:
    model = load_cost_model()
    assert model.fee_rate_maker == 0.0
    assert model.fee_rate_taker == 0.0
    assert 2.0 <= model.slippage_bps_per_side <= 5.0
    assert model.effective_tp_slippage_bps == 0.0
    assert model.taker_latency_ms == 300
    assert model.risk_per_trade_pct == pytest.approx(0.03)


def test_cost_model_enforces_3_pct_cap_and_yaml_max_risk_cap(tmp_path: Path) -> None:
    valid = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.03,
        initial_capital=100.0,
    )
    assert valid.risk_per_trade_pct == pytest.approx(0.03)

    with pytest.raises(ValueError, match="risk_per_trade_pct"):
        BacktestCostModel(
            fee_rate_maker=0.0,
            fee_rate_taker=0.0,
            slippage_bps_per_side=3.0,
            taker_latency_ms=300,
            risk_per_trade_pct=0.031,
            initial_capital=100.0,
        )

    cfg_path = tmp_path / "tight_cap.yaml"
    cfg_path.write_text(
        "\n".join(
            [
                "risk:",
                "  max_risk_fraction_1r: 0.02",
                "backtest:",
                "  slippage_bps_per_side: 3.0",
                "  taker_latency_ms: 300",
                "  risk_per_trade_pct: 0.025",
                "  initial_capital: 100.0",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="max_risk_fraction_1r"):
        load_cost_model(cfg_path)


def test_apply_taker_slippage_always_worsens_fill() -> None:
    # 5 bps = 0.05%
    assert apply_taker_slippage(1000.0, side="LONG", is_entry=True, slippage_bps=5.0) == (
        pytest.approx(1000.5)
    )
    assert apply_taker_slippage(1000.0, side="LONG", is_entry=False, slippage_bps=5.0) == (
        pytest.approx(999.5)
    )
    assert apply_taker_slippage(1000.0, side="SHORT", is_entry=True, slippage_bps=5.0) == (
        pytest.approx(999.5)
    )
    assert apply_taker_slippage(1000.0, side="SHORT", is_entry=False, slippage_bps=5.0) == (
        pytest.approx(1000.5)
    )


def test_funding_payment_sign_and_accumulation() -> None:
    rates = pd.Series([0.0001, 0.0002, -0.0001])  # sum = +0.0002
    assert compute_funding_payment(
        notional_usd=10_000.0, side="LONG", funding_rates_1h=rates
    ) == pytest.approx(-2.0)
    assert compute_funding_payment(
        notional_usd=10_000.0, side="SHORT", funding_rates_1h=rates
    ) == pytest.approx(2.0)


def test_collect_position_funding_rates_uses_hour_boundaries() -> None:
    funding_df = pd.DataFrame(
        {
            "timestamp": pd.date_range("2022-01-01 00:00", periods=5, freq="1h", tz="UTC"),
            "funding_rate_1h": [0.0001, 0.0002, 0.0003, 0.0004, 0.0005],
        }
    )
    selected = collect_position_funding_rates(
        funding_df,
        entry_time=pd.Timestamp("2022-01-01 00:00", tz="UTC"),
        exit_time=pd.Timestamp("2022-01-01 03:00", tz="UTC"),
    )
    # Crosses 01:00, 02:00, and 03:00 UTC hour marks.
    assert list(selected) == pytest.approx([0.0002, 0.0003, 0.0004])


def test_compute_execution_timestamp_adds_300ms() -> None:
    ts = pd.Timestamp("2022-01-01 00:00:00", tz="UTC")
    assert compute_execution_timestamp(ts, latency_ms=300) == pd.Timestamp(
        "2022-01-01 00:00:00.300000+00:00"
    )
