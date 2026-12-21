"""Four causal 4H closed-candle market regime sensors (todo 5.1)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _compute_true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr1 = df["high"] - df["low"]
    tr2 = (df["high"] - prev_close).abs()
    tr3 = (df["low"] - prev_close).abs()
    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)


def _compute_adx(df: pd.DataFrame, period: int) -> pd.Series:
    high_diff = df["high"].diff()
    low_diff = -df["low"].diff()

    plus_dm = np.where((high_diff > low_diff) & (high_diff > 0), high_diff, 0.0)
    minus_dm = np.where((low_diff > high_diff) & (low_diff > 0), low_diff, 0.0)

    tr = _compute_true_range(df)
    atr = tr.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    plus_di = 100.0 * (
        pd.Series(plus_dm, index=df.index)
        .ewm(alpha=1.0 / period, min_periods=period, adjust=False)
        .mean()
        / atr.replace(0.0, np.nan)
    )
    minus_di = 100.0 * (
        pd.Series(minus_dm, index=df.index)
        .ewm(alpha=1.0 / period, min_periods=period, adjust=False)
        .mean()
        / atr.replace(0.0, np.nan)
    )
    di_sum = (plus_di + minus_di).replace(0.0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / di_sum
    return dx.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean().fillna(0.0)


def _compute_choppiness(df: pd.DataFrame, period: int) -> pd.Series:
    tr = _compute_true_range(df)
    tr_sum = tr.rolling(window=period, min_periods=period).sum()
    high_max = df["high"].rolling(window=period, min_periods=period).max()
    low_min = df["low"].rolling(window=period, min_periods=period).min()
    hl_range = (high_max - low_min).replace(0.0, np.nan)
    ratio = (tr_sum / hl_range).clip(lower=1e-9)
    return (100.0 * np.log10(ratio) / np.log10(period)).fillna(50.0)


def _compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _rolling_percentile_rank(series: pd.Series, window: int, min_periods: int) -> pd.Series:
    """Compute mid-rank percentile so tied baseline funding values sit near 0.50."""

    def _rank_last(values: np.ndarray) -> float:
        last = values[-1]
        return float(0.5 * (np.mean(values < last) + np.mean(values <= last)))

    return series.rolling(window=window, min_periods=min_periods).apply(_rank_last, raw=True)


def compute_regime_sensors(
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    *,
    atr_period: int = 14,
    atr_baseline_window: int = 50,
    adx_period: int = 14,
    chop_period: int = 14,
    funding_percentile_days: int = 180,
) -> pd.DataFrame:
    """Compute all 4 causal market regime sensors from closed 4H candles only.

    Guarantees 0 NaN values from bar index 150 onward while excluding the current
    bar from ``atr_ma50`` and ``atr_std50`` so spike detection stays unpolluted.
    """
    if "is_closed" in df_4h.columns and not bool(df_4h["is_closed"].all()):
        raise ValueError("Regime sensors require closed 4H candles only (is_closed=False found)")

    required = {"open", "high", "low", "close"}
    missing = required.difference(df_4h.columns)
    if missing:
        raise ValueError(f"df_4h is missing required OHLC columns: {sorted(missing)}")
    if len(funding_4h) != len(df_4h):
        raise ValueError(
            f"funding_4h length ({len(funding_4h)}) must match df_4h length ({len(df_4h)})"
        )

    out = pd.DataFrame(index=df_4h.index)
    if "timestamp" in df_4h.columns:
        out["timestamp"] = df_4h["timestamp"].to_numpy()

    tr = _compute_true_range(df_4h)
    atr = tr.ewm(alpha=1.0 / atr_period, min_periods=1, adjust=False).mean()
    # Shift by 1 so the current candle never inflates its own volatility baseline.
    atr_baseline = atr.shift(1)
    atr_rolling = atr_baseline.rolling(
        window=atr_baseline_window, min_periods=atr_baseline_window
    )
    atr_ma50 = atr_rolling.mean()
    atr_std50 = atr_rolling.std()

    out["atr_14"] = atr
    out["atr_ma50"] = atr_ma50
    out["atr_zscore"] = ((atr - atr_ma50) / atr_std50.replace(0.0, np.nan)).fillna(0.0)

    # 180 days * 6 four-hour bars/day = 1080 bars; min_periods=150 avoids NaN after warmup.
    funding_window = funding_percentile_days * 6
    funding_aligned = pd.Series(funding_4h.to_numpy(dtype="float64"), index=df_4h.index)
    out["funding_pct_180d"] = _rolling_percentile_rank(
        funding_aligned,
        window=funding_window,
        min_periods=min(150, funding_window),
    )

    out["adx_14"] = _compute_adx(df_4h, adx_period)
    out["ema_20"] = df_4h["close"].ewm(span=20, adjust=False).mean()
    out["ema_50"] = df_4h["close"].ewm(span=50, adjust=False).mean()
    out["ema_200"] = df_4h["close"].ewm(span=200, adjust=False).mean()
    out["chop_14"] = _compute_choppiness(df_4h, chop_period)
    out["rsi_14"] = _compute_rsi(df_4h["close"].astype("float64"), period=14)
    out["close"] = df_4h["close"].astype("float64")
    return out
