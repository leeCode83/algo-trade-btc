"""High-Water Mark (HWM) Ratchet compounding logic (todo 4.4)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("config/default.yaml")
MIN_RESERVE_RATIO = 0.30
MAX_RESERVE_RATIO = 0.50
DEFAULT_RESERVE_RATIO = 0.40


@dataclass(frozen=True)
class HwmRatchetState:
    """Tracks HWM peak, active working capital, and locked profit reserve."""

    hwm_equity: float
    working_capital: float
    reserve_capital: float = 0.0

    def __post_init__(self) -> None:
        if self.hwm_equity <= 0:
            raise ValueError(f"hwm_equity must be > 0, got {self.hwm_equity}")
        if self.working_capital < 0:
            raise ValueError(f"working_capital must be >= 0, got {self.working_capital}")
        if self.reserve_capital < 0:
            raise ValueError(f"reserve_capital must be >= 0, got {self.reserve_capital}")


def apply_hwm_ratchet(
    state: HwmRatchetState,
    current_equity: float,
    *,
    reserve_ratio: float = DEFAULT_RESERVE_RATIO,
) -> HwmRatchetState:
    """Update working and reserve capital using HWM Ratchet compounding.

    - Below or equal to HWM: 0% profit skimmed (never erode recovery capital).
    - Above HWM: skim 30%-50% of the *new excess* to reserve, compound the rest.
    """
    if not (MIN_RESERVE_RATIO <= reserve_ratio <= MAX_RESERVE_RATIO):
        raise ValueError(
            f"reserve_ratio must be in [{MIN_RESERVE_RATIO}, {MAX_RESERVE_RATIO}], "
            f"got {reserve_ratio}"
        )
    if current_equity < 0:
        raise ValueError(f"current_equity must be >= 0, got {current_equity}")

    if current_equity <= state.hwm_equity:
        return state

    excess = current_equity - state.hwm_equity
    added_reserve = excess * reserve_ratio
    added_working = excess - added_reserve
    return HwmRatchetState(
        hwm_equity=current_equity,
        working_capital=state.working_capital + added_working,
        reserve_capital=state.reserve_capital + added_reserve,
    )


def step_hwm_ratchet_trade(
    state: HwmRatchetState,
    pnl_usd: float,
    *,
    reserve_ratio: float = DEFAULT_RESERVE_RATIO,
) -> HwmRatchetState:
    """Apply one closed trade's USD PnL and update HWM ratchet without double-skimming.

    Losses and recoveries below ``state.hwm_equity`` modify ``working_capital`` with 0%
    skim; only new equity above ``state.hwm_equity`` splits profit into reserve/working.
    """
    new_working = max(0.0, state.working_capital + pnl_usd)
    new_total = new_working + state.reserve_capital
    if new_total <= state.hwm_equity:
        return HwmRatchetState(
            hwm_equity=state.hwm_equity,
            working_capital=new_working,
            reserve_capital=state.reserve_capital,
        )

    # Rebase working_capital to the prior HWM equity level so recovery up to HWM is 0% skimmed.
    prior_hwm_working = max(0.0, state.hwm_equity - state.reserve_capital)
    at_hwm = HwmRatchetState(
        hwm_equity=state.hwm_equity,
        working_capital=prior_hwm_working,
        reserve_capital=state.reserve_capital,
    )
    return apply_hwm_ratchet(at_hwm, new_total, reserve_ratio=reserve_ratio)


def load_hwm_reserve_ratio(config_path: Path = DEFAULT_CONFIG_PATH) -> float:
    """Load and validate ``risk.hwm_reserve_ratio`` from YAML config."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    ratio = float((raw.get("risk") or {}).get("hwm_reserve_ratio", DEFAULT_RESERVE_RATIO))
    if not (MIN_RESERVE_RATIO <= ratio <= MAX_RESERVE_RATIO):
        raise ValueError(
            f"hwm_reserve_ratio must be in [{MIN_RESERVE_RATIO}, {MAX_RESERVE_RATIO}], got {ratio}"
        )
    return ratio
