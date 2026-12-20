"""Dynamic Lighter market metadata loader for startup configuration."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import lighter
import yaml
from dotenv import load_dotenv

DEFAULT_CONFIG_PATH = Path("config/default.yaml")


@dataclass(frozen=True)
class MarketSpec:
    """Normalized metadata for a single active perpetual market."""

    symbol: str
    market_id: int
    price_decimals: int
    size_decimals: int
    price_step: Decimal
    amount_step: Decimal
    min_base_amount: Decimal
    min_quote_amount: Decimal
    market_type: str
    status: str


def _step_from_decimals(decimals: int) -> Decimal:
    # Derive tick/lot step directly from exchange decimals so precision stays dynamic.
    if decimals < 0:
        raise ValueError(f"decimals must be non-negative, got {decimals}")
    return Decimal(10) ** -decimals


def select_perp_market_spec(details: Any, symbol: str) -> MarketSpec:
    """Select and validate one active perpetual market matching ``symbol``."""
    target = symbol.strip().upper()
    if not target:
        raise ValueError("symbol must be a non-empty string")

    entries = getattr(details, "order_book_details", None) or []
    active_perp_symbols = sorted(
        {
            str(entry.symbol).upper()
            for entry in entries
            if str(entry.market_type).lower() == "perp"
            and str(entry.status).lower() == "active"
        }
    )

    matches = [
        entry
        for entry in entries
        if str(entry.symbol).upper() == target
        and str(entry.market_type).lower() == "perp"
        and str(entry.status).lower() == "active"
    ]

    if not matches:
        raise ValueError(
            f"Active perpetual market '{target}' not found in orderBookDetails. "
            f"Available active perp symbols: {active_perp_symbols}"
        )
    if len(matches) > 1:
        matched_ids = [entry.market_id for entry in matches]
        raise ValueError(
            f"Ambiguous active perpetual market '{target}': matched market_ids={matched_ids}"
        )

    item = matches[0]
    price_decimals = int(item.price_decimals)
    size_decimals = int(item.size_decimals)

    return MarketSpec(
        symbol=str(item.symbol),
        market_id=int(item.market_id),
        price_decimals=price_decimals,
        size_decimals=size_decimals,
        price_step=_step_from_decimals(price_decimals),
        amount_step=_step_from_decimals(size_decimals),
        min_base_amount=Decimal(str(item.min_base_amount)),
        min_quote_amount=Decimal(str(item.min_quote_amount)),
        market_type=str(item.market_type),
        status=str(item.status),
    )


async def fetch_market_spec(base_url: str, symbol: str) -> MarketSpec:
    """Fetch live perpetual metadata from Lighter ``/api/v1/orderBookDetails``."""
    clean_url = base_url.strip().rstrip("/")
    if not clean_url:
        raise ValueError("base_url must be a non-empty URL")

    configuration = lighter.Configuration(host=clean_url)
    try:
        async with lighter.ApiClient(configuration) as api_client:
            order_api = lighter.OrderApi(api_client)
            details = await order_api.order_book_details(filter="perp")
    except Exception as exc:
        raise RuntimeError(
            f"Failed to fetch orderBookDetails from base_url={clean_url!r} "
            f"for symbol={symbol!r}: {exc}"
        ) from exc

    return select_perp_market_spec(details, symbol)


def load_startup_config(config_path: Path = DEFAULT_CONFIG_PATH) -> tuple[str, str]:
    """Load ``(base_url, symbol)`` from ``.env`` and YAML config without hardcoded secrets."""
    load_dotenv()
    base_url = os.getenv("LIGHTER_BASE_URL", "").strip()
    if not base_url:
        raise ValueError(
            "LIGHTER_BASE_URL is missing. Set it in your local .env file before startup."
        )

    raw_config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    symbol = str((raw_config.get("market") or {}).get("symbol", "")).strip()
    if not symbol:
        raise ValueError(f"market.symbol is missing in config file: {config_path}")

    return base_url, symbol


def main() -> None:
    """Fetch and print the configured active perpetual market specification."""
    base_url, symbol = load_startup_config()
    spec = asyncio.run(fetch_market_spec(base_url=base_url, symbol=symbol))
    print(
        f"symbol={spec.symbol} market_id={spec.market_id} market_type={spec.market_type} "
        f"status={spec.status} price_decimals={spec.price_decimals} "
        f"size_decimals={spec.size_decimals} price_step={spec.price_step} "
        f"amount_step={spec.amount_step} min_base_amount={spec.min_base_amount} "
        f"min_quote_amount={spec.min_quote_amount}"
    )


if __name__ == "__main__":
    main()
