"""Offline unit tests for the DRY_RUN paper broker (todo 7.6)."""

import math
from dataclasses import asdict

import pytest

from algo_trade_btc.live.paper_broker import PaperBroker
from algo_trade_btc.live.types import OrderIntent

EQUITY = 10_000.0
TS0 = 1_000


def _long_intent(**overrides) -> OrderIntent:
    params = dict(
        side="LONG",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=105.0,
        breakeven_trigger_price=102.0,
        r_distance=5.0,
        max_hold_minutes=60,
        size_base=0.1,
        leverage=5,
        created_at_ms=TS0,
    )
    params.update(overrides)
    return OrderIntent(**params)


def _short_intent(**overrides) -> OrderIntent:
    params = dict(
        side="SHORT",
        entry_price=100.0,
        stop_loss=105.0,
        take_profit=95.0,
        breakeven_trigger_price=98.0,
        r_distance=5.0,
        max_hold_minutes=60,
        size_base=0.1,
        leverage=5,
        created_at_ms=TS0,
    )
    params.update(overrides)
    return OrderIntent(**params)


def _position_dict(**overrides) -> dict:
    params = dict(
        side="LONG",
        entry_price=100.0,
        size_base=0.1,
        leverage=5,
        stop_loss=95.0,
        take_profit=105.0,
        breakeven_trigger_price=102.0,
        r_distance=5.0,
        entry_time_ms=TS0,
        max_hold_minutes=60,
        liquidation_price=100.0 * (1.0 - (1.0 / 5 - 0.012)),
        entry_order_index=1,
        sl_order_index=0,
        tp_order_index=0,
    )
    params.update(overrides)
    return params


def _pending_dict(**overrides) -> dict:
    return {"order_index": 1, **asdict(_long_intent(**overrides))}


def _filled_long_broker(**intent_overrides) -> tuple[PaperBroker, int]:
    broker = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0)
    index = broker.submit_entry(_long_intent(**intent_overrides))
    broker.on_market_tick(99.9, ts_ms=TS0 + 100)  # crosses entry * (1 - 10bps) = 99.9
    fills = broker.poll_fills()
    assert len(fills) == 1 and fills[0].kind == "entry"
    return broker, index


def test_long_entry_fills_only_after_tick_crosses_buffered_limit():
    broker = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0)
    index = broker.submit_entry(_long_intent())
    assert index == 1

    # Buffered LONG trigger is 100 * (1 - 0.001) = 99.9; 99.95 stays above it.
    broker.on_market_tick(99.95, ts_ms=TS0 + 100)
    assert broker.position is None
    assert broker.poll_fills() == []

    # Tick crosses the buffered limit: passive maker fill at the intent price.
    broker.on_market_tick(99.9, ts_ms=TS0 + 200)
    position = broker.position
    assert position is not None
    assert position.side == "LONG"
    assert position.entry_price == pytest.approx(100.0)
    assert position.size_base == pytest.approx(0.1)
    assert position.leverage == 5
    assert position.stop_loss == pytest.approx(95.0)
    assert position.take_profit == pytest.approx(105.0)
    assert position.breakeven_trigger_price == pytest.approx(102.0)
    assert position.r_distance == pytest.approx(5.0)
    assert position.entry_time_ms == TS0
    assert position.max_hold_minutes == 60
    expected_liq = 100.0 * (1.0 - (1.0 / 5 - 0.012))
    assert position.liquidation_price == pytest.approx(expected_liq)
    assert position.entry_order_index == 1
    assert position.sl_order_index == 0
    assert position.tp_order_index == 0

    fills = broker.poll_fills()
    assert len(fills) == 1
    assert fills[0].kind == "entry"
    assert fills[0].order_index == index
    assert fills[0].price == pytest.approx(100.0)
    assert fills[0].size_base == pytest.approx(0.1)
    assert fills[0].ts_ms == TS0 + 200
    assert broker.equity_usdc == pytest.approx(EQUITY)

    # Queue drains; the pending entry is gone from the exported state.
    assert broker.poll_fills() == []
    assert broker.export_state()["pending_entry"] is None


