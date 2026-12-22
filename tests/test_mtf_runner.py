"""Offline unit tests for causal 4H-compass + 1H-pullback alignment and Lapis 1 rules."""

import numpy as np
import pandas as pd
import pytest

from algo_trade_btc.backtest.costs import BacktestCostModel
from algo_trade_btc.backtest.mtf_runner import (
    Breakout4HConfig,
    align_closed_4h_to_1h,
    load_mtf_strategy_config,
    run_mtf_simulation,
)


def test_align_closed_4h_to_1h_has_zero_lookahead() -> None:
    df_4h_ctx = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                ["2022-01-01 00:00:00", "2022-01-01 04:00:00"], utc=True
            ),
            "active_regime": ["RANGING", "TRENDING"],
        }
    )
    df_1h = pd.DataFrame(
        {
            "timestamp": pd.date_range("2022-01-01 00:00:00", periods=6, freq="1h", tz="UTC"),
        }
    )
    merged = align_closed_4h_to_1h(df_1h, df_4h_ctx)

    # 4H bar opening at 00:00 closes at 04:00 -> invisible at 00:00..03:00!
    assert merged["active_regime"].iloc[:4].isna().all()
    assert merged["active_regime"].iloc[4] == "RANGING"
    assert merged["active_regime"].iloc[5] == "RANGING"


def _make_synthetic_uptrend_pullback_data(periods_1h: int = 1200) -> tuple[
    pd.DataFrame, pd.Series, pd.DataFrame, pd.Series, pd.Timestamp
]:
    ts_1h = pd.date_range("2022-01-01 00:00:00", periods=periods_1h, freq="1h", tz="UTC")
    idx = np.arange(periods_1h, dtype="float64")
    # Smooth 4H-scale uptrend + gentle 1H pullback wave so RSI stays in 40..60 near EMA21.
    trend = 20000.0 + idx * 8.0
    wave_1h = -110.0 * np.sin(idx / 2.5)
    close_1h = trend + wave_1h
    df_1h = pd.DataFrame(
        {
            "timestamp": ts_1h,
            "open": close_1h - 5.0,
            "high": close_1h + 60.0,
            "low": close_1h - 60.0,
            "close": close_1h,
            "volume": 1200.0 + 300.0 * (idx % 3 == 0),
        }
    )
    funding_1h = pd.Series(0.0, index=df_1h.index, dtype="float64")

    ts_4h = pd.date_range("2022-01-01 00:00:00", periods=periods_1h // 4, freq="4h", tz="UTC")
    idx_4h = np.arange(periods_1h // 4, dtype="float64")
    close_4h = 20000.0 + idx_4h * 32.0
    df_4h = pd.DataFrame(
        {
            "timestamp": ts_4h,
            "open": close_4h - 24.0,
            "high": close_4h + 10.0,
            "low": close_4h - 30.0,
            "close": close_4h,
            "volume": 5000.0,
        }
    )
    # Neutral oscillating funding in warmup so post-warmup 0.0 sits near the 50th percentile.
    funding_4h = pd.Series(
        np.where(idx_4h < 155, 0.0002 * np.sin(idx_4h), 0.0),
        index=df_4h.index,
        dtype="float64",
    )
    warmup_end = ts_4h[160]
    return df_1h, funding_1h, df_4h, funding_4h, warmup_end


def test_lapis_1_config_loads_loss_cooldown_and_tp_maker() -> None:
    cfg = load_mtf_strategy_config()
    assert cfg.loss_cooldown_bars == 8
    assert cfg.sl_atr_mult == pytest.approx(2.5)
    assert cfg.sl_timeframe == "4h"
    assert cfg.sl_atr_4h_mult == pytest.approx(1.5)
    assert cfg.tp_r_multiple == pytest.approx(1.25)
    assert cfg.macro_ema200_filter is True
    assert cfg.allow_short is False
    assert cfg.breakout_4h.enabled is True
    assert cfg.breakout_4h.allow_short is False
    assert cfg.breakout_4h.lookback_bars_4h == 20
    assert cfg.breakout_4h.sl_atr_4h_mult == pytest.approx(2.0)
    assert cfg.breakout_4h.tp_r_multiple == pytest.approx(1.25)


def test_loss_cooldown_blocks_immediate_reentry_after_loss() -> None:
    df_1h, funding_1h, df_4h, funding_4h, warmup_end = _make_synthetic_uptrend_pullback_data()
    # Inject deep wicks after warmup so trades stop out quickly and test immediate re-entry.
    mask_post = df_1h["timestamp"] >= warmup_end
    df_1h.loc[mask_post, "low"] = df_1h.loc[mask_post, "close"] - 900.0

    cm = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        entry_slippage_bps=0.0,
        exit_slippage_bps=3.0,
        tp_slippage_bps=0.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.005,
        initial_capital=1000.0,
    )
    trades_no_cd, _ = run_mtf_simulation(
        df_1h, funding_1h, df_4h, funding_4h, warmup_end=warmup_end, cost_model=cm,
        loss_cooldown_bars=0,
    )
    trades_cd8, _ = run_mtf_simulation(
        df_1h, funding_1h, df_4h, funding_4h, warmup_end=warmup_end, cost_model=cm,
        loss_cooldown_bars=8,
    )
    assert len(trades_no_cd) > 1
    assert len(trades_cd8) <= len(trades_no_cd)
    for prev, curr in zip(trades_cd8, trades_cd8[1:], strict=False):
        if prev.net_r < 0:
            gap_hours = (curr.entry_time - prev.exit_time).total_seconds() / 3600.0
            assert gap_hours >= 9.0


def test_tp_maker_zero_slippage_applies_only_to_tp_exits() -> None:
    df_1h, funding_1h, df_4h, funding_4h, warmup_end = _make_synthetic_uptrend_pullback_data()
    # Keep ATR calm except rare +2500 upper wicks so open trades hit TP cleanly.
    mask_post = df_1h["timestamp"] >= warmup_end
    post_idx = np.flatnonzero(mask_post.to_numpy())
    df_1h.loc[post_idx[10::15], "high"] = df_1h.loc[post_idx[10::15], "open"] + 2500.0
    df_1h.loc[mask_post, "low"] = df_1h.loc[mask_post, "open"] - 10.0

    cm_tp_zero = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        entry_slippage_bps=0.0,
        exit_slippage_bps=3.0,
        tp_slippage_bps=0.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.005,
        initial_capital=1000.0,
    )
    trades, _ = run_mtf_simulation(
        df_1h, funding_1h, df_4h, funding_4h, warmup_end=warmup_end, cost_model=cm_tp_zero,
        loss_cooldown_bars=8, tp_r_multiple=2.0,
    )
    tp_trades = [t for t in trades if t.gross_r >= 1.99]
    assert len(tp_trades) >= 1
    assert all(t.slippage_r == pytest.approx(0.0) for t in tp_trades)


