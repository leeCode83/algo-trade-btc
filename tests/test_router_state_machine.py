"""Offline unit tests for deterministic regime state machine and hysteresis (todo 5.2-5.3)."""

import pandas as pd

from algo_trade_btc.router import (
    REGIME_TO_STRATEGY,
    Regime,
    apply_regime_hysteresis,
    classify_regime_bar,
    is_immediate_exit_required,
)


def _row(
    *,
    atr_14: float = 100.0,
    atr_ma50: float = 100.0,
    atr_zscore: float = 0.0,
    funding_pct_180d: float = 0.5,
    adx_14: float = 22.0,
    ema_20: float = 110.0,
    ema_50: float = 100.0,
    ema_200: float = 90.0,
    chop_14: float = 50.0,
) -> dict[str, float]:
    return {
        "atr_14": atr_14,
        "atr_ma50": atr_ma50,
        "atr_zscore": atr_zscore,
        "funding_pct_180d": funding_pct_180d,
        "adx_14": adx_14,
        "ema_20": ema_20,
        "ema_50": ema_50,
        "ema_200": ema_200,
        "chop_14": chop_14,
    }


def test_state_machine_strict_priority_order() -> None:
    # 1. Chaos overrides everything including extreme funding & strong trend.
    assert (
        classify_regime_bar(
            _row(atr_zscore=2.5, funding_pct_180d=0.95, adx_14=40.0),
            Regime.TRENDING,
        )
        == Regime.HIGH_VOL_CHAOS
    )
    # 2. Extreme funding overrides trend.
    assert (
        classify_regime_bar(_row(funding_pct_180d=0.05, adx_14=35.0), Regime.TRENDING)
        == Regime.FUNDING_EXTREME
    )
    # 3. Trending with aligned EMAs.
    assert classify_regime_bar(_row(adx_14=28.0), Regime.RANGING) == Regime.TRENDING
    # 4. Ranging with low ADX and high Choppiness.
    assert (
        classify_regime_bar(_row(adx_14=15.0, chop_14=65.0), Regime.TRENDING)
        == Regime.RANGING
    )
    # 5. Gray zone (20 <= ADX < 25) preserves previous regime.
    assert classify_regime_bar(_row(adx_14=22.0), Regime.TRENDING) == Regime.TRENDING
    assert classify_regime_bar(_row(adx_14=22.0), Regime.RANGING) == Regime.RANGING
    assert len(REGIME_TO_STRATEGY) == 4


def test_hysteresis_requires_3_consecutive_bars() -> None:
    candidates = pd.Series(
        [
            Regime.RANGING.value,
            Regime.TRENDING.value,  # streak 1 -> no switch
            Regime.TRENDING.value,  # streak 2 -> no switch
            Regime.RANGING.value,   # reset
            Regime.TRENDING.value,  # streak 1
            Regime.TRENDING.value,  # streak 2
            Regime.TRENDING.value,  # streak 3 -> switch!
        ]
    )
    active = apply_regime_hysteresis(candidates, initial_regime=Regime.RANGING)
    assert list(active) == [
        "RANGING",
        "RANGING",
        "RANGING",
        "RANGING",
        "RANGING",
        "RANGING",
        "TRENDING",
    ]


def test_emergency_exits_have_zero_hysteresis() -> None:
    assert is_immediate_exit_required(stop_loss_hit=True, kill_switch_hit=False) is True
    assert is_immediate_exit_required(stop_loss_hit=False, kill_switch_hit=True) is True
    assert is_immediate_exit_required(stop_loss_hit=False, kill_switch_hit=False) is False


def test_funding_extreme_disabled_unblocks_trending_but_keeps_chaos() -> None:
    # Extreme low/high funding no longer blocks strong uptrend when disabled.
    assert (
        classify_regime_bar(
            _row(funding_pct_180d=0.05, adx_14=30.0),
            Regime.RANGING,
            funding_extreme_enabled=False,
        )
        == Regime.TRENDING
    )
    assert (
        classify_regime_bar(
            _row(funding_pct_180d=0.95, adx_14=30.0),
            Regime.RANGING,
            funding_extreme_enabled=False,
        )
        == Regime.TRENDING
    )
    # HIGH_VOL_CHAOS still takes #1 priority (NO_TRADE).
    assert (
        classify_regime_bar(
            _row(atr_zscore=2.5, funding_pct_180d=0.95, adx_14=30.0),
            Regime.TRENDING,
            funding_extreme_enabled=False,
        )
        == Regime.HIGH_VOL_CHAOS
    )
