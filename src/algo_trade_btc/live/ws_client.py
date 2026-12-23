"""Thin async WebSocket client for the Lighter ``/stream`` endpoint (todo 7.1).

Subscribes to ``candle/{market_id}/1h``, ``candle/{market_id}/4h`` and
``market_stats/{market_id}`` (the bundled SDK ``WsClient`` only supports
order_book/account channels). Replies to server pings, sends its own keepalive
ping at most every 90s (server drops idle connections after 120s), and
reconnects within the configured delay. Message parsing and candle rollover
detection are pure and unit-tested offline; the network loop is thin glue.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pandas as pd
import websockets

from algo_trade_btc.live.config import LiveConfig, load_live_config

logger = logging.getLogger(__name__)

DEFAULT_CANDLE_RESOLUTIONS: tuple[str, ...] = ("1h", "4h")

RESOLUTION_PERIOD_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "12h": 43_200_000,
    "1d": 86_400_000,
}


@dataclass(frozen=True)
class ClosedCandle:
    """One just-closed candle in the repo OHLCV schema (matches Binance parquet columns)."""

    resolution: str
    timestamp: pd.Timestamp  # tz-aware UTC candle open time
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float

    def to_df_row(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "quote_volume": self.quote_volume,
        }


@dataclass(frozen=True)
class MarketStats:
    """Parsed ``market_stats`` snapshot (string fields from the wire become floats)."""

    market_id: int
    mark_price: float
    index_price: float
    mid_price: float
    best_bid_price: float
    best_ask_price: float
    last_trade_price: float
    current_funding_rate: float
    funding_rate: float
    funding_timestamp_ms: int
    premium: float
    timestamp_ms: int


# Stream events emitted by the client. Shutdown closes are surfaced so the engine
# can reconnect cleanly instead of treating a server restart as a bug.
@dataclass(frozen=True)
class Connected:
    pass


@dataclass(frozen=True)
class CandleClosed:
    candle: ClosedCandle


@dataclass(frozen=True)
class MarketStatsUpdate:
    stats: MarketStats


@dataclass(frozen=True)
class ServerShutdown:
    close_in_ms: int


StreamEvent = Connected | CandleClosed | MarketStatsUpdate | ServerShutdown


def _parse_candle_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize one wire candle ``{t,o,h,l,c,v,V}`` into an internal dict."""
    return {
        "t": int(raw["t"]),
        "o": float(raw["o"]),
        "h": float(raw["h"]),
        "l": float(raw["l"]),
        "c": float(raw["c"]),
        "v": float(raw.get("v", 0.0)),
        "V": float(raw.get("V", 0.0)),
    }


def _to_closed_candle(row: dict[str, Any], resolution: str) -> ClosedCandle:
    return ClosedCandle(
        resolution=resolution,
        timestamp=pd.Timestamp(row["t"], unit="ms", tz="UTC"),
        open=row["o"],
        high=row["h"],
        low=row["l"],
        close=row["c"],
        volume=row["v"],
        quote_volume=row["V"],
    )