def test_breakout_4h_has_zero_lookahead_when_future_bars_change() -> None:
    df_1h, funding_1h, df_4h, funding_4h, warmup_end = _make_synthetic_uptrend_pullback_data()
    # Add a clear range then breakout across both 4H & 1H
    cm = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        entry_slippage_bps=0.0,
        exit_slippage_bps=3.0,
        tp_slippage_bps=0.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.005,
        initial_capital=1000.0,
    )
    bo_cfg = Breakout4HConfig(
        enabled=True,
        lookback_bars_4h=20,
        sl_atr_4h_mult=2.0,
        tp_r_multiple=2.5,
        max_hold_bars_1h=48,
        breakeven_trigger_r=1.0,
    )
    tr_orig, _ = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cm,
        sl_timeframe="4h",
        sl_atr_4h_mult=1.5,
        breakout_4h=bo_cfg,
    )
    assert len(tr_orig) >= 1

    cutoff = df_4h["timestamp"].iloc[220]
    df_1h_mut = df_1h.copy()
    df_4h_mut = df_4h.copy()
    df_1h_mut.loc[df_1h_mut["timestamp"] >= cutoff, ["open", "high", "low", "close"]] *= 2.0
    df_4h_mut.loc[df_4h_mut["timestamp"] >= cutoff, ["open", "high", "low", "close"]] *= 2.0

    tr_mut, _ = run_mtf_simulation(
        df_1h_mut,
        funding_1h,
        df_4h_mut,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cm,
        sl_timeframe="4h",
        sl_atr_4h_mult=1.5,
        breakout_4h=bo_cfg,
    )
    before_orig = [t for t in tr_orig if t.exit_time < cutoff]
    before_mut = [t for t in tr_mut if t.exit_time < cutoff]
    assert before_orig == before_mut