def test_short_entry_fills_only_when_mark_rises_above_buffered_limit():
    broker = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0)
    index = broker.submit_entry(_short_intent())
    assert index == 1

    # Buffered SHORT trigger is 100 * (1 + 0.001) = 100.1; 100.05 stays below it.
    broker.on_market_tick(100.05, ts_ms=TS0 + 100)
    assert broker.position is None
    assert broker.poll_fills() == []

    broker.on_market_tick(100.1, ts_ms=TS0 + 200)
    position = broker.position
    assert position is not None and position.side == "SHORT"
    assert position.entry_price == pytest.approx(100.0)
    expected_liq = 100.0 * (1.0 + (1.0 / 5 - 0.012))
    assert position.liquidation_price == pytest.approx(expected_liq)
    assert position.entry_order_index == index

    fills = broker.poll_fills()
    assert len(fills) == 1
    assert fills[0].kind == "entry"
    assert fills[0].price == pytest.approx(100.0)


def test_submit_entry_is_rejected_while_position_is_open_or_pending_exists():
    broker = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0)
    broker.submit_entry(_long_intent())
    with pytest.raises(RuntimeError, match="pending entry already active"):
        broker.submit_entry(_long_intent(entry_price=101.0))

    filled, _ = _filled_long_broker()
    with pytest.raises(RuntimeError, match="cannot enter while a position is open"):
        filled.submit_entry(_long_intent())


def test_cancel_pending_entry_requires_matching_index_and_clears_it():
    broker = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0)
    assert broker.submit_entry(_long_intent()) == 1
    with pytest.raises(ValueError, match=r"requested order_index=2, pending order_index=1"):
        broker.cancel_pending_entry(2)

    broker.cancel_pending_entry(1)
    assert broker.position is None
    assert broker.export_state()["pending_entry"] is None
    with pytest.raises(ValueError, match="pending order_index=None"):
        broker.cancel_pending_entry(5)

    # Order indices stay monotonic after a cancel.
    assert broker.submit_entry(_long_intent()) == 2


def test_take_profit_and_stop_loss_exits_apply_exact_pnl_to_equity():
    broker, index = _filled_long_broker()
    broker.on_market_tick(105.0, ts_ms=TS0 + 200)  # touches take_profit exactly
    fills = broker.poll_fills()
    assert [f.kind for f in fills] == ["take_profit"]
    assert fills[0].order_index == index
    assert fills[0].price == pytest.approx(105.0)
    assert broker.position is None
    assert broker.equity_usdc == pytest.approx(EQUITY + (105.0 - 100.0) * 0.1)

    broker, _ = _filled_long_broker()
    broker.on_market_tick(95.0, ts_ms=TS0 + 200)  # touches stop_loss exactly
    fills = broker.poll_fills()
    assert [f.kind for f in fills] == ["stop_loss"]
    assert fills[0].price == pytest.approx(95.0)
    assert broker.position is None
    assert broker.equity_usdc == pytest.approx(EQUITY + (95.0 - 100.0) * 0.1)


def test_tick_touching_both_sl_and_tp_exits_conservatively_at_stop_loss():
    # Inverted brackets are only reachable through a restored (defensive) state.
    broker = PaperBroker(initial_equity_usdc=EQUITY, now_fn=lambda: TS0)
    broker.restore_state(
        {
            "equity_usdc": EQUITY,
            "next_order_index": 2,
            "pending_entry": None,
            "position": _position_dict(stop_loss=106.0, take_profit=94.0),
        }
    )
    # Mark 100 touches the inverted SL (<= 106) and TP (>= 94) simultaneously.
    broker.on_market_tick(100.0, ts_ms=TS0 + 100)
    fills = broker.poll_fills()
    assert [f.kind for f in fills] == ["stop_loss"]
    assert fills[0].price == pytest.approx(106.0)
    assert broker.position is None
    assert broker.equity_usdc == pytest.approx(EQUITY + (106.0 - 100.0) * 0.1)


