"""Offline unit tests for the Testnet-only signer factory (todo 7.2)."""

from types import SimpleNamespace

import pytest

from algo_trade_btc.execution.margin_guard import MarginSettings
from algo_trade_btc.live import signer as signer_module


class FakeSignerClient:
    """Stands in for lighter.SignerClient at the module boundary."""

    def __init__(self, **kwargs):
        self.url = kwargs["url"]
        self.account_index = kwargs["account_index"]
        self.api_private_keys = kwargs["api_private_keys"]


def _settings(base_url: str = "https://testnet.zklighter.elliot.ai") -> MarginSettings:
    return MarginSettings(
        base_url=base_url,
        account_index=42,
        api_key_index=3,
        api_private_key="secret-key-never-log",
        symbol="BTC",
        margin_mode=1,
        leverage=5,
    )


def test_build_testnet_signer_uses_margin_settings_credentials(monkeypatch):
    monkeypatch.setattr(signer_module, "lighter", SimpleNamespace(SignerClient=FakeSignerClient))

    signer = signer_module.build_testnet_signer(_settings())

    assert signer.url == "https://testnet.zklighter.elliot.ai"
    assert signer.account_index == 42
    assert signer.api_private_keys == {3: "secret-key-never-log"}


def test_build_testnet_signer_refuses_mainnet_url(monkeypatch):
    monkeypatch.setattr(signer_module, "lighter", SimpleNamespace(SignerClient=FakeSignerClient))

    with pytest.raises(ValueError, match="Testnet"):
        signer_module.build_testnet_signer(_settings("https://mainnet.zklighter.elliot.ai"))