class CandleAssembler:
    """Tracks the live candle per resolution and detects closes from rollovers.

    Lighter sends the live candle on every trade; when a period closes the update
    carries up to two candles (``candles[0]`` = the just-closed one). Two candles
    in one message spaced exactly one period apart therefore always mean a close,
    which also catches the first rollover right after a (re)connect when no live
    state exists yet. Quiet periods send nothing, so the engine also checks closes
    by wall clock; the assembler never invents a close it has not seen.
    """

    def __init__(self) -> None:
        self._last_live: dict[str, dict[str, Any]] = {}
        self._emitted_closed: dict[str, set[int]] = {}

    def feed(self, channel: str, candles: list[dict[str, Any]]) -> list[CandleClosed]:
        """Consume one candle message and return any candles that just closed."""
        resolution = str(channel).split(":")[-1]
        parsed = sorted((_parse_candle_payload(c) for c in candles), key=lambda r: r["t"])
        if not parsed:
            return []

        events: list[CandleClosed] = []
        emitted = self._emitted_closed.setdefault(resolution, set())

        def emit(row: dict[str, Any]) -> None:
            if row["t"] not in emitted:
                emitted.add(row["t"])
                events.append(CandleClosed(candle=_to_closed_candle(row, resolution)))

        # Rollover signature: two consecutive candles exactly one period apart.
        period_ms = RESOLUTION_PERIOD_MS.get(resolution)
        if period_ms is not None and len(parsed) >= 2:
            for older, newer in zip(parsed, parsed[1:], strict=False):
                if newer["t"] - older["t"] == period_ms:
                    emit(older)

        last = self._last_live.get(resolution)
        max_t = parsed[-1]["t"]
        if last is not None:
            if max_t < last["t"]:
                # Stale/out-of-order delivery; the newer state is already held.
                return []
            if max_t > last["t"]:
                older = [row for row in parsed if row["t"] <= last["t"]]
                emit(older[-1] if older else last)

        # Keep the dedupe set bounded: only candles near the newest open matter.
        if period_ms is not None:
            cutoff = max_t - 2 * period_ms
            emitted.intersection_update({t for t in emitted if t >= cutoff})

        self._last_live[resolution] = parsed[-1]
        return events