def test_time_stop_exits_at_mark_price_after_max_hold():
    broker, index = _filled_long_broker(max_hold_minutes=30)
    hold_ms = 30 * 60_000

    # One millisecond before the hold limit: still open on a neutral tick.
    broker.on_market_tick(100.0, ts_ms=TS0 + hold_ms - 1)
    assert broker.position is not None
    assert broker.poll_fills() == []

    broker.on_market_tick(100.0, ts_ms=TS0 + hold_ms)
    fills = broker.poll_fills()
    assert [f.kind for f in fills] == ["time_stop"]
    assert fills[0].order_index == index
    assert fills[0].price == pytest.approx(100.0)
    assert broker.position is None
    assert broker.equity_usdc == pytest.approx(EQUITY)  # exit at mark == entry


def test_breakeven_ratchet_moves_stop_to_entry_then_exits_flat():
    broker, _ = _filled_long_broker()
    position = broker.position
    assert position is not None and position.stop_loss == pytest.approx(95.0)

    # Below the trigger the stop stays put.
    broker.on_market_tick(101.0, ts_ms=TS0 + 100)
    assert broker.position is not None
    assert broker.position.stop_loss == pytest.approx(95.0)

    # Trigger touched: stop ratchets up to entry while the position stays open.
    broker.on_market_tick(102.0, ts_ms=TS0 + 200)
    position = broker.position
    assert position is not None
    assert position.stop_loss == pytest.approx(position.entry_price)
    assert position.stop_loss == pytest.approx(100.0)

    # A later dip to entry now exits at the ratcheted stop for zero pnl.
    broker.on_market_tick(100.0, ts_ms=TS0 + 300)
    fills = broker.poll_fills()
    assert [f.kind for f in fills] == ["stop_loss"]
    assert fills[0].price == pytest.approx(100.0)
    assert broker.position is None
    assert broker.equity_usdc == pytest.approx(EQUITY)


def test_funding_long_pays_short_receives_and_flat_returns_zero():
    broker, _ = _filled_long_broker()
    long_amount = broker.accrue_funding(
        funding_rate_1h=0.0001, hours_elapsed=2.0, mark_price=100.0, ts_ms=TS0
    )
    expected = -0.0001 * 2.0 * (100.0 * 0.1)
    assert long_amount == pytest.approx(expected)
    assert broker.equity_usdc == pytest.approx(EQUITY + expected)

    short = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0)
    short.submit_entry(_short_intent())
    short.on_market_tick(100.1, ts_ms=TS0 + 100)
    assert [f.kind for f in short.poll_fills()] == ["entry"]
    short_amount = short.accrue_funding(
        funding_rate_1h=0.0001, hours_elapsed=2.0, mark_price=100.0, ts_ms=TS0
    )
    assert short_amount == pytest.approx(-expected)
    assert short.equity_usdc == pytest.approx(EQUITY - expected)

    flat = PaperBroker(initial_equity_usdc=EQUITY, now_fn=lambda: TS0)
    flat_amount = flat.accrue_funding(funding_rate_1h=0.0001, hours_elapsed=2.0, mark_price=100.0)
    assert flat_amount == 0.0
    assert flat.equity_usdc == pytest.approx(EQUITY)


def test_funding_rejects_invalid_inputs():
    broker, _ = _filled_long_broker()
    with pytest.raises(ValueError, match="hours_elapsed"):
        broker.accrue_funding(funding_rate_1h=0.0001, hours_elapsed=-1.0, mark_price=100.0)
    with pytest.raises(ValueError, match="funding_rate_1h"):
        broker.accrue_funding(funding_rate_1h=math.inf, hours_elapsed=1.0, mark_price=100.0)


