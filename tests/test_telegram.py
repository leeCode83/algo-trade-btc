"""Offline unit tests for the optional Telegram notifier (todo 7.4)."""

import pytest

from algo_trade_btc.live.telegram import TelegramNotifier


def test_notifier_is_disabled_without_credentials(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    notifier = TelegramNotifier()
    assert notifier.enabled is False
    assert notifier.send("hello") is False  # no-op, never touches the network


def test_notifier_reads_credentials_from_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")

    notifier = TelegramNotifier()
    assert notifier.enabled is True
