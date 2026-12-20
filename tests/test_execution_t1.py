"""Offline unit tests for strict T+1 execution and anti-look-ahead checks (todo 3.1)."""

import numpy as np
import pandas as pd

from algo_trade_btc.backtest.execution_t1 import align_signals_t_plus_1, verify_no_lookahead


def _sample_bars() -> pd.DataFrame:
    ts = pd.date_range("2022-01-01", periods=6, freq="1h", tz="UTC")
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": [100.0, 102.0, 105.0, 103.0, 101.0, 104.0],
            "high": [103.0, 106.0, 106.0, 104.0, 105.0, 107.0],
            "low": [99.0, 101.0, 102.0, 100.0, 100.0, 103.0],
            "close": [102.0, 105.0, 103.0, 101.0, 104.0, 106.0],
        }
    )


def _causal_signal(df: pd.DataFrame) -> pd.Series:
    # Long if current closed bar rose above previous closed bar.
    return (df["close"] > df["close"].shift(1)).astype("int64")


def _leaky_signal(df: pd.DataFrame) -> pd.Series:
    # Intentionally peeks at the next bar's close (must be caught).
    return (df["close"].shift(-1) > df["close"]).astype("int64")


def test_signal_enters_on_next_bar_open() -> None:
    bars = _sample_bars()
    aligned = align_signals_t_plus_1(bars, _causal_signal)

    # Bar 1 closes higher (105 > 102) -> signal at bar 1 -> executes at bar 2 open (105.0).
    assert aligned["signal"].iloc[1] == 1
    assert aligned["entry_signal"].iloc[1] == 0
    assert aligned["entry_signal"].iloc[2] == 1
    assert aligned["entry_price"].iloc[2] == 105.0


def test_last_bar_signal_never_executes_without_next_bar() -> None:
    bars = _sample_bars()
    aligned = align_signals_t_plus_1(bars, _causal_signal)

    assert aligned["signal"].iloc[-1] == 1
    # Bar 4 rose (104 > 101), so bar 5 executes bar 4's signal; bar 5's own signal has no bar 6.
    assert np.isfinite(aligned["entry_price"].iloc[-1])
    assert len(aligned) == len(bars)


def test_mutating_future_prices_causes_zero_change_in_past_signals() -> None:
    bars = _sample_bars()
    assert verify_no_lookahead(bars, _causal_signal, mutate_from_idx=3) is True


def test_verify_no_lookahead_detects_leaky_signal_fn() -> None:
    bars = _sample_bars()
    assert verify_no_lookahead(bars, _leaky_signal, mutate_from_idx=3) is False
