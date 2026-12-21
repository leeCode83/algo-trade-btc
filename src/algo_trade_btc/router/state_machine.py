"""Deterministic market regime priority state machine (todo 5.2)."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

import pandas as pd


class Regime(StrEnum):
    """Exactly four valid mutually exclusive market regimes."""

    HIGH_VOL_CHAOS = "HIGH_VOL_CHAOS"
    FUNDING_EXTREME = "FUNDING_EXTREME"
    TRENDING = "TRENDING"
    RANGING = "RANGING"


REGIME_TO_STRATEGY: dict[Regime, str] = {
    Regime.HIGH_VOL_CHAOS: "NO_TRADE",
    Regime.FUNDING_EXTREME: "FUNDING_SQUEEZE",
    Regime.TRENDING: "TREND_PULLBACK",
    Regime.RANGING: "MEAN_REV",
}


def classify_regime_bar(
    row: Mapping[str, Any],
    prev_regime: Regime,
    *,
    chaos_atr_zscore: float = 2.0,
    chaos_atr_ratio: float = 1.5,
    funding_low_pct: float = 0.10,
    funding_high_pct: float = 0.90,
    adx_trending_min: float = 25.0,
    adx_ranging_max: float = 20.0,
    chop_ranging_min: float = 61.8,
    funding_extreme_enabled: bool = True,
) -> Regime:
    """Classify one closed 4H bar into exactly one Regime with strict priority order.

    1. HIGH_VOL_CHAOS  -> NO_TRADE (highest safety priority)
    2. FUNDING_EXTREME -> FUNDING_SQUEEZE (#3)
    3. TRENDING        -> TREND_PULLBACK (#1)
    4. RANGING         -> MEAN_REV (#2)
    5. Gray zone       -> keep ``prev_regime``
    """
    atr_14 = float(row["atr_14"])
    atr_ma50 = float(row["atr_ma50"])
    atr_zscore = float(row["atr_zscore"])
    if atr_zscore >= chaos_atr_zscore or (atr_ma50 > 0 and atr_14 > chaos_atr_ratio * atr_ma50):
        return Regime.HIGH_VOL_CHAOS

    if funding_extreme_enabled:
        funding_pct = float(row["funding_pct_180d"])
        if funding_pct < funding_low_pct or funding_pct > funding_high_pct:
            return Regime.FUNDING_EXTREME

    adx = float(row["adx_14"])
    ema20 = float(row["ema_20"])
    ema50 = float(row["ema_50"])
    ema200 = float(row["ema_200"])
    emas_aligned = (ema20 > ema50 > ema200) or (ema20 < ema50 < ema200)
    if adx >= adx_trending_min and emas_aligned:
        return Regime.TRENDING

    chop = float(row["chop_14"])
    if adx < adx_ranging_max and chop > chop_ranging_min:
        return Regime.RANGING

    # Gray zone (e.g. 20 <= ADX < 25) preserves the existing regime to avoid whipsaw.
    return prev_regime


def classify_regime_series(
    sensors: pd.DataFrame,
    *,
    initial_regime: Regime = Regime.RANGING,
    funding_extreme_enabled: bool = True,
) -> pd.Series:
    """Map every row in ``sensors`` sequentially to exactly one valid Regime value."""
    current = initial_regime
    regimes: list[str] = []
    for _, row in sensors.iterrows():
        current = classify_regime_bar(
            row, current, funding_extreme_enabled=funding_extreme_enabled
        )
        regimes.append(current.value)
    return pd.Series(regimes, index=sensors.index, name="candidate_regime")
