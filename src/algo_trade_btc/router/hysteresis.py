"""3-bar strategy-switch hysteresis lock with zero delay on emergency exits (todo 5.3)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from algo_trade_btc.router.state_machine import Regime

REQUIRED_HYSTERESIS_BARS = 3


@dataclass
class HysteresisState:
    """Tracks the currently active regime and consecutive candidate confirmation streak."""

    active_regime: Regime
    candidate_regime: Regime | None = None
    candidate_streak: int = 0


def step_hysteresis(
    state: HysteresisState,
    candidate: Regime,
    *,
    hysteresis_bars: int = REQUIRED_HYSTERESIS_BARS,
) -> Regime:
    """Advance regime confirmation by one closed 4H bar."""
    if hysteresis_bars != REQUIRED_HYSTERESIS_BARS:
        raise ValueError(
            f"hysteresis_bars must be locked to {REQUIRED_HYSTERESIS_BARS}, got {hysteresis_bars}"
        )

    if candidate == state.active_regime:
        state.candidate_regime = None
        state.candidate_streak = 0
        return state.active_regime

    if candidate == state.candidate_regime:
        state.candidate_streak += 1
    else:
        state.candidate_regime = candidate
        state.candidate_streak = 1

    if state.candidate_streak >= hysteresis_bars:
        state.active_regime = candidate
        state.candidate_regime = None
        state.candidate_streak = 0

    return state.active_regime


def apply_regime_hysteresis(
    candidates: pd.Series,
    *,
    initial_regime: Regime | None = None,
    hysteresis_bars: int = REQUIRED_HYSTERESIS_BARS,
) -> pd.Series:
    """Apply strict 3-bar confirmation to a candidate regime series."""
    if candidates.empty:
        return pd.Series([], index=candidates.index, name="active_regime", dtype="object")

    first = initial_regime if initial_regime is not None else Regime(str(candidates.iloc[0]))
    state = HysteresisState(active_regime=first)
    active: list[str] = []
    for raw in candidates:
        next_regime = step_hysteresis(
            state, Regime(str(raw)), hysteresis_bars=hysteresis_bars
        )
        active.append(next_regime.value)
    return pd.Series(active, index=candidates.index, name="active_regime")


def is_immediate_exit_required(*, stop_loss_hit: bool, kill_switch_hit: bool) -> bool:
    """Emergency exits bypass hysteresis completely (0-bar delay)."""
    return bool(stop_loss_hit or kill_switch_hit)
