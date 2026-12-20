"""Hard pre-trade limits for leverage, isolated margin, and liquidation buffer (todo 4.2)."""

from __future__ import annotations

from typing import Literal

Side = Literal["LONG", "SHORT"]
ISOLATED_MARGIN_MODE = 1
MAX_LEVERAGE_LONG = 3.0
MAX_LEVERAGE_SHORT = 5.0


def validate_order_risk_limits(
    *,
    side: Side,
    margin_mode: int,
    leverage: float,
    position_margin_usd: float,
    free_balance_usd: float,
    entry_price: float,
    stop_loss_price: float,
    liquidation_price: float,
    max_margin_share: float = 0.5,
    min_buffer_mult: float = 2.0,
) -> None:
    """Enforce hard pre-trade safety bounds; raise ``ValueError`` on any violation."""
    if margin_mode != ISOLATED_MARGIN_MODE:
        raise ValueError(
            f"Only Isolated Margin (margin_mode={ISOLATED_MARGIN_MODE}) is allowed, "
            f"got {margin_mode}"
        )

    side_norm = side.upper()
    if side_norm == "LONG":
        max_lev = MAX_LEVERAGE_LONG
    elif side_norm == "SHORT":
        max_lev = MAX_LEVERAGE_SHORT
    else:
        raise ValueError(f"side must be 'LONG' or 'SHORT', got {side!r}")

    if leverage <= 0 or leverage > max_lev:
        raise ValueError(
            f"{side_norm} leverage={leverage}x exceeds hard cap {max_lev}x"
        )

    if free_balance_usd <= 0:
        raise ValueError(f"free_balance_usd must be > 0, got {free_balance_usd}")
    if position_margin_usd <= 0:
        raise ValueError(f"position_margin_usd must be > 0, got {position_margin_usd}")
    max_margin = free_balance_usd * max_margin_share
    if position_margin_usd > max_margin:
        raise ValueError(
            f"position_margin_usd ({position_margin_usd}) exceeds "
            f"{max_margin_share * 100:.1f}% of free_balance_usd ({max_margin})"
        )

    sl_dist = abs(entry_price - stop_loss_price)
    liq_dist = abs(entry_price - liquidation_price)
    if sl_dist <= 0:
        raise ValueError(
            f"Stop-Loss distance must be > 0 (entry={entry_price}, sl={stop_loss_price})"
        )
    # Liquidation must sit at least 2.0x farther than SL to absorb slippage/funding shocks.
    min_liq_dist = min_buffer_mult * sl_dist
    if liq_dist < min_liq_dist:
        raise ValueError(
            f"Liquidation buffer too small: liq_dist={liq_dist:.4f} < "
            f"{min_buffer_mult:.1f}x sl_dist ({min_liq_dist:.4f})"
        )
