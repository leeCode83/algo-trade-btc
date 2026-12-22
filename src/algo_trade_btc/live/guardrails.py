"""Five continuous position guardrails for the live engine (todo 7.4).

Each guard is a pure check returning an action so the engine can react and log
uniformly: ``warn`` (notify only), ``reduce`` (trim position 50%), ``close``
(exit 100%), ``reprotect`` (re-attach missing SL/TP), ``block`` (reject new
orders), and ``cancel`` (drop a stale entry order).
"""

from __future__ import annotations

from dataclasses import dataclass

from algo_trade_btc.live.config import GuardrailConfig


@dataclass(frozen=True)
class GuardrailAction:
    """One guardrail decision the engine must act on or log."""

    guard: str  # liq_proximity | no_tpsl | margin_usage | funding_bleed | stale_order
    severity: str  # warn | reduce | close | reprotect | block | cancel
    message: str


def check_liq_proximity(
    *,
    mark_price: float,
    liquidation_price: float,
    config: GuardrailConfig,
) -> GuardrailAction | None:
    """Escalating distance-to-liquidation check: 10% warn, 5% reduce, 2% close."""
    if mark_price <= 0 or liquidation_price <= 0:
        raise ValueError(
            f"mark_price and liquidation_price must be > 0, got {mark_price}, {liquidation_price}"
        )
    distance_pct = abs(mark_price - liquidation_price) / mark_price
    if distance_pct < config.liq_close_pct:
        return GuardrailAction(
            guard="liq_proximity",
            severity="close",
            message=(
                f"liquidation distance {distance_pct:.2%} < close threshold "
                f"{config.liq_close_pct:.2%}"
            ),
        )
    if distance_pct < config.liq_reduce_pct:
        return GuardrailAction(
            guard="liq_proximity",
            severity="reduce",
            message=(
                f"liquidation distance {distance_pct:.2%} < reduce threshold "
                f"{config.liq_reduce_pct:.2%}"
            ),
        )
    if distance_pct < config.liq_warn_pct:
        return GuardrailAction(
            guard="liq_proximity",
            severity="warn",
            message=f"liquidation distance {distance_pct:.2%} below warning level",
        )
    return None


def check_no_tpsl(
    *,
    missing_since_ms: int | None,
    now_ms: int,
    config: GuardrailConfig,
) -> GuardrailAction | None:
    """Flag a position whose SL/TP pair has been missing longer than the max window."""
    if missing_since_ms is None:
        return None
    if now_ms < missing_since_ms:
        raise ValueError(
            f"now_ms ({now_ms}) is before missing_since_ms ({missing_since_ms})"
        )
    missing_s = (now_ms - missing_since_ms) / 1000.0
    if missing_s > config.no_tpsl_max_s:
        return GuardrailAction(
            guard="no_tpsl",
            severity="reprotect",
            message=(
                f"SL/TP missing for {missing_s:.0f}s > {config.no_tpsl_max_s:.0f}s; "
                "re-attach or close"
            ),
        )
    return None


def check_margin_usage(
    *,
    margin_used_usdc: float,
    equity_usdc: float,
    config: GuardrailConfig,
) -> GuardrailAction | None:
    """Block new orders when used margin exceeds the share-of-equity ceiling."""
    if equity_usdc <= 0:
        raise ValueError(f"equity_usdc must be > 0, got {equity_usdc}")
    if margin_used_usdc < 0:
        raise ValueError(f"margin_used_usdc must be >= 0, got {margin_used_usdc}")
    usage = margin_used_usdc / equity_usdc
    if usage > config.margin_block_pct:
        return GuardrailAction(
            guard="margin_usage",
            severity="block",
            message=f"margin usage {usage:.2%} > {config.margin_block_pct:.2%}; new orders blocked",
        )
    return None


def check_funding_bleed(
    *,
    projected_funding_1h_usdc: float,
    r_usdc: float,
    config: GuardrailConfig,
) -> GuardrailAction | None:
    """Trim when projected funding cost exceeds a fraction of 1R in dollars."""
    if r_usdc <= 0:
        raise ValueError(f"r_usdc must be > 0, got {r_usdc}")
    bleed_ratio = abs(projected_funding_1h_usdc) / r_usdc
    if bleed_ratio > config.funding_bleed_r:
        return GuardrailAction(
            guard="funding_bleed",
            severity="reduce",
            message=(
                f"projected funding {abs(projected_funding_1h_usdc):.4f} USDC/h is "
                f"{bleed_ratio:.2%} of 1R > {config.funding_bleed_r:.2%}; trim position"
            ),
        )
    return None


def check_stale_order(
    *,
    order_price: float,
    mid_price: float,
    created_at_ms: int,
    now_ms: int,
    config: GuardrailConfig,
) -> GuardrailAction | None:
    """Cancel hanging entry limits that drifted too far or lived too long."""
    if order_price <= 0 or mid_price <= 0:
        raise ValueError(
            f"order_price and mid_price must be > 0, got {order_price}, {mid_price}"
        )
    if now_ms < created_at_ms:
        raise ValueError(f"now_ms ({now_ms}) is before created_at_ms ({created_at_ms})")
    distance_pct = abs(order_price - mid_price) / mid_price
    age_hours = (now_ms - created_at_ms) / 3_600_000.0
    if (
        distance_pct > config.stale_order_distance_pct
        or age_hours > config.stale_order_max_age_hours
    ):
        return GuardrailAction(
            guard="stale_order",
            severity="cancel",
            message=(
                f"order at {order_price} is {distance_pct:.2%} from mid {mid_price} and "
                f"{age_hours:.1f}h old; cancel"
            ),
        )
    return None


def evaluate_position_guardrails(
    *,
    liquidation_price: float,
    sl_missing_since_ms: int | None,
    margin_used_usdc: float,
    equity_usdc: float,
    projected_funding_1h_usdc: float,
    r_usdc: float,
    now_ms: int,
    config: GuardrailConfig,
    mark_price: float,
) -> list[GuardrailAction]:
    """Run every position-level guard; order carries escalation priority."""
    actions: list[GuardrailAction] = []
    liq = check_liq_proximity(
        mark_price=mark_price, liquidation_price=liquidation_price, config=config
    )
    if liq is not None and liq.severity in ("close", "reduce"):
        actions.append(liq)
    no_tpsl = check_no_tpsl(
        missing_since_ms=sl_missing_since_ms, now_ms=now_ms, config=config
    )
    if no_tpsl is not None:
        actions.append(no_tpsl)
    margin = check_margin_usage(
        margin_used_usdc=margin_used_usdc, equity_usdc=equity_usdc, config=config
    )
    if margin is not None:
        actions.append(margin)
    bleed = check_funding_bleed(
        projected_funding_1h_usdc=projected_funding_1h_usdc,
        r_usdc=r_usdc,
        config=config,
    )
    if bleed is not None:
        actions.append(bleed)
    if liq is not None and liq.severity == "warn":
        actions.append(liq)
    return actions
