"""Offline unit tests for 4H causal regime sensors (todo 5.1)."""

import numpy as np
import pandas as pd
import pytest

from algo_trade_btc.router.sensors import compute_regime_sensors


def _synthetic_4h(n: int = 250) -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(42)
    closes = 30_000.0 + np.cumsum(rng.normal(0.0, 200.0, size=n))
    df = pd.DataFrame(
        {
            "timestamp": pd.date_range("2022-01-01", periods=n, freq="4h", tz="UTC"),
            "open": closes - rng.uniform(-50.0, 50.0, size=n),
            "high": closes + rng.uniform(50.0, 250.0, size=n),
            "low": closes - rng.uniform(50.0, 250.0, size=n),
            "close": closes,
        }
    )
    funding = pd.Series(rng.normal(0.0001, 0.0002, size=n))
    return df, funding


def test_zero_nans_after_bar_150() -> None:
    df, funding = _synthetic_4h(250)
    sensors = compute_regime_sensors(df, funding)
    post_warmup = sensors.iloc[150:]
    assert int(post_warmup.isna().sum().sum()) == 0


def test_atr_ma50_excludes_current_bar() -> None:
    df, funding = _synthetic_4h(200)
    base = compute_regime_sensors(df, funding)

    shocked = df.copy()
    shocked.loc[180, "high"] = shocked.loc[180, "high"] + 50_000.0
    after = compute_regime_sensors(shocked, funding)

    assert after["atr_ma50"].iloc[180] == pytest.approx(base["atr_ma50"].iloc[180])
    assert after["atr_14"].iloc[180] > base["atr_14"].iloc[180]


def test_rejects_unclosed_4h_candle() -> None:
    df, funding = _synthetic_4h(200)
    df["is_closed"] = True
    df.loc[199, "is_closed"] = False
    with pytest.raises(ValueError, match="closed 4H candles"):
        compute_regime_sensors(df, funding)


def test_funding_mid_rank_places_tied_baseline_near_half() -> None:
    df, _ = _synthetic_4h(200)
    funding = pd.Series(0.00005, index=df.index, dtype="float64")
    sensors = compute_regime_sensors(df, funding)
    pct = sensors["funding_pct_180d"].iloc[160:]
    assert (pct > 0.45).all()
    assert (pct < 0.55).all()
