"""Isolated margin and leverage guardrails for Lighter accounts."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import lighter
import yaml
from dotenv import load_dotenv

from algo_trade_btc.execution.market_specs import DEFAULT_CONFIG_PATH, fetch_market_spec
from algo_trade_btc.risk.limits import HARD_MAX_LEVERAGE as _RISK_HARD_MAX_LEVERAGE
from algo_trade_btc.risk.limits import compute_optimal_leverage

HARD_MAX_LEVERAGE = int(_RISK_HARD_MAX_LEVERAGE)
DEFAULT_LONG_LEVERAGE = 5
ISOLATED_MARGIN_MODE = lighter.SignerClient.ISOLATED_MARGIN_MODE


@dataclass(frozen=True)
class MarginSettings:
    """Runtime settings required to enforce isolated margin and leverage."""

    base_url: str
    account_index: int
    api_key_index: int
    api_private_key: str = field(repr=False)
    symbol: str
    margin_mode: int
    leverage: int
    max_leverage: int = HARD_MAX_LEVERAGE


def validate_margin_settings(
    margin_mode: int,
    leverage: int,
    *,
    max_leverage: int = HARD_MAX_LEVERAGE,
) -> None:
    """Fail loudly if margin mode is not Isolated or leverage exceeds safe caps."""
    if margin_mode != ISOLATED_MARGIN_MODE:
        raise ValueError(
            f"Only Isolated Margin (margin_mode={ISOLATED_MARGIN_MODE}) is allowed, "
            f"got margin_mode={margin_mode}"
        )
    effective_cap = min(max_leverage, HARD_MAX_LEVERAGE)
    if isinstance(leverage, bool) or not isinstance(leverage, int):
        raise ValueError(f"leverage must be an integer, got {leverage!r}")
    if leverage < 1 or leverage > effective_cap:
        raise ValueError(
            f"leverage={leverage}x violates safe bounds [1x, {effective_cap}x]"
        )


def compute_margin_fraction(leverage: int) -> int:
    """Compute Lighter initial margin fraction in basis points (e.g. 3x -> 3333)."""
    if isinstance(leverage, bool) or not isinstance(leverage, int) or leverage < 1:
        raise ValueError(f"leverage must be a positive integer, got {leverage!r}")
    # Matches lighter.SignerClient.update_leverage: int(10_000 / leverage).
    return int(10_000 / leverage)


def _leverage_from_imf(raw_imf: Any) -> float:
    imf = float(raw_imf)
    if imf <= 0:
        raise ValueError(f"initial_margin_fraction must be > 0, got {raw_imf!r}")
    # Account API may report IMF as percentage (e.g. "33.33") or basis points (e.g. 3333).
    scale = 100.0 if imf <= 100.0 else 10_000.0
    return scale / imf


def verify_position_margin(
    account_response: Any,
    market_id: int,
    *,
    max_leverage: float = HARD_MAX_LEVERAGE,
) -> dict[str, Any]:
    """Verify via API read-back that ``market_id`` uses Isolated Margin and safe leverage."""
    accounts = getattr(account_response, "accounts", None) or []
    if not accounts:
        raise RuntimeError(
            f"Account read-back returned no accounts while verifying market_id={market_id}"
        )

    positions = getattr(accounts[0], "positions", None) or []
    matched = [pos for pos in positions if int(pos.market_id) == int(market_id)]
    if not matched:
        seen = sorted(int(pos.market_id) for pos in positions)
        raise RuntimeError(
            f"Market market_id={market_id} not found in account read-back positions. "
            f"Seen market_ids={seen}"
        )

    pos = matched[0]
    margin_mode = int(pos.margin_mode)
    raw_imf = pos.initial_margin_fraction
    leverage = _leverage_from_imf(raw_imf)

    if margin_mode != ISOLATED_MARGIN_MODE:
        raise RuntimeError(
            f"Read-back safety check failed for market_id={market_id}: "
            f"expected margin_mode={ISOLATED_MARGIN_MODE} (Isolated), got {margin_mode}"
        )
    effective_cap = min(float(max_leverage), float(HARD_MAX_LEVERAGE))
    # Allow tiny rounding tolerance from integer basis-point fraction (e.g. 10000/3333 = 3.0003).
    if leverage > effective_cap + 0.05:
        raise RuntimeError(
            f"Read-back safety check failed for market_id={market_id}: "
            f"leverage={leverage:.2f}x exceeds cap {effective_cap:.2f}x "
            f"(initial_margin_fraction={raw_imf!r})"
        )

    return {
        "market_id": int(pos.market_id),
        "symbol": str(getattr(pos, "symbol", "")),
        "margin_mode": margin_mode,
        "initial_margin_fraction": str(raw_imf),
        "leverage": round(leverage, 4),
    }


def load_margin_settings(config_path: Path = DEFAULT_CONFIG_PATH) -> MarginSettings:
    """Load credentials from ``.env`` and risk bounds from YAML config."""
    load_dotenv()
    base_url = os.getenv("LIGHTER_BASE_URL", "").strip().rstrip("/")
    account_index_raw = os.getenv("LIGHTER_ACCOUNT_INDEX", "").strip()
    api_key_index_raw = os.getenv("LIGHTER_API_KEY_INDEX", "").strip()
    api_private_key = os.getenv("LIGHTER_API_PRIVATE_KEY", "").strip()

    missing = [
        name
        for name, val in (
            ("LIGHTER_BASE_URL", base_url),
            ("LIGHTER_ACCOUNT_INDEX", account_index_raw),
            ("LIGHTER_API_KEY_INDEX", api_key_index_raw),
            ("LIGHTER_API_PRIVATE_KEY", api_private_key),
        )
        if not val
    ]
    if missing:
        raise ValueError(f"Missing required environment variables in .env: {missing}")

    raw_cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    market_cfg = raw_cfg.get("market") or {}
    risk_cfg = raw_cfg.get("risk") or {}

    symbol = str(market_cfg.get("symbol", "")).strip()
    margin_mode = int(market_cfg.get("margin_mode", ISOLATED_MARGIN_MODE))
    max_leverage_long = int(risk_cfg.get("max_leverage_long", DEFAULT_LONG_LEVERAGE))
    max_leverage_short = int(risk_cfg.get("max_leverage_short", DEFAULT_LONG_LEVERAGE))
    dynamic_cap = int(risk_cfg.get("dynamic_leverage_cap", HARD_MAX_LEVERAGE))
    if max_leverage_long > HARD_MAX_LEVERAGE or max_leverage_short > HARD_MAX_LEVERAGE:
        raise ValueError(
            f"Configured leverage (long={max_leverage_long}x, short={max_leverage_short}x) "
            f"exceeds HARD_MAX_LEVERAGE={HARD_MAX_LEVERAGE}x"
        )
    if dynamic_cap > HARD_MAX_LEVERAGE or dynamic_cap < 1:
        raise ValueError(
            f"dynamic_leverage_cap={dynamic_cap}x violates safe bounds [1x, {HARD_MAX_LEVERAGE}x]"
        )
    # Default startup leverage uses safe Long cap (5x); max_leverage caps dynamic sizing (<= 8x).
    safe_leverage = min(max_leverage_long, max_leverage_short, HARD_MAX_LEVERAGE)

    if not symbol:
        raise ValueError(f"market.symbol is missing in config file: {config_path}")

    return MarginSettings(
        base_url=base_url,
        account_index=int(account_index_raw),
        api_key_index=int(api_key_index_raw),
        api_private_key=api_private_key,
        symbol=symbol,
        margin_mode=margin_mode,
        leverage=safe_leverage,
        max_leverage=dynamic_cap,
    )


def resolve_trade_margin_settings(
    base_settings: MarginSettings,
    *,
    risk_fraction: float,
    sl_distance_pct: float,
    max_margin_share: float = 0.50,
    min_buffer_mult: float = 2.0,
) -> MarginSettings:
    """Return validated trade-level ``MarginSettings`` using dynamic ``L_optimal`` <= 8x."""
    optimal_lev = compute_optimal_leverage(
        risk_fraction=risk_fraction,
        sl_distance_pct=sl_distance_pct,
        max_margin_share=max_margin_share,
        min_buffer_mult=min_buffer_mult,
        leverage_cap=min(base_settings.max_leverage, HARD_MAX_LEVERAGE),
    )
    validate_margin_settings(
        base_settings.margin_mode,
        optimal_lev,
        max_leverage=base_settings.max_leverage,
    )
    return MarginSettings(
        base_url=base_settings.base_url,
        account_index=base_settings.account_index,
        api_key_index=base_settings.api_key_index,
        api_private_key=base_settings.api_private_key,
        symbol=base_settings.symbol,
        margin_mode=base_settings.margin_mode,
        leverage=optimal_lev,
        max_leverage=min(base_settings.max_leverage, HARD_MAX_LEVERAGE),
    )


async def enforce_isolated_leverage(settings: MarginSettings) -> dict[str, Any]:
    """Set Isolated Margin and leverage on Lighter, then verify via API read-back."""
    validate_margin_settings(
        settings.margin_mode,
        settings.leverage,
        max_leverage=settings.max_leverage,
    )
    spec = await fetch_market_spec(base_url=settings.base_url, symbol=settings.symbol)
    fraction = compute_margin_fraction(settings.leverage)

    signer_client = lighter.SignerClient(
        url=settings.base_url,
        account_index=settings.account_index,
        api_private_keys={settings.api_key_index: settings.api_private_key},
    )
    api_client = lighter.ApiClient(lighter.Configuration(host=settings.base_url))
    try:
        # lighter-sdk 1.3.2 check_client() compares legacy 40-hex Schnorr pubkeys even for valid
        # 64-hex ECDSA keys; let update_leverage + server signature verification confirm the key.
        _tx_info, tx_resp, update_err = await signer_client.update_leverage(
            market_index=spec.market_id,
            margin_mode=settings.margin_mode,
            leverage=settings.leverage,
            api_key_index=settings.api_key_index,
        )
        if update_err is not None:
            raise RuntimeError(
                f"update_leverage failed for market_id={spec.market_id} "
                f"(margin_mode={settings.margin_mode}, leverage={settings.leverage}x, "
                f"fraction={fraction}): {update_err}"
            )

        # Give the rollup state a brief moment to reflect the signed leverage update.
        await asyncio.sleep(1.5)
        account_api = lighter.AccountApi(api_client)
        account_response = await account_api.account(
            by="index",
            value=str(settings.account_index),
            active_only=False,
        )
        verified = verify_position_margin(
            account_response,
            market_id=spec.market_id,
            max_leverage=settings.max_leverage,
        )
        verified["tx_code"] = getattr(tx_resp, "code", None)
        verified["tx_hash"] = getattr(tx_resp, "tx_hash", None)
        verified["requested_fraction"] = fraction
        return verified
    finally:
        await signer_client.close()
        await api_client.close()


def main() -> None:
    """Apply and verify Isolated Margin + safe leverage on the configured Lighter account."""
    settings = load_margin_settings()
    result = asyncio.run(enforce_isolated_leverage(settings))
    print(
        f"VERIFIED symbol={result['symbol']} market_id={result['market_id']} "
        f"margin_mode={result['margin_mode']} leverage={result['leverage']}x "
        f"initial_margin_fraction={result['initial_margin_fraction']} "
        f"requested_fraction={result['requested_fraction']} "
        f"tx_code={result['tx_code']}"
    )


if __name__ == "__main__":
    main()
