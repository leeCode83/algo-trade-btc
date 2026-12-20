"""Step-down drawdown risk throttle (todo 4.5)."""

from __future__ import annotations


def compute_drawdown_pct(current_equity: float, hwm_equity: float) -> float:
    """Compute non-negative fractional drawdown from High-Water Mark (e.g. 0.12 = 12%)."""
    if hwm_equity <= 0:
        raise ValueError(f"hwm_equity must be > 0, got {hwm_equity}")
    if current_equity < 0:
        raise ValueError(f"current_equity must be >= 0, got {current_equity}")
    if current_equity >= hwm_equity:
        return 0.0
    return float((hwm_equity - current_equity) / hwm_equity)


def drawdown_risk_multiplier(drawdown_pct: float) -> float:
    """Return automatic risk multiplier for a fractional drawdown value.

    - DD < 5%         -> 1.00x
    - 5% <= DD < 10%  -> 0.75x
    - 10% <= DD < 15% -> 0.50x
    - DD >= 15%       -> 0.00x (hard stop: zero new entries)
    """
    if drawdown_pct < 0:
        raise ValueError(f"drawdown_pct must be >= 0, got {drawdown_pct}")
    if drawdown_pct < 0.05:
        return 1.00
    if drawdown_pct < 0.10:
        return 0.75
    if drawdown_pct < 0.15:
        return 0.50
    return 0.00