class LighterStreamClient:
    """Reconnecting async WS client emitting parsed stream events to a callback."""

    def __init__(
        self,
        ws_url: str,
        market_id: int,
        on_event: Callable[[StreamEvent], None],
        config: LiveConfig | None = None,
        candle_resolutions: tuple[str, ...] = DEFAULT_CANDLE_RESOLUTIONS,
    ) -> None:
        if not ws_url.strip():
            raise ValueError("ws_url must be a non-empty URL")
        if market_id < 0:
            raise ValueError(f"market_id must be >= 0, got {market_id}")
        if candle_resolutions == ():
            raise ValueError("candle_resolutions must not be empty")
        self.ws_url = ws_url
        self.market_id = market_id
        self.on_event = on_event
        self.config = config or load_live_config()
        self.candle_resolutions = candle_resolutions
        self.assembler = CandleAssembler()
        self._latest_stats: MarketStats | None = None
        self._stop_event = asyncio.Event()
        self._conn: Any = None
        self.stats: dict[str, int] = {
            "connects": 0,
            "reconnects": 0,
            "messages": 0,
            "unhandled": 0,
            "client_pings": 0,
            "server_pongs": 0,
        }

    def subscription_messages(self) -> list[dict[str, Any]]:
        channels = [f"candle/{self.market_id}/{res}" for res in self.candle_resolutions]
        channels.append(f"market_stats/{self.market_id}")
        return [{"type": "subscribe", "channel": ch} for ch in channels]

    def process_frame(self, msg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[StreamEvent]]:
        """Pure frame handling: return outbound replies and parsed events."""
        mtype = str(msg.get("type", ""))
        if mtype == "connected":
            self._reset_assembler()
            return self.subscription_messages(), [Connected()]
        if mtype == "ping":
            return [{"type": "pong"}], []
        if mtype == "pong":
            # Server ack of our keepalive ping; count it for the 7.1 evidence trail.
            self.stats["server_pongs"] += 1
            return [], []
        if mtype == "shutdown":
            return [], [ServerShutdown(close_in_ms=int(msg.get("close_in_ms", 0)))]
        if mtype in ("subscribed/candle", "update/candle"):
            events = self.assembler.feed(str(msg.get("channel", "")), msg.get("candles") or [])
            return [], events
        if mtype in ("subscribed/market_stats", "update/market_stats"):
            stats = msg.get("market_stats")
            if isinstance(stats, dict) and stats:
                envelope_ts = int(msg.get("timestamp", 0) or 0)
                parsed = _parse_market_stats(stats, envelope_ts)
                # Keep the newest stats on the WS task itself: the chaser polls mid
                # while the runner loop is blocked inside submit_entry_chase (7.2).
                self._latest_stats = parsed
                return [], [MarketStatsUpdate(stats=parsed)]
            return [], []
        if "error" in msg:
            raise RuntimeError(f"stream error message: {msg.get('error')}")
        self.stats["unhandled"] += 1
        logger.warning("Unhandled stream message type=%r", mtype)
        return [], []

    async def latest_mid_price(self) -> float:
        """Newest mid price from the market_stats stream; 0.0 until one arrives.

        The 0.0 default deliberately trips the broker's non-positive-mid guard so an
        unwired stream fails loudly instead of silently approving a chase.
        """
        stats = self._latest_stats
        return 0.0 if stats is None else stats.mid_price

    async def stop(self) -> None:
        self._stop_event.set()
        conn = self._conn
        if conn is not None:
            try:
                await conn.close()
            except Exception:  # noqa: BLE001 - close is best-effort during shutdown
                pass

    async def run(self, connection_factory: Callable[[], Any] | None = None) -> None:
        """Run the reconnect loop until :meth:`stop` is awaited."""
        # Default dials self.ws_url; websockets.connect(url) is awaitable and an
        # async context manager. (Caught live: passing the bare class ignored the URL.)
        factory = connection_factory or (lambda: websockets.connect(self.ws_url))
        while not self._stop_event.is_set():
            try:
                conn = await factory()
                self._conn = conn
                self.stats["connects"] += 1
                async with conn:
                    await self._run_session(conn)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - any drop must reconnect (todo 7.1)
                logger.warning("Stream session ended (%s); reconnecting", exc)
            self._conn = None
            if not self._stop_event.is_set():
                self.stats["reconnects"] += 1
                await asyncio.sleep(self.config.ws_reconnect_delay_s)

    async def _run_session(self, conn: Any) -> None:
        ping_task = asyncio.create_task(self._ping_loop(conn))
        try:
            async for raw in conn:
                self.stats["messages"] += 1
                replies, events = self.process_frame(json.loads(raw))
                for reply in replies:
                    await conn.send(json.dumps(reply))
                for event in events:
                    self.on_event(event)
                if self._stop_event.is_set():
                    return
        finally:
            ping_task.cancel()
            # Secondary cleanup errors must not mask the real session failure that
            # the reconnect loop already logs.
            try:
                await ping_task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - shutdown path
                logger.debug("Ping task ended with error during session cleanup", exc_info=True)

    async def _ping_loop(self, conn: Any) -> None:
        while True:
            await asyncio.sleep(self.config.ws_ping_interval_s)
            await conn.send(json.dumps({"type": "ping"}))
            self.stats["client_pings"] += 1

    def _reset_assembler(self) -> None:
        # A fresh connection starts with a subscribed/candle snapshot; old live state
        # is dropped so the first closed candle after reconnect is still detected.
        self.assembler = CandleAssembler()


def _parse_market_stats(stats: dict[str, Any], message_ts: int = 0) -> MarketStats:
    def f(key: str) -> float:
        value = stats.get(key)
        return 0.0 if value is None else float(value)

    return MarketStats(
        market_id=int(stats.get("market_id", 0)),
        mark_price=f("mark_price"),
        index_price=f("index_price"),
        mid_price=f("mid_price"),
        best_bid_price=f("best_bid_price"),
        best_ask_price=f("best_ask_price"),
        last_trade_price=f("last_trade_price"),
        current_funding_rate=f("current_funding_rate"),
        funding_rate=f("funding_rate"),
        funding_timestamp_ms=int(stats.get("funding_timestamp", 0) or 0),
        premium=f("premium"),
        # The delivery timestamp sits on the envelope, not inside the stats payload.
        timestamp_ms=message_ts,
    )


__all__ = [
    "CandleAssembler",
    "CandleClosed",
    "ClosedCandle",
    "Connected",
    "LighterStreamClient",
    "MarketStats",
    "MarketStatsUpdate",
    "ServerShutdown",
    "StreamEvent",
]
