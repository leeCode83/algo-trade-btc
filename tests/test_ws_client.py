"""Offline unit tests for the Lighter stream client and candle assembler (todo 7.1)."""

import asyncio
import json

import pytest

from algo_trade_btc.live.config import LiveConfig
from algo_trade_btc.live.ws_client import (
    CandleAssembler,
    ClosedCandle,
    Connected,
    LighterStreamClient,
    ServerShutdown,
)


def _candle(t: int, c: float, o: float | None = None) -> dict:
    return {
        "t": t,
        "o": o if o is not None else c,
        "h": c + 1.0,
        "l": c - 1.0,
        "c": c,
        "v": 2.5,
        "V": 100.0,
    }


class TestCandleAssembler:
    def test_live_updates_do_not_emit_close(self):
        assembler = CandleAssembler()
        assert assembler.feed("candle:0:1h", [_candle(1000, 100.0)]) == []
        assert assembler.feed("candle:0:1h", [_candle(1000, 101.0)]) == []

    def test_two_candle_rollover_emits_closed_then_tracks_new_live(self):
        assembler = CandleAssembler()
        assembler.feed("candle:0:1h", [_candle(1000, 100.0)])
        events = assembler.feed("candle:0:1h", [_candle(1000, 100.5), _candle(4600000, 101.0)])

        assert len(events) == 1
        closed = events[0].candle
        assert isinstance(closed, ClosedCandle)
        assert closed.resolution == "1h"
        assert closed.close == pytest.approx(100.5)
        assert closed.timestamp.isoformat().startswith("1970-01-01T00:00:01")  # t=1000 ms epoch UTC
        assert closed.volume == pytest.approx(2.5)

        # Next update for the new period must not emit another close.
        assert assembler.feed("candle:0:1h", [_candle(4600000, 101.5)]) == []

    def test_single_candle_rollover_uses_stored_live_state(self):
        assembler = CandleAssembler()
        assembler.feed("candle:0:4h", [_candle(0, 50.0)])
        events = assembler.feed("candle:0:4h", [_candle(14400000, 51.0)])

        assert len(events) == 1
        assert events[0].candle.close == pytest.approx(50.0)

    def test_out_of_order_delivery_is_ignored(self):
        assembler = CandleAssembler()
        assembler.feed("candle:0:1h", [_candle(4600000, 101.0)])
        assert assembler.feed("candle:0:1h", [_candle(1000, 100.0)]) == []

    def test_empty_candles_list(self):
        assert CandleAssembler().feed("candle:0:1h", []) == []


class TestProcessFrame:
    def _client(self) -> LighterStreamClient:
        return LighterStreamClient(
            ws_url="wss://test/stream",
            market_id=8,
            on_event=lambda event: None,
            config=LiveConfig(),
        )

    def test_connected_returns_subscription_messages(self):
        client = self._client()
        replies, events = client.process_frame({"type": "connected"})

        assert events == [Connected()]
        assert replies == [
            {"type": "subscribe", "channel": "candle/8/1h"},
            {"type": "subscribe", "channel": "candle/8/4h"},
            {"type": "subscribe", "channel": "market_stats/8"},
        ]

    def test_ping_replies_pong(self):
        replies, events = self._client().process_frame({"type": "ping"})
        assert replies == [{"type": "pong"}]
        assert events == []

    def test_shutdown_event(self):
        replies, events = self._client().process_frame({"type": "shutdown", "close_in_ms": 500})
        assert replies == []
        assert events == [ServerShutdown(close_in_ms=500)]

    def test_market_stats_parsed_to_floats(self):
        frame = {
            "type": "update/market_stats",
            "channel": "market_stats:8",
            "market_stats": {
                "market_id": 8,
                "mark_price": "104000.5",
                "index_price": "104001.0",
                "mid_price": "104000.4",
                "best_bid_price": "104000.2",
                "best_ask_price": "104000.6",
                "last_trade_price": "104000.5",
                "current_funding_rate": "0.00008",
                "funding_rate": "0.00010",
                "funding_timestamp": 1786370400000,
                "premium": "-0.0429",
            },
            "timestamp": 1786372092759,
        }
        replies, events = self._client().process_frame(frame)

        assert replies == []
        assert len(events) == 1
        stats = events[0].stats
        assert stats.mark_price == pytest.approx(104000.5)
        assert stats.current_funding_rate == pytest.approx(0.00008)
        assert stats.timestamp_ms == 1786372092759

    def test_latest_mid_price_defaults_to_zero_before_any_stats(self):
        assert asyncio.run(self._client().latest_mid_price()) == 0.0

    def test_latest_mid_price_keeps_newest_market_stats(self):
        frame = {
            "type": "update/market_stats",
            "channel": "market_stats:8",
            "market_stats": {"market_id": 8, "mid_price": "104000.5"},
            "timestamp": 1786372092759,
        }
        client = self._client()
        client.process_frame(frame)
        client.process_frame({**frame, "timestamp": 1786372093000,
                              "market_stats": {"market_id": 8, "mid_price": "104001.0"}})

        assert asyncio.run(client.latest_mid_price()) == pytest.approx(104001.0)

    def test_candle_update_flows_through_assembler(self):
        client = self._client()
        client.process_frame({"type": "connected"})
        _, events = client.process_frame(
            {
                "type": "update/candle",
                "channel": "candle:8:4h",
                "candles": [_candle(0, 50.0), _candle(14400000, 51.0)],
            }
        )

        assert len(events) == 1
        assert events[0].candle.resolution == "4h"

    def test_error_frame_raises_for_reconnect(self):
        with pytest.raises(RuntimeError, match="stream error"):
            self._client().process_frame({"error": {"code": 1, "message": "bad"}})

    def test_unhandled_type_is_counted_not_raised(self):
        client = self._client()
        replies, events = client.process_frame({"type": "mystery"})
        assert replies == []
        assert events == []
        assert client.stats["unhandled"] == 1