def test_touch_limit_fill_mode_misses_unreached_entries() -> None:
    df_1h, funding_1h, df_4h, funding_4h, warmup_end = _make_synthetic_uptrend_pullback_data()
    mask_post = df_1h["timestamp"] >= warmup_end
    # Make every post-warmup 1H bar open right at its low so LONG touch_limit never fills.
    df_1h.loc[mask_post, "low"] = df_1h.loc[mask_post, "open"]

    cm_touch = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        entry_slippage_bps=0.0,
        exit_slippage_bps=3.0,
        tp_slippage_bps=0.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.005,
        initial_capital=1000.0,
        entry_fill_mode="touch_limit",
        touch_buffer_bps=1.0,
    )
    trades, _ = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cm_touch,
        sl_timeframe="4h",
        sl_atr_4h_mult=1.5,
    )
    assert len(trades) == 0


def test_partial_tp_locks_half_at_1r_and_moves_sl_to_breakeven() -> None:
    df_1h, funding_1h, df_4h, funding_4h, warmup_end = _make_synthetic_uptrend_pullback_data()
    mask_post = df_1h["timestamp"] >= warmup_end
    post_idx = np.flatnonzero(mask_post.to_numpy())
    # Push highs up enough to hit +1.0R partial TP cleanly, then dip back to BE on later bars.
    df_1h.loc[post_idx[1::4], "high"] = df_1h.loc[post_idx[1::4], "open"] + 400.0
    df_1h.loc[post_idx[2::4], "low"] = df_1h.loc[post_idx[2::4], "open"] - 120.0

    cm = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        entry_slippage_bps=0.0,
        exit_slippage_bps=3.0,
        tp_slippage_bps=0.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.005,
        initial_capital=1000.0,
    )
    trades_ptp, _ = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cm,
        sl_timeframe="4h",
        sl_atr_4h_mult=1.5,
        partial_tp_enabled=True,
        partial_tp_r=1.0,
        partial_tp_fraction=0.5,
    )
    assert len(trades_ptp) >= 1
    assert any(0.4 < t.gross_r < 0.6 for t in trades_ptp)


def test_breakout_allow_short_false_blocks_short_breakouts() -> None:
    df_1h, funding_1h, df_4h, funding_4h, warmup_end = _make_synthetic_uptrend_pullback_data()
    # Flip 4H and 1H into downtrend so only SHORT signals could fire.
    for col in ("open", "high", "low", "close"):
        df_1h[col] = 50000.0 - df_1h[col]
        df_4h[col] = 50000.0 - df_4h[col]
    # Swap high/low after negation so high >= low remains valid.
    df_1h["high"], df_1h["low"] = df_1h["low"].copy(), df_1h["high"].copy()
    df_4h["high"], df_4h["low"] = df_4h["low"].copy(), df_4h["high"].copy()

    cm = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        entry_slippage_bps=0.0,
        exit_slippage_bps=3.0,
        tp_slippage_bps=0.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.005,
        initial_capital=1000.0,
    )
    bo_no_short = Breakout4HConfig(enabled=True, allow_short=False, lookback_bars_4h=20)
    trades, _ = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cm,
        sl_timeframe="4h",
        sl_atr_4h_mult=1.5,
        rsi_min=99.0,  # disable 1H pullback so only Breakout 4H could fire
        rsi_max=100.0,
        breakout_4h=bo_no_short,
        macro_ema200_filter=True,
    )
    assert len(trades) == 0


def test_load_mtf_strategy_config_reads_todo_2_3_breakeven_offset() -> None:
    from algo_trade_btc.backtest.mtf_runner import load_mtf_strategy_config

    cfg = load_mtf_strategy_config()
    assert cfg.tp_r_multiple == 1.25
    assert cfg.max_hold_bars_1h == 64
    assert cfg.breakeven_trigger_r == 0.75
    assert cfg.breakeven_offset_r == 0.15
    assert cfg.unblock_funding_when_disabled is False
    assert cfg.pullback_1h_enabled is True
    assert cfg.ema200_slope_bars_4h == 0


def test_pullback_1h_disabled_blocks_pullback_entries() -> None:
    df_1h, funding_1h, df_4h, funding_4h, warmup_end = _make_synthetic_uptrend_pullback_data()
    cm = BacktestCostModel(
        fee_rate_maker=0.0,
        fee_rate_taker=0.0,
        slippage_bps_per_side=3.0,
        entry_slippage_bps=0.0,
        exit_slippage_bps=3.0,
        tp_slippage_bps=0.0,
        taker_latency_ms=300,
        risk_per_trade_pct=0.005,
        initial_capital=1000.0,
    )
    trades, _ = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cm,
        sl_timeframe="4h",
        sl_atr_4h_mult=1.5,
        pullback_1h_enabled=False,
        breakout_4h=Breakout4HConfig(enabled=False),
    )
    assert len(trades) == 0
