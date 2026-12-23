"""Testnet-only ``SignerClient`` factory (todo 7.2).

Reuses ``MarginSettings`` from ``execution/margin_guard.py`` (todo 1.5) and the
same constructor shape as ``enforce_isolated_leverage``. The Testnet host check
exists because EXECUTION_MODE=TESTNET with a Mainnet URL would sign real-money
orders; refusing here keeps that impossible before any signing happens.
"""

from __future__ import annotations

import lighter

from algo_trade_btc.execution.margin_guard import MarginSettings


def build_testnet_signer(settings: MarginSettings) -> lighter.SignerClient:
    """Build a ``SignerClient`` pointed at the configured Testnet host."""
    if "testnet" not in settings.base_url.lower():
        raise ValueError(
            f"build_testnet_signer refuses non-Testnet base_url={settings.base_url!r}: "
            "only Testnet signing is wired (todo 7.2); Mainnet needs the Kelompok 8 gate"
        )
    return lighter.SignerClient(
        url=settings.base_url,
        account_index=settings.account_index,
        api_private_keys={settings.api_key_index: settings.api_private_key},
    )
