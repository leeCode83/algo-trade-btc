"""Offline unit tests for the live state store (todo 7.4-7.5)."""

import sqlite3
from pathlib import Path

import pytest

from algo_trade_btc.live.state_store import StateStore
from algo_trade_btc.live.types import BotState, OpenPosition


def _make_bot_state(**overrides: object) -> BotState:
    defaults = dict(
        active_regime="RISK_ON",
        candidate_regime=None,
        candidate_streak=2,
        equity_usdc=1000.0,
        hwm_equity_usdc=1042.5,
        working_capital_usdc=None,
        reserve_capital_usdc=None,
        daily_date_utc="2026-12-22",
        daily_trades=3,
        daily_loss_pct=1.25,
        consecutive_losses=1,
        cooldown_until_ms=1_700_000_500_000,
        updated_at_ms=1_700_000_000_000,
    )
    defaults.update(overrides)
    return BotState(**defaults)  # type: ignore[arg-type]


def _make_open_position(**overrides: object) -> OpenPosition:
    defaults = dict(
        side="LONG",
        entry_price=100_000.0,
        size_base=0.001,
        leverage=3,
        stop_loss=99_000.0,
        take_profit=103_000.0,
        breakeven_trigger_price=101_000.0,
        r_distance=1_000.0,
        entry_time_ms=1_700_000_000_000,
        max_hold_minutes=90,
        liquidation_price=75_000.0,
        entry_order_index=101,
        sl_order_index=0,
        tp_order_index=0,
    )
    defaults.update(overrides)
    return OpenPosition(**defaults)  # type: ignore[arg-type]


def test_bot_state_roundtrip_preserves_all_fields(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "live" / "state.db")  # nested dir is created
    try:
        state = _make_bot_state()
        store.save_bot_state(state)
        loaded = store.load_bot_state()
        assert loaded == state

        # Second save replaces the single row; populated optional fields survive too.
        filled = _make_bot_state(
            candidate_regime="RISK_OFF",
            candidate_streak=4,
            working_capital_usdc=700.0,
            reserve_capital_usdc=300.0,
            daily_trades=5,
        )
        store.save_bot_state(filled)
        assert store.load_bot_state() == filled
    finally:
        store.close()


