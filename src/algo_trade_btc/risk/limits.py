"""Hard pre-trade limits for leverage, isolated margin, and liquidation buffer (todo 4.2, 1.3)."""

from __future__ import annotations

import math
from typing import Literal

Side = Literal["LONG", "SHORT"]
ISOLATED_MARGIN_MODE = 1
HARD_MAX_LEVERAGE = 8.0
MAX_LEVERAGE_LONG = 5.0
MAX_LEVERAGE_SHORT = 5.0
LIGHTER_BTC_MMR = 0.012


def estimate_isolated_liquidation_price(
    *,
    side: Side,
    entry_price: float,
    leverage: float,
    mmr: float = LIGHTER_BTC_MMR,
) -> float:
    """Estimate Isolated Margin liquidation price using ``1 / leverage - mmr`` distance."""
    if entry_price <= 0:
        raise ValueError(f"entry_price must be > 0, got {entry_price}")
    if leverage <= 0:
        raise ValueError(f"leverage must be > 0, got {leverage}")
    if not (0.0 <= mmr < 1.0):
        raise ValueError(f"mmr must be in [0, 1), got {mmr}")

    liq_frac = (1.0 / leverage) - mmr
    if liq_frac <= 0:
        raise ValueError(
            f"Leverage {leverage}x leaves non-positive liquidation distance ({liq_frac:.4f})"
        )
    side_norm = side.upper()
    if side_norm == "LONG":
        return float(entry_price * (1.0 - liq_frac))
    if side_norm == "SHORT":
        return float(entry_price * (1.0 + liq_frac))
    raise ValueError(f"side must be 'LONG' or 'SHORT', got {side!r}")


def compute_optimal_leverage(
    *,
    risk_fraction: float,
    sl_distance_pct: float,
    max_margin_share: float = 0.50,
    min_buffer_mult: float = 2.0,
    mmr: float = LIGHTER_BTC_MMR,
    leverage_cap: int = int(HARD_MAX_LEVERAGE),
) -> int:
    """Compute dynamic Isolated Margin leverage ``L_optimal`` bounded by margin & liq buffer.

    - ``L_min_margin = ceil(risk_fraction / (max_margin_share * sl_distance_pct))``
    - ``L_max_safe   = floor(1 / (min_buffer_mult * sl_distance_pct + mmr))``
    - ``L_optimal    = min(min(leverage_cap, HARD_MAX_LEVERAGE), L_max_safe)``
    """
    if risk_fraction <= 0 or risk_fraction >= 1.0:
        raise ValueError(f"risk_fraction must be in (0, 1), got {risk_fraction}")
    if sl_distance_pct <= 0 or sl_distance_pct >= 1.0:
        raise ValueError(f"sl_distance_pct must be in (0, 1), got {sl_distance_pct}")
    if max_margin_share <= 0 or max_margin_share > 1.0:
        raise ValueError(f"max_margin_share must be in (0, 1], got {max_margin_share}")
    if min_buffer_mult < 1.0:
        raise ValueError(f"min_buffer_mult must be >= 1.0, got {min_buffer_mult}")
    if not (0.0 <= mmr < 1.0):
        raise ValueError(f"mmr must be in [0, 1), got {mmr}")
    if isinstance(leverage_cap, bool) or not isinstance(leverage_cap, int) or leverage_cap < 1:
        raise ValueError(f"leverage_cap must be a positive integer, got {leverage_cap!r}")

    effective_cap = min(leverage_cap, int(HARD_MAX_LEVERAGE))
    l_min_margin = math.ceil((risk_fraction / (max_margin_share * sl_distance_pct)) - 1e-12)
    l_max_safe = math.floor((1.0 / (min_buffer_mult * sl_distance_pct + mmr)) + 1e-12)
    l_optimal = min(effective_cap, l_max_safe)

    if l_optimal < l_min_margin or l_optimal < 1:
        raise ValueError(
            f"No safe leverage in [1x, {effective_cap}x] satisfies "
            f"margin<={max_margin_share * 100:.0f}% (min {l_min_margin}x) "
            f"and buffer>={min_buffer_mult:.1f}x (max {l_max_safe}x) "
            f"for sl_distance_pct={sl_distance_pct:.4f}"
        )
    return int(l_optimal)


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
    max_leverage_long: float = MAX_LEVERAGE_LONG,
    max_leverage_short: float = MAX_LEVERAGE_SHORT,
) -> None:
    """Enforce hard pre-trade safety bounds; raise ``ValueError`` on any violation."""
    if margin_mode != ISOLATED_MARGIN_MODE:
        raise ValueError(
            f"Only Isolated Margin (margin_mode={ISOLATED_MARGIN_MODE}) is allowed, "
            f"got {margin_mode}"
        )

    side_norm = side.upper()
    if side_norm == "LONG":
        max_lev = min(float(max_leverage_long), HARD_MAX_LEVERAGE)
    elif side_norm == "SHORT":
        max_lev = min(float(max_leverage_short), HARD_MAX_LEVERAGE)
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
