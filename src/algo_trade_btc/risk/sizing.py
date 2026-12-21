"""1R-based position sizing helpers (todo 4.1)."""

from __future__ import annotations

# Micro-capital Long-only override (todo-optimasi 1.1): cap initial 1R risk at 3.0%.
HARD_MAX_RISK_FRACTION = 0.03


def calculate_position_size_usd(
    *,
    equity_usd: float,
    risk_fraction: float,
    sl_distance_pct: float,
    max_risk_fraction: float = HARD_MAX_RISK_FRACTION,
) -> float:
    """Compute notional position size in USD using ``(equity * f) / sl_distance_pct``.

    Guarantees projected loss at Stop-Loss does not exceed ``max_risk_fraction`` (<= 3.0%)
    of active equity before extreme slippage.
    """
    if equity_usd <= 0:
        raise ValueError(f"equity_usd must be > 0, got {equity_usd}")
    if sl_distance_pct <= 0 or sl_distance_pct >= 1.0:
        raise ValueError(
            f"sl_distance_pct must be in (0, 1), got {sl_distance_pct}"
        )

    effective_cap = min(max_risk_fraction, HARD_MAX_RISK_FRACTION)
    if risk_fraction <= 0 or risk_fraction > effective_cap:
        raise ValueError(
            f"risk_fraction={risk_fraction} violates safe bounds (0, {effective_cap}]"
        )

    notional_usd = (equity_usd * risk_fraction) / sl_distance_pct
    return float(notional_usd)
