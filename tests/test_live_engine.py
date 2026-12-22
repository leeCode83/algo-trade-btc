"""Offline unit tests for the live engine orchestrator (todo 7.4-7.6)."""

import asyncio
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algo_trade_btc.backtest.mtf_runner import Breakout4HConfig, MtfStrategyConfig
from algo_trade_btc.live.config import LiveConfig
from algo_trade_btc.live.context import LiveContextBuilder, RouterParams
from algo_trade_btc.live.engine import LiveEngine, load_risk_engine_config
from algo_trade_btc.live.paper_broker import PaperBroker
from algo_trade_btc.live.state_store import StateStore
from algo_trade_btc.live.types import OpenPosition, OrderIntent
from algo_trade_btc.live.ws_client import ClosedCandle


def _make_market(hours: int = 1400):
    rng = np.random.default_rng(7)
    idx = pd.date_range("2025-01-01", periods=hours, freq="1h", tz="UTC")
    close = np.empty(hours)
    level = 100.0
    for i in range(hours):
        phase = i % 700
        if phase < 320:
            drift = 0.0012 if phase % 7 != 3 else -0.0008
        elif phase < 380:
            drift = -0.002
        elif phase < 660:
            drift = -0.0011 if phase % 7 != 3 else 0.0009
        else:
            drift = 0.0
        level *= 1.0 + drift + rng.normal(0.0, 0.0009)
        close[i] = level
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    noise = np.abs(rng.normal(0.0, 0.0015, hours)) * close
    df_1h = pd.DataFrame(
        {
            "timestamp": idx,
            "open": open_,
            "high": np.maximum(open_, close) + noise,
            "low": np.minimum(open_, close) - noise,
            "close": close,
            "volume": np.abs(rng.normal(100.0, 15.0, hours)),
        }
    )
    df_4h = (
        df_1h.set_index("timestamp")
        .resample("4h")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        .reset_index()
    )
    funding_rate = np.where((np.arange(hours) // 24) % 2 == 0, 0.0001, -0.00008)
    funding_1h = pd.Series(funding_rate, index=idx, name="funding_rate_1h")
    funding_4h = (
        funding_1h.resample("4h")
        .sum()
        .reindex(pd.DatetimeIndex(df_4h["timestamp"]))
        .fillna(0.0)
    )
    funding_4h.index.name = None
    return df_1h, df_4h, funding_1h, funding_4h


def _strategy() -> MtfStrategyConfig:
    return MtfStrategyConfig(
        sl_timeframe="4h",
        sl_atr_4h_mult=1.5,
        tp_r_multiple=1.5,
        macro_ema200_filter=True,
        allow_short=True,
        breakout_4h=Breakout4HConfig(enabled=True, allow_short=False),
    )


def _builder(df_1h, df_4h, funding_1h, funding_4h) -> LiveContextBuilder:
    return LiveContextBuilder(
        df_1h=df_1h.iloc[:880],
        funding_1h=funding_1h.iloc[:880],
        df_4h=df_4h.iloc[:220],
        funding_4h=funding_4h.iloc[:220],
        strategy=_strategy(),
        router=RouterParams(),
    )


def _candle(row) -> ClosedCandle:
    return ClosedCandle(
        resolution="1h",
        timestamp=pd.Timestamp(row["timestamp"]),
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row["volume"]),
        quote_volume=float(row["volume"] * row["close"]),
    )


def _ts_ms(row) -> int:
    return int(pd.Timestamp(row["timestamp"]).timestamp() * 1000)


def _candle_4h(row) -> ClosedCandle:
    return ClosedCandle(
        resolution="4h",
        timestamp=pd.Timestamp(row["timestamp"]),
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row["volume"]),
        quote_volume=float(row["volume"] * row["close"]),
    )


async def _drive(engine, df_1h, df_4h, funding_1h, *, start: int, stop: int | None = None):
    """Feed closed 1H (and boundary 4H) candles; return the entry bar index or None."""
    for i in range(start, stop if stop is not None else len(df_1h)):
        row = df_1h.iloc[i]
        await engine.on_closed_1h(_candle(row), float(funding_1h.iloc[i]), now_ms=_ts_ms(row))
        if (i + 1) % 4 == 0:
            four_h_index = (i + 1) // 4 - 1
            await engine.on_closed_4h(_candle_4h(df_4h.iloc[four_h_index]), now_ms=_ts_ms(row) + 1)
        if engine.position is not None:
            return i
    return None


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


def _make_engine(tmp_path: Path, df_1h, df_4h, funding_1h, funding_4h):
    broker = PaperBroker(initial_equity_usdc=100.0)
    store = StateStore(tmp_path / "state.db")
    engine = LiveEngine(
        context=_builder(df_1h, df_4h, funding_1h, funding_4h),
        broker=broker,
        store=store,
        live_config=LiveConfig(),
        mode="paper",
        now_fn=lambda: 0,
    )
    return engine, broker, store


def test_engine_enters_and_exits_through_risk_gates(tmp_path):
    df_1h, df_4h, funding_1h, funding_4h = _make_market()
    engine, broker, store = _make_engine(tmp_path, df_1h, df_4h, funding_1h, funding_4h)

    entry_idx = _run(_drive(engine, df_1h, df_4h, funding_1h, start=880))
    assert entry_idx is not None, "engine never entered on the synthetic uptrend"

    position = engine.position
    assert position is not None
    assert position.leverage <= 5
    margin = position.entry_price * position.size_base / position.leverage
    assert margin <= 0.5 * 100.0  # <= 50% margin share of initial equity
    assert store.load_open_position() is not None
    assert store.load_bot_state() is not None

    # Drive price through the stop-loss to force an exit.
    exit_row = df_1h.iloc[entry_idx + 1]
    _run(engine.on_mark_tick(position.stop_loss * 0.999, ts_ms=_ts_ms(exit_row) + 1))
    assert engine.position is None
    assert broker.position is None

    trades = store.load_recent_trades(since_ms=0)
    assert len(trades) == 1
    assert trades[0]["exit_reason"] == "stop_loss"
    assert trades[0]["net_usdc"] < 0
    assert store.load_open_position() is None
    # Daily guard recorded the loss.
    assert engine._daily.consecutive_losses == 1
    store.close()


