"""Exact integer scaling helpers for Lighter order prices and sizes."""

from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

from algo_trade_btc.execution.market_specs import MarketSpec

NumericInput = Decimal | int | str | float


def _to_positive_decimal(value: NumericInput, field_name: str) -> Decimal:
    # Convert floats via str() to avoid binary precision drift (e.g. 90000.3 * 10 -> 900002).
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a numeric value, not bool")
    try:
        dec = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid {field_name}={value!r}: {exc}") from exc

    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    if dec <= 0:
        raise ValueError(f"{field_name} must be strictly positive, got {dec}")
    return dec


def _scale_to_int(value: Decimal, decimals: int, rounding: str, field_name: str) -> int:
    if decimals < 0:
        raise ValueError(f"decimals must be non-negative, got {decimals}")
    scaled = (value * (Decimal(10) ** decimals)).quantize(Decimal("1"), rounding=rounding)
    result = int(scaled)
    if result <= 0:
        raise ValueError(
            f"Scaled {field_name} must be > 0 after rounding "
            f"(value={value}, decimals={decimals}, rounding={rounding})"
        )
    return result


def scale_price(
    price: NumericInput,
    spec: MarketSpec,
    *,
    rounding: str = ROUND_HALF_UP,
) -> int:
    """Scale a human-readable price into Lighter's integer price unit."""
    dec_price = _to_positive_decimal(price, "price")
    return _scale_to_int(dec_price, spec.price_decimals, rounding, "price")


def scale_size(
    size: NumericInput,
    spec: MarketSpec,
    *,
    rounding: str = ROUND_DOWN,
    enforce_min: bool = True,
) -> int:
    """Scale a base asset size into Lighter's integer size unit.

    Defaults to ROUND_DOWN so rounding never increases position risk above 1R.
    """
    dec_size = _to_positive_decimal(size, "size")
    scaled_int = _scale_to_int(dec_size, spec.size_decimals, rounding, "size")
    if enforce_min:
        rounded_size = unscale_size(scaled_int, spec)
        if rounded_size < spec.min_base_amount:
            raise ValueError(
                f"Rounded size {rounded_size} is below min_base_amount "
                f"{spec.min_base_amount} for {spec.symbol}"
            )
    return scaled_int


def unscale_price(scaled_price: int, spec: MarketSpec) -> Decimal:
    """Convert Lighter's integer price unit back to an exact Decimal price."""
    if isinstance(scaled_price, bool) or not isinstance(scaled_price, int) or scaled_price <= 0:
        raise ValueError(f"scaled_price must be a positive int, got {scaled_price!r}")
    return Decimal(scaled_price) * (Decimal(10) ** -spec.price_decimals)


def unscale_size(scaled_size: int, spec: MarketSpec) -> Decimal:
    """Convert Lighter's integer size unit back to an exact Decimal base size."""
    if isinstance(scaled_size, bool) or not isinstance(scaled_size, int) or scaled_size <= 0:
        raise ValueError(f"scaled_size must be a positive int, got {scaled_size!r}")
    return Decimal(scaled_size) * (Decimal(10) ** -spec.size_decimals)


def validate_min_order_constraints(
    raw_notional_usd: NumericInput,
    entry_price: NumericInput,
    spec: MarketSpec,
) -> tuple[int, Decimal]:
    """Scale raw USD notional into Lighter base lots and enforce min base & quote limits."""
    dec_notional = _to_positive_decimal(raw_notional_usd, "raw_notional_usd")
    dec_price = _to_positive_decimal(entry_price, "entry_price")
    raw_base = dec_notional / dec_price
    scaled_size = scale_size(raw_base, spec, rounding=ROUND_DOWN, enforce_min=True)
    actual_base = unscale_size(scaled_size, spec)
    actual_notional = actual_base * dec_price
    if actual_notional < spec.min_quote_amount:
        raise ValueError(
            f"Order notional {actual_notional:.4f} USDC is below min_quote_amount "
            f"{spec.min_quote_amount} for {spec.symbol}"
        )
    return scaled_size, actual_notional
