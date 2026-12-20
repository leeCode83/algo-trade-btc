"""Deterministic market regime router and state machine module."""

from algo_trade_btc.router.hysteresis import (
    REQUIRED_HYSTERESIS_BARS,
    HysteresisState,
    apply_regime_hysteresis,
    is_immediate_exit_required,
    step_hysteresis,
)
from algo_trade_btc.router.sensors import compute_regime_sensors
from algo_trade_btc.router.state_machine import (
    REGIME_TO_STRATEGY,
    Regime,
    classify_regime_bar,
    classify_regime_series,
)

__all__ = [
    "REGIME_TO_STRATEGY",
    "REQUIRED_HYSTERESIS_BARS",
    "HysteresisState",
    "Regime",
    "apply_regime_hysteresis",
    "classify_regime_bar",
    "classify_regime_series",
    "compute_regime_sensors",
    "is_immediate_exit_required",
    "step_hysteresis",
]