def test_load_bot_state_returns_none_on_fresh_store(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.db")
    try:
        assert store.load_bot_state() is None
        assert store.load_open_position() is None
        assert store.load_active_orders() == []
        assert store.load_recent_trades(since_ms=0) == []
    finally:
        store.close()


def test_save_open_position_roundtrip_and_duplicate_guard(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.db")
    try:
        pos = _make_open_position()
        position_id = store.save_open_position(pos)
        assert isinstance(position_id, int)
        assert store.load_open_position() == pos

        with pytest.raises(RuntimeError, match="duplicate"):
            store.save_open_position(_make_open_position(side="SHORT"))
    finally:
        store.close()


def test_update_protection_stop_and_close_position(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.db")
    try:
        position_id = store.save_open_position(_make_open_position())

        store.update_position_protection(
            position_id=position_id, sl_order_index=201, tp_order_index=202
        )
        protected = store.load_open_position()
        assert protected is not None
        assert (protected.sl_order_index, protected.tp_order_index) == (201, 202)

        store.update_position_stop(position_id=position_id, stop_loss=100_500.0)
        moved = store.load_open_position()
        assert moved is not None
        assert moved.stop_loss == 100_500.0

        with pytest.raises(ValueError, match="exit_reason"):
            store.close_position(
                position_id=position_id, exit_reason="whatever", closed_at_ms=1_700_001_000_000
            )

        store.close_position(
            position_id=position_id, exit_reason="stop_loss", closed_at_ms=1_700_001_000_000
        )
        assert store.load_open_position() is None
        with pytest.raises(ValueError, match="no open position"):
            store.close_position(
                position_id=position_id, exit_reason="manual", closed_at_ms=1_700_002_000_000
            )
    finally:
        store.close()


def test_record_trade_and_load_recent_trades_filtering(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.db")
    try:
        store.record_trade(
            opened_at_ms=900,
            closed_at_ms=1_000,
            side="LONG",
            entry_price=100_000.0,
            exit_price=99_000.0,
            size_base=0.001,
            gross_usdc=-1.0,
            funding_usdc=-0.05,
            slippage_usdc=-0.1,
            net_usdc=-1.15,
            exit_reason="stop_loss",
        )
        store.record_trade(
            opened_at_ms=1_500,
            closed_at_ms=2_000,
            side="SHORT",
            entry_price=100_000.0,
            exit_price=103_000.0,
            size_base=0.002,
            gross_usdc=-6.0,
            funding_usdc=0.1,
            slippage_usdc=-0.2,
            net_usdc=-6.1,
            exit_reason="take_profit",
        )
        store.record_trade(
            opened_at_ms=2_500,
            closed_at_ms=3_000,
            side="LONG",
            entry_price=100_000.0,
            exit_price=103_000.0,
            size_base=0.001,
            gross_usdc=3.0,
            funding_usdc=-0.05,
            slippage_usdc=-0.1,
            net_usdc=2.85,
            exit_reason="time_stop",
        )

        recent = store.load_recent_trades(since_ms=1_500)
        assert [row["closed_at_ms"] for row in recent] == [2_000, 3_000]
        assert recent[0] == dict(
            id=2,
            opened_at_ms=1_500,
            closed_at_ms=2_000,
            side="SHORT",
            entry_price=100_000.0,
            exit_price=103_000.0,
            size_base=0.002,
            gross_usdc=-6.0,
            funding_usdc=0.1,
            slippage_usdc=-0.2,
            net_usdc=-6.1,
            exit_reason="take_profit",
        )
        assert len(store.load_recent_trades(since_ms=0)) == 3
    finally:
        store.close()


def test_order_lifecycle_upsert_and_status_updates(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.db")
    try:
        store.upsert_order(
            order_index=501, role="entry", status="pending", price=100_000.0,
            size_base=0.001, ts_ms=1_000,
        )
        active = store.load_active_orders()
        assert len(active) == 1
        assert active[0]["order_index"] == 501
        assert active[0]["role"] == "entry"
        assert active[0]["status"] == "pending"
        assert (active[0]["created_at_ms"], active[0]["updated_at_ms"]) == (1_000, 1_000)

        store.update_order_status(order_index=501, status="filled", ts_ms=2_000)
        assert store.load_active_orders() == []

        with pytest.raises(ValueError, match="not a known order"):
            store.update_order_status(order_index=999, status="filled", ts_ms=3_000)
        with pytest.raises(ValueError, match="role"):
            store.upsert_order(
                order_index=502, role="tp2", status="pending", price=103_000.0,
                size_base=0.001, ts_ms=4_000,
            )
    finally:
        store.close()


def test_reopen_same_db_preserves_data_and_wal_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "state.db"
    state = _make_bot_state()
    pos = _make_open_position(sl_order_index=201, tp_order_index=202)

    with StateStore(db_path) as store:
        store.save_bot_state(state)
        store.save_open_position(pos)
        store.record_trade(
            opened_at_ms=1_000,
            closed_at_ms=2_000,
            side="LONG",
            entry_price=100_000.0,
            exit_price=101_000.0,
            size_base=0.001,
            gross_usdc=1.0,
            funding_usdc=-0.05,
            slippage_usdc=-0.1,
            net_usdc=0.85,
            exit_reason="take_profit",
        )
        store.upsert_order(
            order_index=501, role="sl", status="open", price=99_000.0,
            size_base=0.001, ts_ms=1_000,
        )

    # Fresh instance on the same path: idempotent schema, all data still there.
    reopened = StateStore(db_path)
    try:
        assert reopened.load_bot_state() == state
        assert reopened.load_open_position() == pos
        assert len(reopened.load_recent_trades(since_ms=0)) == 1
        active = reopened.load_active_orders()
        assert [row["order_index"] for row in active] == [501]
        assert active[0]["status"] == "open"
    finally:
        reopened.close()

    # WAL mode persists in the db file and is visible from a fresh connection.
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()
