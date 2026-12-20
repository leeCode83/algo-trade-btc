"""Offline unit tests for the 6 separated directional strategies (todo 5.4)."""

import pytest

from algo_trade_btc.router.state_machine import Regime
from algo_trade_btc.strategies import (
    StrategySpec,
    build_default_strategies,
    evaluate_strategy_signal,
)


def test_default_registry_contains_exactly_6_valid_strategies() -> None:
    strategies = build_default_strategies()
    names = {s.name for s in strategies}
    assert names == {
        "TrendPullback_Long",
        "TrendPullback_Short",
        "MeanRev_Long",
        "MeanRev_Short",
        "FundingSqueeze_Long",
        "FundingSqueeze_Short",
    }
    for spec in strategies:
        assert 1.5 <= spec.sl_atr_mult <= 2.5
        assert spec.tp_r_multiple >= 1.5
        assert spec.breakeven_trigger_r == 1.0
        assert spec.reduce_only is True


def test_strategy_spec_rejects_unsafe_exit_settings() -> None:
    with pytest.raises(ValueError, match="reduce_only"):
        StrategySpec(
            name="Bad",
            family="TREND_PULLBACK",
            side="LONG",
            allowed_regime=Regime.TRENDING,
            sl_atr_mult=2.0,
            tp_r_multiple=2.0,
            time_stop_bars=6,
            reduce_only=False,
        )
    with pytest.raises(ValueError, match="tp_r_multiple"):
        StrategySpec(
            name="Bad",
            family="TREND_PULLBACK",
            side="LONG",
            allowed_regime=Regime.TRENDING,
            sl_atr_mult=2.0,
            tp_r_multiple=1.2,
            time_stop_bars=6,
        )


def test_evaluate_strategy_signal_respects_active_regime() -> None:
    by_name = {s.name: s for s in build_default_strategies()}
    row = {
        "close": 100.0,
        "ema_20": 100.2,
        "ema_50": 98.0,
        "atr_14": 2.0,
        "funding_pct_180d": 0.5,
    }
    # Wrong regime returns None.
    assert (
        evaluate_strategy_signal(by_name["TrendPullback_Long"], row, Regime.RANGING, 100.0) is None
    )
    # Matching regime generates Long signal with SL=95, TP=115, BE=105, reduce_only=True.
    sig = evaluate_strategy_signal(by_name["TrendPullback_Long"], row, Regime.TRENDING, 100.0)
    assert sig is not None
    assert sig.stop_loss == pytest.approx(95.0)
    assert sig.take_profit == pytest.approx(115.0)
    assert sig.breakeven_trigger_price == pytest.approx(105.0)
    assert sig.reduce_only is True


def test_funding_squeeze_and_mean_rev_require_confirmation() -> None:
    import dataclasses

    by_name = {
        s.name: dataclasses.replace(s, enabled=True) for s in build_default_strategies()
    }

    rally_row = {
        "close": 105.0,
        "ema_20": 100.0,
        "ema_50": 95.0,
        "atr_14": 2.0,
        "funding_pct_180d": 0.95,
        "rsi_14": 65.0,
    }
    # Do not short runaway rally even when funding percentile > 90%.
    assert (
        evaluate_strategy_signal(
            by_name["FundingSqueeze_Short"], rally_row, Regime.FUNDING_EXTREME, 105.0
        )
        is None
    )

    turning_down = dict(rally_row, close=99.0)
    assert (
        evaluate_strategy_signal(
            by_name["FundingSqueeze_Short"], turning_down, Regime.FUNDING_EXTREME, 99.0
        )
        is not None
    )

    mild_dip = {
        "close": 98.0,
        "ema_20": 100.0,
        "ema_50": 100.0,
        "atr_14": 2.0,
        "funding_pct_180d": 0.5,
        "rsi_14": 40.0,
    }
    assert evaluate_strategy_signal(by_name["MeanRev_Long"], mild_dip, Regime.RANGING, 98.0) is None
    oversold = dict(mild_dip, rsi_14=28.0)
    assert (
        evaluate_strategy_signal(by_name["MeanRev_Long"], oversold, Regime.RANGING, 98.0)
        is not None
    )
