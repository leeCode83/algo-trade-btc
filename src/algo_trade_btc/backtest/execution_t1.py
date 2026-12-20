"""Strict T+1 execution alignment and anti-look-ahead verification (todo 3.1)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pandas as pd

SignalFn = Callable[[pd.DataFrame], pd.Series]


def align_signals_t_plus_1(bars: pd.DataFrame, signal_fn: SignalFn) -> pd.DataFrame:
    """Compute signals on closed bars and schedule entries on the next bar's ``open``.

    Signals produced at bar ``t`` may only enter at bar ``t + 1`` open price,
    preventing look-ahead bias where a strategy trades on an unclosed candle.
    """
    required = {"open", "high", "low", "close"}
    missing = required.difference(bars.columns)
    if missing:
        raise ValueError(f"bars is missing required OHLC columns: {sorted(missing)}")

    raw_signals = signal_fn(bars.copy())
    if len(raw_signals) != len(bars):
        raise ValueError(
            f"signal_fn returned {len(raw_signals)} values for {len(bars)} bars"
        )

    result = bars.copy()
    result["signal"] = raw_signals.fillna(0).astype("int64").to_numpy()
    # Shift by exactly 1 bar so bar t's closed signal executes on bar t+1's open.
    result["entry_signal"] = result["signal"].shift(1, fill_value=0).astype("int64")
    result["entry_price"] = np.where(
        result["entry_signal"] != 0,
        result["open"].astype("float64"),
        np.nan,
    )
    return result


def verify_no_lookahead(
    bars: pd.DataFrame,
    signal_fn: SignalFn,
    *,
    mutate_from_idx: int,
    shock_multiplier: float = 2.0,
) -> bool:
    """Return True iff mutating bars at/after ``mutate_from_idx`` leaves earlier signals identical.

    Compares both closed-bar ``signal`` and scheduled ``entry_signal`` strictly before
    ``mutate_from_idx`` so any future-data leak fails immediately.
    """
    if not (1 <= mutate_from_idx < len(bars)):
        raise ValueError(
            f"mutate_from_idx must be in [1, {len(bars) - 1}], got {mutate_from_idx}"
        )

    baseline = align_signals_t_plus_1(bars, signal_fn)

    mutated = bars.copy()
    for col in ("open", "high", "low", "close"):
        mutated.iloc[mutate_from_idx:, mutated.columns.get_loc(col)] = (
            mutated.iloc[mutate_from_idx:, mutated.columns.get_loc(col)] * shock_multiplier
        )
    shocked = align_signals_t_plus_1(mutated, signal_fn)

    past_signal_same = bool(
        (
            baseline["signal"].iloc[:mutate_from_idx]
            == shocked["signal"].iloc[:mutate_from_idx]
        ).all()
    )
    past_entry_same = bool(
        (
            baseline["entry_signal"].iloc[:mutate_from_idx]
            == shocked["entry_signal"].iloc[:mutate_from_idx]
        ).all()
    )
    return past_signal_same and past_entry_same
