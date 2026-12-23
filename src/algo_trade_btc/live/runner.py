"""Runnable paper/testnet session launcher for the live engine (todo 7.6).

Start/stop is intentionally process-level: run
``uv run python -m algo_trade_btc.live.runner`` to start a session and Ctrl+C (or
kill) to stop it. Every state mutation is persisted to SQLite, so the next start
resumes exactly where the last one stopped (todo 7.5). The execution mode comes
from ``EXECUTION_MODE`` in ``.env``: DRY_RUN simulates orders locally against live
Testnet market data (no private keys, no orders sent); TESTNET places real
Testnet orders; MAINNET is refused outright (Kelompok 8 is out of scope).
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import lighter
import pandas as pd

from algo_trade_btc.backtest.mtf_runner import load_mtf_strategy_config
from algo_trade_btc.backtest.sample_check import (
    DEFAULT_EXPERIMENT_LOG,
    _next_trial_id,
    append_experiment_log,
)
from algo_trade_btc.execution.margin_guard import MarginSettings
from algo_trade_btc.execution.market_specs import (
    MarketSpec,
    fetch_market_spec,
    load_startup_config,
)
from algo_trade_btc.live.config import LiveConfig, load_live_config, resolve_ws_url
from algo_trade_btc.live.context import LiveContextBuilder, load_router_params
from algo_trade_btc.live.engine import LiveEngine
from algo_trade_btc.live.order_tracker import AccountOrderTracker
from algo_trade_btc.live.paper_broker import PaperBroker
from algo_trade_btc.live.rate_limit import SlidingWindowRateLimiter
from algo_trade_btc.live.signer import build_testnet_signer
from algo_trade_btc.live.state_store import StateStore
from algo_trade_btc.live.telegram import build_notifier_from_env
from algo_trade_btc.live.testnet_broker import TestnetBroker
from algo_trade_btc.live.ws_client import (
    CandleClosed,
    LighterStreamClient,
    MarketStatsUpdate,
    ServerShutdown,
)

PROCESSED_DIR = Path("data/processed")
CANDLE_PAGE_LIMIT = 500  # lighter candles() returns at most 500 per call


def resolve_execution_mode(env_value: str | None) -> str:
    """Map ``EXECUTION_MODE`` to the engine mode; refuse MAINNET outright."""
    value = (env_value or "DRY_RUN").strip().upper()
    if value == "DRY_RUN":
        return "paper"
    if value == "TESTNET":
        return "testnet"
    if value == "MAINNET":
        raise ValueError(
            "MAINNET is not allowed: Kelompok 7 covers DRY_RUN paper trading and "
            "TESTNET only. Go-live requires the Kelompok 6 Holdout gate and the "
            "Kelompok 8 rollout plan."
        )
    raise ValueError(f"EXECUTION_MODE must be DRY_RUN, TESTNET, or MAINNET, got {value!r}")


def load_seed_datasets(processed_dir: Path = PROCESSED_DIR):
    """Load processed parquet candles and funding as the builder's seed window.

    Candles are trimmed to the funding horizon (the funding parquet can end one
    hour before the candle feed); the REST backfill then covers everything from
    this boundary to now, so the builder's coverage check always passes.
    """
    df_1h = pd.read_parquet(processed_dir / "btcusdt_perp_1h.parquet")
    df_4h = pd.read_parquet(processed_dir / "btcusdt_perp_4h.parquet")
    funding_raw = pd.read_parquet(processed_dir / "btcusdt_perp_funding_1h.parquet")
    funding_1h = funding_raw.set_index("timestamp")["funding_rate_1h"].astype("float64")
    df_4h = df_4h.sort_values("timestamp").reset_index(drop=True)

    horizon = min(
        pd.Timestamp(df_1h["timestamp"].iloc[-1]),
        pd.Timestamp(funding_1h.index[-1]),
    )
    df_1h = df_1h.loc[df_1h["timestamp"] <= horizon].reset_index(drop=True)
    df_4h = df_4h.loc[df_4h["timestamp"] <= horizon].reset_index(drop=True)
    funding_1h = funding_1h.loc[:horizon]
    if df_1h.empty or df_4h.empty:
        raise ValueError(
            f"seed datasets are empty after trimming to the funding horizon {horizon}"
        )
    funding_4h = (
        funding_1h.resample("4h")
        .sum()
        .reindex(pd.DatetimeIndex(df_4h["timestamp"]))
        .fillna(0.0)
    )
    return df_1h, funding_1h, df_4h, funding_4h


async def backfill_candles(
    *,
    base_url: str,
    market_id: int,
    resolution: str,
    start_ms: int,
    end_ms: int,
    rate_limiter: SlidingWindowRateLimiter,
) -> list[dict]:
    """Fetch closed candles from the Lighter REST API within the rate budget.

    ``Candle.t`` is milliseconds on both WS and REST wire formats; the defensive
    seconds->ms conversion guards against older deployments.
    """
    if start_ms >= end_ms:
        return []
    collected: list[dict] = []
    window_end = end_ms
    configuration = lighter.Configuration(host=base_url.rstrip("/"))
    async with lighter.ApiClient(configuration) as api_client:
        candle_api = lighter.CandlestickApi(api_client)
        while window_end > start_ms:
            while not rate_limiter.try_acquire():
                await asyncio.sleep(rate_limiter.seconds_until_slot() or 0.5)
            window_start = max(start_ms, window_end - CANDLE_PAGE_LIMIT * _period_ms(resolution))
            response = await candle_api.candles(
                market_id=market_id,
                resolution=resolution,
                start_timestamp=int(window_start // 1000),
                end_timestamp=int(window_end // 1000),
                count_back=CANDLE_PAGE_LIMIT,
            )
            batch = [
                {
                    "t": int(c.t if c.t > 10**12 else c.t * 1000),
                    "o": float(c.o),
                    "h": float(c.h),
                    "l": float(c.l),
                    "c": float(c.c),
                    "v": float(c.v),
                    "V": float(c.V),
                }
                for c in response.c
            ]
            batch = [row for row in batch if start_ms <= row["t"] < end_ms]
            if not batch:
                break
            collected = batch + collected
            oldest = batch[0]["t"]
            if oldest <= window_start:
                break
            window_end = oldest
    return collected


def _period_ms(resolution: str) -> int:
    periods_ms = {"1h": 3_600_000, "4h": 14_400_000}
    if resolution not in periods_ms:
        raise ValueError(f"unsupported backfill resolution {resolution!r}")
    return periods_ms[resolution]


def build_testnet_broker(
    *,
    settings: MarginSettings,
    market_spec: MarketSpec,
    live_config: LiveConfig,
    rate_limiter: SlidingWindowRateLimiter,
    order_api: Any,
    mid_price_fn: Callable[[], Awaitable[float]],
    now_fn: Callable[[], int] | None = None,
    sleep_fn: Callable[[float], Awaitable[None]] | None = None,
    signer: Any | None = None,
) -> TestnetBroker:
    """Assemble the Testnet broker: signer + exchange order tracker + chaser (7.2).

    The caller owns the ``order_api``/ApiClient lifetime; the tracker only borrows it.
    ``signer`` is injectable so offline tests never construct the real SDK client.
    """
    signer = signer if signer is not None else build_testnet_signer(settings)
    tracker = AccountOrderTracker(
        order_api=order_api,
        auth_token_fn=signer.create_auth_token_with_expiry,
        account_index=settings.account_index,
        rate_limiter=rate_limiter,
        sleep_fn=sleep_fn,
    )
    return TestnetBroker(
        signer=signer,
        market_spec=market_spec,
        rate_limiter=rate_limiter,
        config=live_config,
        now_fn=now_fn,
        sleep_fn=sleep_fn,
        order_status_fn=tracker.status,
        mid_price_fn=mid_price_fn,
        resolve_order_index_fn=tracker.order_index,
    )


async def run_session() -> int:
    """Run one engine session until Ctrl+C; returns a process exit code."""
    notifier = build_notifier_from_env()
    live_config = load_live_config()
    mode = resolve_execution_mode(os.getenv("EXECUTION_MODE"))
    base_url, symbol = load_startup_config()
    strategy = load_mtf_strategy_config()
    router = load_router_params()

    # Live REST call: user-approved via running this command (GEMINI.md gate).
    spec: MarketSpec = await fetch_market_spec(base_url=base_url, symbol=symbol)
    print(f"mode={mode} market={spec.symbol} market_id={spec.market_id} url={base_url}")

    df_1h, funding_1h, df_4h, funding_4h = load_seed_datasets()
    builder = LiveContextBuilder(
        df_1h=df_1h,
        funding_1h=funding_1h,
        df_4h=df_4h,
        funding_4h=funding_4h,
        strategy=strategy,
        router=router,
    )

    rate_limiter = SlidingWindowRateLimiter(
        max_requests=live_config.rest_max_requests_per_min, window_seconds=60.0
    )
    now_ms = int(pd.Timestamp.now(tz="UTC").timestamp() * 1000)
    # Backfill the gap between the parquet seed and now so indicators start clean.
    # Funding for backfilled hours ffills the last seed rate; live rates then flow
    # from the market_stats stream (documented approximation, not a selection tool).
    last_seed_ms = int(df_1h["timestamp"].iloc[-1].timestamp() * 1000)
    fill_1h = await backfill_candles(
        base_url=base_url,
        market_id=spec.market_id,
        resolution="1h",
        start_ms=last_seed_ms + 3_600_000,
        end_ms=now_ms,
        rate_limiter=rate_limiter,
    )
    fill_4h = await backfill_candles(
        base_url=base_url,
        market_id=spec.market_id,
        resolution="4h",
        start_ms=int(df_4h["timestamp"].iloc[-1].timestamp() * 1000) + 14_400_000,
        end_ms=now_ms,
        rate_limiter=rate_limiter,
    )
    last_rate = float(funding_1h.iloc[-1])
    from algo_trade_btc.live.ws_client import ClosedCandle

    def _wire_to_candle(row: dict, resolution: str) -> ClosedCandle:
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

    for row in fill_1h:
        builder.append_closed_1h(_wire_to_candle(row, "1h"), last_rate)
    for row in fill_4h:
        builder.append_closed_4h(_wire_to_candle(row, "4h"))
    print(
        f"seed: {len(df_1h)} parquet + {len(fill_1h)} backfilled 1H bars; "
        f"{len(fill_4h)} backfilled 4H bars; regime={builder.active_regime.value}"
    )

    store = StateStore(live_config.state_db_path)
    if mode != "paper":
        # The 7.2 wiring exists (build_testnet_broker), but the engine's testnet
        # path (position/fill handling) is not complete; refusing avoids a session
        # that dies on its first candle. Enabling it is todo Kelompok 7 follow-up.
        raise RuntimeError(
            "TESTNET sessions stay disabled: the engine testnet path (fills, "
            "guardrails, recovery) is not wired yet; use DRY_RUN for now"
        )
    broker = PaperBroker(initial_equity_usdc=live_config.paper_initial_equity_usdc)

    engine = LiveEngine(
        context=builder,
        broker=broker,
        store=store,
        live_config=live_config,
        mode="paper" if mode == "paper" else "testnet",
        notify=notifier.send,
    )

    queue: asyncio.Queue = asyncio.Queue()
    client = LighterStreamClient(
        ws_url=resolve_ws_url(base_url, live_config.ws_url),
        market_id=spec.market_id,
        on_event=queue.put_nowait,
        config=live_config,
    )
    ws_task = asyncio.create_task(client.run())
    last_funding_rate = last_rate
    session_trades = 0
    exit_code = 0
    stats_interval_s = 60.0
    last_stats_s = time.monotonic()
    print("session running; press Ctrl+C to stop")
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=5.0)
            except TimeoutError:
                event = None
            # Wall-clock stats line so a busy market_stats stream cannot starve it
            # (observability for the 7.1/7.6 live numeric targets).
            now_s = time.monotonic()
            if now_s - last_stats_s >= stats_interval_s:
                print(
                    f"[stats] ws={client.stats} rest_acquires={rate_limiter.calls_made} "
                    f"rest_window={rate_limiter.window_count()}",
                    flush=True,
                )
                last_stats_s = now_s
            if event is None:
                continue
            if isinstance(event, CandleClosed):
                candle_ms = int(event.candle.timestamp.timestamp() * 1000)
                if event.candle.resolution == "1h":
                    await engine.on_closed_1h(event.candle, last_funding_rate, now_ms=candle_ms)
                else:
                    await engine.on_closed_4h(event.candle, now_ms=candle_ms)
            elif isinstance(event, MarketStatsUpdate):
                stats = event.stats
                if stats.mark_price > 0:
                    last_funding_rate = stats.current_funding_rate
                    await engine.on_mark_tick(
                        stats.mark_price,
                        ts_ms=stats.timestamp_ms,
                        funding_rate_1h=stats.current_funding_rate,
                    )
            elif isinstance(event, ServerShutdown):
                print(f"server shutdown in {event.close_in_ms}ms; reconnecting via client")
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("stop requested; flushing state")
    finally:
        await client.stop()
        ws_task.cancel()
        try:
            await ws_task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 - shutdown path
            pass
        session_trades = len(store.load_recent_trades(since_ms=0))
        session_state = store.load_bot_state()
        append_experiment_log(
            DEFAULT_EXPERIMENT_LOG,
            {
                "trial_id": _next_trial_id(DEFAULT_EXPERIMENT_LOG),
                "timestamp_utc": pd.Timestamp.now(tz="UTC").isoformat(),
                "split": "live_paper_session",
                "holdout_access_count": 0,
                "note": f"session end mode={mode}; engineering validation only (no Holdout pass)",
                "params": {
                    "mode": mode,
                    "symbol": spec.symbol,
                    "market_id": spec.market_id,
                    "base_url": base_url,
                },
                "diagnostics": {
                    "trades": session_trades,
                    "equity_usdc": None if session_state is None else session_state.equity_usdc,
                    "active_regime": None if session_state is None else session_state.active_regime,
                },
            },
        )
        print(
            f"session ended: trades={session_trades} "
            f"equity={None if session_state is None else round(session_state.equity_usdc, 4)}"
        )
        store.close()
    return exit_code


def main() -> None:
    """Entry point: run one session to completion (Ctrl+C to stop)."""
    try:
        code = asyncio.run(run_session())
    except ValueError as exc:
        print(f"startup refused: {exc}")
        code = 2
    sys.exit(code)


if __name__ == "__main__":
    main()