def test_export_restore_roundtrip_preserves_state_and_continues_simulation():
    source, index = _filled_long_broker()
    source.accrue_funding(funding_rate_1h=0.0001, hours_elapsed=1.0, mark_price=100.0, ts_ms=TS0)

    # Phase 1: restore mid-position; the next tick exits at take_profit correctly.
    snapshot = source.export_state()
    assert snapshot["position"] is not None
    assert snapshot["pending_entry"] is None

    restored = PaperBroker(initial_equity_usdc=EQUITY, now_fn=lambda: TS0)
    restored.restore_state(snapshot)
    assert restored.equity_usdc == pytest.approx(source.equity_usdc)
    assert restored.position is not None
    assert restored.position == source.position
    assert restored.export_state() == snapshot

    restored.on_market_tick(105.0, ts_ms=TS0 + 200)
    fills = restored.poll_fills()
    assert [f.kind for f in fills] == ["take_profit"]
    assert fills[0].order_index == index
    expected_equity = EQUITY - 0.0001 * 1.0 * 10.0 + (105.0 - 100.0) * 0.1
    assert restored.equity_usdc == pytest.approx(expected_equity)

    # Phase 2: a pending entry roundtrips and still fills after restore.
    pending_broker = PaperBroker(
        initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0
    )
    pending_intent = _long_intent(
        entry_price=50.0, stop_loss=47.5, take_profit=52.5, breakeven_trigger_price=51.0
    )
    pending_index = pending_broker.submit_entry(pending_intent)
    snapshot = pending_broker.export_state()
    assert snapshot["pending_entry"] is not None

    restored = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: TS0)
    restored.restore_state(snapshot)
    assert restored.export_state() == snapshot

    restored.on_market_tick(49.9, ts_ms=TS0 + 100)  # crosses 50 * (1 - 0.001) = 49.95
    fills = restored.poll_fills()
    assert [f.kind for f in fills] == ["entry"]
    assert fills[0].order_index == pending_index
    assert restored.position is not None
    assert restored.position.entry_price == pytest.approx(50.0)


def test_restore_state_rejects_malformed_snapshots():
    broker = PaperBroker(initial_equity_usdc=EQUITY, now_fn=lambda: TS0)
    with pytest.raises(ValueError, match="state must be a dict"):
        broker.restore_state(["not", "a", "dict"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="missing required keys"):
        broker.restore_state({"equity_usdc": EQUITY})
    with pytest.raises(ValueError, match="equity_usdc"):
        broker.restore_state(
            {"equity_usdc": -1.0, "next_order_index": 1, "pending_entry": None, "position": None}
        )
    with pytest.raises(ValueError, match="cannot coexist"):
        broker.restore_state(
            {
                "equity_usdc": EQUITY,
                "next_order_index": 2,
                "pending_entry": _pending_dict(),
                "position": _position_dict(),
            }
        )


def test_constructor_rejects_invalid_inputs():
    with pytest.raises(ValueError, match="initial_equity_usdc"):
        PaperBroker(initial_equity_usdc=0.0)
    with pytest.raises(ValueError, match="touch_buffer_bps"):
        PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=-0.5)


def test_on_market_tick_defaults_ts_to_now_fn():
    broker = PaperBroker(initial_equity_usdc=EQUITY, touch_buffer_bps=10.0, now_fn=lambda: 7_777)
    broker.submit_entry(_long_intent())
    broker.on_market_tick(99.9)  # ts_ms defaults to now_fn()
    fills = broker.poll_fills()
    assert [f.kind for f in fills] == ["entry"]
    assert fills[0].ts_ms == 7_777


def test_on_market_tick_rejects_invalid_mark_price():
    broker = PaperBroker(initial_equity_usdc=EQUITY, now_fn=lambda: TS0)
    with pytest.raises(ValueError, match="mark_price"):
        broker.on_market_tick(0.0, ts_ms=TS0)
    with pytest.raises(ValueError, match="mark_price"):
        broker.on_market_tick(float("nan"), ts_ms=TS0)