def test_engine_persists_and_recovers_full_state_three_times(tmp_path):
    """Crash recovery (todo 7.5): kill + restore mid-position must be lossless 3x."""
    df_1h, df_4h, funding_1h, funding_4h = _make_market()
    engine, broker, store = _make_engine(tmp_path, df_1h, df_4h, funding_1h, funding_4h)

    entry_idx = _run(_drive(engine, df_1h, df_4h, funding_1h, start=880))
    assert entry_idx is not None
    original_position = engine.position
    assert original_position is not None

    for _ in range(3):
        store.close()
        broker2 = PaperBroker(initial_equity_usdc=100.0)
        store2 = StateStore(tmp_path / "state.db")
        engine2 = LiveEngine(
            context=_builder(df_1h, df_4h, funding_1h, funding_4h),
            broker=broker2,
            store=store2,
            live_config=LiveConfig(),
            mode="paper",
            now_fn=lambda: 0,
        )
        assert engine2.position is not None
        assert engine2.position == original_position
        assert engine2.equity_usdc == pytest.approx(broker.equity_usdc)
        engine, broker, store = engine2, broker2, store2
    store.close()


def test_engine_expires_unfilled_pending_after_one_bar(tmp_path):
    df_1h, df_4h, funding_1h, funding_4h = _make_market()
    engine, broker, store = _make_engine(tmp_path, df_1h, df_4h, funding_1h, funding_4h)

    # Forge a pending entry as if placed one hour ago (created_at_ms must be > 0).
    order_index = broker.submit_entry(
        OrderIntent(
            side="LONG",
            entry_price=1.0,  # never touched by real prices
            stop_loss=0.9,
            take_profit=1.2,
            breakeven_trigger_price=1.05,
            r_distance=0.1,
            max_hold_minutes=60,
            size_base=0.001,
            leverage=5,
            created_at_ms=1,
        )
    )
    engine._pending_order_index = order_index
    engine._pending_created_ms = 1
    store.upsert_order(
        order_index=order_index, role="entry", status="pending", price=1.0, size_base=0.001, ts_ms=1
    )

    row = df_1h.iloc[880]
    _run(engine.on_closed_1h(_candle(row), 0.0001, now_ms=3_600_001))

    assert broker.pending_entry_order_index is None
    assert engine._pending_order_index is None
    store.close()


def test_guardrail_close_exits_position_at_market(tmp_path):
    df_1h, df_4h, funding_1h, funding_4h = _make_market()
    engine, broker, store = _make_engine(tmp_path, df_1h, df_4h, funding_1h, funding_4h)

    # Inject a position whose liquidation equals the mark (distance 0% -> close).
    poisoned = OpenPosition(
        side="LONG",
        entry_price=100.0,
        size_base=0.001,
        leverage=5,
        stop_loss=99.9,
        take_profit=110.0,
        breakeven_trigger_price=101.0,
        r_distance=0.1,
        entry_time_ms=0,
        max_hold_minutes=600,
        liquidation_price=100.0,
        entry_order_index=1,
    )
    broker.restore_state(
        {
            "equity_usdc": 100.0,
            "next_order_index": 2,
            "pending_entry": None,
            "position": {
                "side": "LONG",
                "entry_price": 100.0,
                "size_base": 0.001,
                "leverage": 5,
                "stop_loss": 99.9,
                "take_profit": 110.0,
                "breakeven_trigger_price": 101.0,
                "r_distance": 0.1,
                "entry_time_ms": 0,
                "max_hold_minutes": 600,
                "liquidation_price": 100.0,
                "entry_order_index": 1,
                "sl_order_index": 0,
                "tp_order_index": 0,
            },
        }
    )
    engine._position_row_id = store.save_open_position(poisoned)

    _run(engine.on_mark_tick(100.0, ts_ms=1_000))

    assert broker.position is None
    trades = store.load_recent_trades(since_ms=0)
    assert trades[-1]["exit_reason"] == "manual"
    store.close()


def test_daily_trade_cap_blocks_entries(tmp_path):
    config_path = tmp_path / "config.yaml"
    config_path.write_text("risk:\n  max_trades_per_day: 0\n", encoding="utf-8")
    risk = load_risk_engine_config(config_path)
    assert risk.max_trades_per_day == 0

    df_1h, df_4h, funding_1h, funding_4h = _make_market()
    broker = PaperBroker(initial_equity_usdc=100.0)
    store = StateStore(tmp_path / "state.db")
    engine = LiveEngine(
        context=_builder(df_1h, df_4h, funding_1h, funding_4h),
        broker=broker,
        store=store,
        live_config=LiveConfig(),
        mode="paper",
        config_path=config_path,
        now_fn=lambda: 0,
    )

    async def drive():
        for i in range(880, len(df_1h)):
            row = df_1h.iloc[i]
            await engine.on_closed_1h(_candle(row), float(funding_1h.iloc[i]), now_ms=_ts_ms(row))

    _run(drive())
    assert engine.position is None
    assert broker.pending_entry_order_index is None
    store.close()
