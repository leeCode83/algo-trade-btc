"""High-Water Mark (HWM) Ratchet compounding logic (todo 4.4)."""

from __future__ import annotations

from dataclasses import dataclass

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
