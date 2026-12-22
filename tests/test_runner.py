"""Offline unit tests for the live session runner glue (todo 7.6)."""

from pathlib import Path

import pytest

from algo_trade_btc.live.runner import (
    _period_ms,
    load_seed_datasets,
    resolve_execution_mode,
)


def test_resolve_execution_mode_maps_safely():
    assert resolve_execution_mode("DRY_RUN") == "paper"
    assert resolve_execution_mode(None) == "paper"
    assert resolve_execution_mode(" dry_run ") == "paper"
    assert resolve_execution_mode("TESTNET") == "testnet"


def test_resolve_execution_mode_refuses_mainnet_and_unknown():
    with pytest.raises(ValueError, match="MAINNET is not allowed"):
        resolve_execution_mode("MAINNET")
    with pytest.raises(ValueError, match="EXECUTION_MODE"):
        resolve_execution_mode("LIVE")


def test_period_ms_and_rejections():
    assert _period_ms("1h") == 3_600_000
    assert _period_ms("4h") == 14_400_000
    with pytest.raises(ValueError, match="resolution"):
        _period_ms("15m")


def test_load_seed_datasets_reads_processed_parquet():
    processed_dir = Path("data/processed")
    if not (processed_dir / "btcusdt_perp_1h.parquet").exists():
        pytest.skip("processed parquet seed not present in this checkout")
    df_1h, funding_1h, df_4h, funding_4h = load_seed_datasets(processed_dir)
    assert not df_1h.empty and not df_4h.empty
    assert str(df_1h["timestamp"].dt.tz) == "UTC"
    assert not funding_1h.empty and not funding_4h.empty
    assert df_1h["timestamp"].is_monotonic_increasing
    # The seed must satisfy the builder's funding-coverage check (startup gate).
    assert funding_1h.index[-1] >= df_1h["timestamp"].iloc[-1]

    from algo_trade_btc.backtest.mtf_runner import MtfStrategyConfig
    from algo_trade_btc.live.context import LiveContextBuilder, RouterParams

    builder = LiveContextBuilder(
        df_1h=df_1h.iloc[-4000:],
        funding_1h=funding_1h.iloc[-4000:],
        df_4h=df_4h.iloc[-1000:],
        funding_4h=funding_4h.iloc[-1000:],
        strategy=MtfStrategyConfig(),
        router=RouterParams(),
    )
    assert builder.is_ready