class FakeConnection:
    """Offline stand-in exposing send(), async iteration, and async context protocol."""

    def __init__(self, frames: list[str]) -> None:
        self._frames = list(frames)
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if not self._frames:
            raise StopAsyncIteration
        return self._frames.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info) -> bool:
        return False

    async def close(self) -> None:
        self._frames = []


class FakeConnectionFactory:
    """Yields canned connections; raising entries simulate failed dials."""

    def __init__(self, items: list) -> None:
        self.items = list(items)
        self.calls = 0

    async def __call__(self):
        self.calls += 1
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _test_config(**overrides) -> LiveConfig:
    defaults = {"ws_ping_interval_s": 90.0, "ws_reconnect_delay_s": 0.01}
    defaults.update(overrides)
    return LiveConfig(**defaults)


def _run(coro, timeout: float = 5.0):
    return asyncio.run(asyncio.wait_for(coro, timeout=timeout))


class TestLighterStreamClientRun:
    def test_full_session_emits_events_and_sends_replies(self):
        frames = [
            json.dumps({"type": "connected"}),
            json.dumps({"type": "ping"}),
            json.dumps(
                {
                    "type": "update/candle",
                    "channel": "candle:8:1h",
                    "candles": [_candle(0, 50.0), _candle(3600000, 51.0)],
                }
            ),
            json.dumps(
                {
                    "type": "update/market_stats",
                    "channel": "market_stats:8",
                    "market_stats": {"market_id": 8, "mark_price": "104000.5"},
                }
            ),
        ]
        factory = FakeConnectionFactory([FakeConnection(frames)])
        events: list = []
        client = LighterStreamClient(
            ws_url="wss://test/stream",
            market_id=8,
            on_event=events.append,
            config=_test_config(),
        )

        async def scenario():
            task = asyncio.create_task(client.run(connection_factory=factory))
            await asyncio.sleep(0.05)
            await client.stop()
            await asyncio.wait_for(task, timeout=2.0)

        _run(scenario())

        kinds = [type(event).__name__ for event in events]
        assert kinds == ["Connected", "CandleClosed", "MarketStatsUpdate"]
        conn = factory.items[0] if factory.items else None
        assert conn is None  # single connection consumed
        assert client.stats["connects"] == 1
        assert client.stats["messages"] == 4

    def test_failed_dial_reconnects_and_resubscribes(self):
        frames = [json.dumps({"type": "connected"})]
        conn = FakeConnection(frames)
        factory = FakeConnectionFactory([ConnectionError("dial refused"), conn])
        events: list = []
        client = LighterStreamClient(
            ws_url="wss://test/stream",
            market_id=8,
            on_event=events.append,
            config=_test_config(),
        )

        async def scenario():
            task = asyncio.create_task(client.run(connection_factory=factory))
            await asyncio.sleep(0.05)
            await client.stop()
            await asyncio.wait_for(task, timeout=2.0)

        _run(scenario())

        assert client.stats["connects"] == 1
        assert client.stats["reconnects"] >= 1
        assert conn.sent[0]["channel"] == "candle/8/1h"  # subscriptions resent after reconnect

    def test_ping_loop_sends_keepalive(self):
        conn = FakeConnection([])
        client = LighterStreamClient(
            ws_url="wss://test/stream",
            market_id=8,
            on_event=lambda event: None,
            config=_test_config(ws_ping_interval_s=0.01),
        )

        async def scenario():
            task = asyncio.create_task(client._ping_loop(conn))
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        _run(scenario())

        assert client.stats["client_pings"] >= 1
        assert conn.sent and conn.sent[0] == {"type": "ping"}


def test_invalid_construction_rejected():
    with pytest.raises(ValueError, match="ws_url"):
        LighterStreamClient(ws_url="  ", market_id=8, on_event=lambda event: None)
    with pytest.raises(ValueError, match="market_id"):
        LighterStreamClient(ws_url="wss://x", market_id=-1, on_event=lambda event: None)
    with pytest.raises(ValueError, match="candle_resolutions"):
        LighterStreamClient(
            ws_url="wss://x",
            market_id=8,
            on_event=lambda event: None,
            candle_resolutions=(),
        )
