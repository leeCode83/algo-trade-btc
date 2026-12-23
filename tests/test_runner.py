"""Offline unit tests for the live session runner glue (todo 7.6)."""

import asyncio
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from algo_trade_btc.execution.margin_guard import MarginSettings
from algo_trade_btc.execution.market_specs import MarketSpec
from algo_trade_btc.live import signer as signer_module
from algo_trade_btc.live.config import LiveConfig
from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter
from algo_trade_btc.live.runner import (
    _period_ms,
    build_testnet_broker,
    load_seed_datasets,
    resolve_execution_mode,
)
from algo_trade_btc.live.types import OrderIntent


class FakeSignerClient:
    """Signer-shaped double: send responses carry no order id, like the real SDK."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.create_calls: list[dict] = []

    async def create_order(self, **kwargs):
        self.create_calls.append(dict(kwargs))
        return SimpleNamespace(), SimpleNamespace(code=200, tx_hash="0x1"), None

    async def cancel_order(self, **kwargs):
        return SimpleNamespace(), SimpleNamespace(code=200, tx_hash="0x2"), None

    def create_auth_token_with_expiry(self, **kwargs):
        return "auth-token"


class BoomSignerClient:
    """Construction must never happen when a signer is injected."""

    def __init__(self, **kwargs):
        raise AssertionError("SignerClient must not be built when signer is injected")


class FlipFlopOrderApi:
    """OrderApi double: resolves the requested client id, then flips to filled."""

    def __init__(self) -> None:
        self.exchange_order_index = 9001
        self.status_polls = 0

    async def account_orders(self, **kwargs):
        client_order_index = int(str(kwargs["client_order_indexes"]).split(",")[0])
        order = SimpleNamespace(
            order_index=self.exchange_order_index,
            client_order_index=client_order_index,
            status="open",
        )
        return SimpleNamespace(orders=[order])

    async def account_active_orders(self, **kwargs):
        self.status_polls += 1
        if self.status_polls == 1:
            return SimpleNamespace(
                orders=[
                    SimpleNamespace(order_index=self.exchange_order_index, status="open")
                ]
            )
        return SimpleNamespace(orders=[])

    async def account_inactive_orders(self, **kwargs):
        return SimpleNamespace(
            orders=[
                SimpleNamespace(order_index=self.exchange_order_index, status="filled")
            ]
        )


def _spec() -> MarketSpec:
    return MarketSpec(
        symbol="BTC-PERP",
        market_id=4,
        price_decimals=1,
        size_decimals=3,
        price_step=Decimal("0.1"),
        amount_step=Decimal("0.001"),
        min_base_amount=Decimal("0.001"),
        min_quote_amount=Decimal("10"),
        market_type="perp",
        status="active",
    )


def test_build_testnet_broker_chase_fills_with_exchange_order_id(monkeypatch):
    monkeypatch.setattr(
        signer_module, "lighter", SimpleNamespace(SignerClient=FakeSignerClient)
    )
    settings = MarginSettings(
        base_url="https://testnet.zklighter.elliot.ai",
        account_index=42,
        api_key_index=3,
        api_private_key="secret",
        symbol="BTC",
        margin_mode=1,
        leverage=5,
    )
    entry_price = 100_000.0
    intent = OrderIntent(
        side="LONG",
        entry_price=entry_price,
        stop_loss=99_000.0,
        take_profit=101_000.0,
        breakeven_trigger_price=entry_price,
        r_distance=1_000.0,
        max_hold_minutes=30,
        size_base=0.002,
        leverage=3,
        created_at_ms=1_000_000,
    )

    async def mid_price_fn():
        return entry_price  # no drift: the first fill poll ends the chase

    async def instant_sleep(seconds: float) -> None:
        pass

    broker = build_testnet_broker(
        settings=settings,
        market_spec=_spec(),
        live_config=LiveConfig(),
        rate_limiter=SlidingWindowRateLimiter(max_requests=45, window_seconds=60.0),
        order_api=FlipFlopOrderApi(),
        mid_price_fn=mid_price_fn,
        now_fn=lambda: 1_000_000,
        sleep_fn=instant_sleep,
    )

    order_index = asyncio.run(broker.submit_entry_chase(intent))

    assert order_index == 9001  # resolved from the exchange, not the send response


def test_build_testnet_broker_uses_injected_signer_without_building_one(monkeypatch):
    monkeypatch.setattr(
        signer_module, "lighter", SimpleNamespace(SignerClient=BoomSignerClient)
    )

    async def mid_price_fn():
        return 100_000.0

    async def instant_sleep(seconds: float) -> None:
        pass

    signer = FakeSignerClient()
    broker = build_testnet_broker(
        settings=MarginSettings(
            base_url="https://testnet.zklighter.elliot.ai",
            account_index=42,
            api_key_index=3,
            api_private_key="secret",
            symbol="BTC",
            margin_mode=1,
            leverage=5,
        ),
        market_spec=_spec(),
        live_config=LiveConfig(),
        rate_limiter=SlidingWindowRateLimiter(max_requests=45, window_seconds=60.0),
        order_api=FlipFlopOrderApi(),
        mid_price_fn=mid_price_fn,
        now_fn=lambda: 1_000_000,
        sleep_fn=instant_sleep,
        signer=signer,
    )

    intent = OrderIntent(
        side="LONG",
        entry_price=100_000.0,
        stop_loss=99_000.0,
        take_profit=101_000.0,
        breakeven_trigger_price=100_000.0,
        r_distance=1_000.0,
        max_hold_minutes=30,
        size_base=0.002,
        leverage=3,
        created_at_ms=1_000_000,
    )
    assert asyncio.run(broker.submit_entry_chase(intent)) == 9001
    assert len(signer.create_calls) == 1  # the chase signed through the injected signer


def test_resolve_execution_mode_maps_safely():
    assert resolve_execution_mode("DRY_RUN") == "paper"
    assert resolve_execution_mode(None) == "paper"
    assert resolve_execution_mode(" dry_run ") == "paper"
    assert resolve_execution_mode("TESTNET") == "testnet"


def test_resolve_execution_mode_refuses_mainnet_and_unknown():
    with pytest.raises(ValueError, match="MAINNET is not allowed"):
        resolve_execution_mode("MAINNET")
    with pytest.raises(ValueError, match="EXECUTION_MODE"):
        resolve_execution_mode("LIVE")


def test_period_ms_and_rejections():
    assert _period_ms("1h") == 3_600_000
    assert _period_ms("4h") == 14_400_000
    with pytest.raises(ValueError, match="resolution"):
        _period_ms("15m")


def test_load_seed_datasets_reads_processed_parquet():
    processed_dir = Path("data/processed")
    if not (processed_dir / "btcusdt_perp_1h.parquet").exists():
        pytest.skip("processed parquet seed not present in this checkout")
    df_1h, funding_1h, df_4h, funding_4h = load_seed_datasets(processed_dir)
    assert not df_1h.empty and not df_4h.empty
    assert str(df_1h["timestamp"].dt.tz) == "UTC"
    assert not funding_1h.empty and not funding_4h.empty
    assert df_1h["timestamp"].is_monotonic_increasing
    # The seed must satisfy the builder's funding-coverage check (startup gate).
    assert funding_1h.index[-1] >= df_1h["timestamp"].iloc[-1]

    from algo_trade_btc.backtest.mtf_runner import MtfStrategyConfig
    from algo_trade_btc.live.context import LiveContextBuilder, RouterParams

    builder = LiveContextBuilder(
        df_1h=df_1h.iloc[-4000:],
        funding_1h=funding_1h.iloc[-4000:],
        df_4h=df_4h.iloc[-1000:],
        funding_4h=funding_4h.iloc[-1000:],
        strategy=MtfStrategyConfig(),
        router=RouterParams(),
    )
    assert builder.is_ready
