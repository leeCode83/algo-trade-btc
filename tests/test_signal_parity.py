"""Golden signal-parity tests: batch backtest path vs live per-bar path (todo 7.x).

The live engine must produce exactly the same entry signals as the backtester on
identical bars. These tests replay a synthetic market through the LiveContextBuilder
bar-by-bar and compare every evaluation against the batch pipeline used inside
``run_mtf_simulation``.
"""

import numpy as np
import pandas as pd
import pytest

from algo_trade_btc.backtest.mtf_runner import (
    Breakout4HConfig,
    MtfStrategyConfig,
    align_closed_4h_to_1h,
    build_4h_context,
    compute_mtf_indicators,
    resolve_mtf_entry_signal,
)
from algo_trade_btc.live.context import LiveContextBuilder, RouterParams
from algo_trade_btc.live.ws_client import ClosedCandle
from algo_trade_btc.router import (
    apply_regime_hysteresis,
    classify_regime_series,
    compute_regime_sensors,
)

SIGNAL_TUPLE = tuple[str, float, float, int, float]


def _make_market_data(hours: int = 3000) -> tuple[pd.DataFrame, pd.DataFrame, pd.Series, pd.Series]:
    """Deterministic 1H OHLCV + funding with trend, pullback, range, and chaos segments."""
    rng = np.random.default_rng(42)
    idx = pd.date_range("2024-01-01", periods=hours, freq="1h", tz="UTC")

    close = np.empty(hours)
    level = 100.0
    for i in range(hours):
        phase = i % 900
        if phase < 400:  # steady uptrend with small pullbacks
            drift = 0.0012 if phase % 7 != 3 else -0.0008
        elif phase < 450:  # deeper pullback
            drift = -0.002
        elif phase < 850:  # downtrend
            drift = -0.0011 if phase % 7 != 3 else 0.0009
        else:  # sideways range
            drift = 0.0
        level *= 1.0 + drift + rng.normal(0.0, 0.0009)
        close[i] = level

    # A volatility spike to exercise the chaos regime path.
    spike_end = min(1520, hours)
    if spike_end > 1500:
        close[1500:spike_end] *= np.linspace(1.0, 1.06, spike_end - 1500)

    open_ = np.roll(close, 1)
    open_[0] = close[0]
    noise = np.abs(rng.normal(0.0, 0.0015, hours)) * close
    high = np.maximum(open_, close) + noise
    low = np.minimum(open_, close) - noise
    volume = np.abs(rng.normal(100.0, 15.0, hours))

    df_1h = pd.DataFrame(
        {
            "timestamp": idx,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quote_volume": volume * close,
        }
    )

    df_4h = (
        df_1h.set_index("timestamp")
        .resample("4h")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        .reset_index()
    )

    funding_rate = np.where((np.arange(hours) // 24) % 2 == 0, 0.0001, -0.00008)
    funding_rate[::37] = 0.0004  # occasional crowded extremes
    funding_1h = pd.Series(funding_rate, index=idx, name="funding_rate_1h")
    funding_4h = (
        funding_1h.resample("4h")
        .sum()
        .reindex(pd.DatetimeIndex(df_4h["timestamp"]))
        .fillna(0.0)
    )
    funding_4h.index.name = None
    return df_1h, df_4h, funding_1h, funding_4h


def _batch_signals(
    df_1h: pd.DataFrame,
    df_4h: pd.DataFrame,
    funding_1h: pd.Series,
    funding_4h: pd.Series,
    strategy: MtfStrategyConfig,
) -> dict[pd.Timestamp, SIGNAL_TUPLE]:
    """The exact pipeline inside run_mtf_simulation, evaluated on every closed 1H bar."""
    sensors = compute_regime_sensors(df_4h, funding_4h)
    active = apply_regime_hysteresis(
        classify_regime_series(sensors, funding_extreme_enabled=True)
    )
    ctx = build_4h_context(
        df_4h,
        sensors,
        active,
        breakout_lookback_bars_4h=strategy.breakout_4h.lookback_bars_4h,
        ema200_slope_bars_4h=strategy.ema200_slope_bars_4h,
    )
    merged = compute_mtf_indicators(align_closed_4h_to_1h(df_1h, ctx))

    signals: dict[pd.Timestamp, SIGNAL_TUPLE] = {}
    for i in range(len(merged)):
        row = merged.iloc[i]
        atr_1h = float(row["atr14"])
        atr_4h = float(row["atr_14_4h"])
        if not np.isfinite(atr_1h) or atr_1h <= 0 or not np.isfinite(atr_4h) or atr_4h <= 0:
            continue
        vol_base = float(row["vol_ma20"]) if np.isfinite(row["vol_ma20"]) else 0.0
        signal = resolve_mtf_entry_signal(
            row,
            close=float(row["close"]),
            e21=float(row["ema21"]),
            atr_1h=atr_1h,
            atr_4h=atr_4h,
            vol_base=vol_base,
            rsi=float(row["rsi14"]),
            sl_timeframe=strategy.sl_timeframe,
            sl_atr_mult=strategy.sl_atr_mult,
            sl_atr_4h_mult=strategy.sl_atr_4h_mult,
            tp_r_multiple=strategy.tp_r_multiple,
            max_hold_bars_1h=strategy.max_hold_bars_1h,
            breakeven_trigger_r=strategy.breakeven_trigger_r,
            rsi_min=strategy.rsi_min,
            rsi_max=strategy.rsi_max,
            breakout_cfg=strategy.breakout_4h,
            macro_ema200_filter=strategy.macro_ema200_filter,
            allow_short=strategy.allow_short,
            pullback_1h_enabled=strategy.pullback_1h_enabled,
            ema21_pullback_low_mult=strategy.ema21_pullback_low_mult,
            ema21_pullback_high_mult=strategy.ema21_pullback_high_mult,
            mean_rev_cfg=strategy.mean_rev_1h,
            funding_sq_cfg=strategy.funding_squeeze_1h,
        )
        if signal is not None:
            signals[pd.Timestamp(row["timestamp"])] = signal
    return signals


def _candle(row: pd.Series) -> ClosedCandle:
    return ClosedCandle(
        resolution="1h",
        timestamp=pd.Timestamp(row["timestamp"]),
        open=float(row["open"]),
        high=float(row["high"]),
        low=float(row["low"]),
        close=float(row["close"]),
        volume=float(row["volume"]),
        quote_volume=float(row.get("quote_volume", row["volume"] * row["close"])),
    )


def _candle_4h(row: pd.Series) -> ClosedCandle:
    candle = _candle(row)
    return ClosedCandle(
        resolution="4h",
        timestamp=candle.timestamp,
        open=candle.open,
        high=candle.high,
        low=candle.low,
        close=candle.close,
        volume=candle.volume,
        quote_volume=candle.quote_volume,
    )


STRATEGY = MtfStrategyConfig(
    sl_atr_mult=2.5,
    sl_timeframe="4h",
    sl_atr_4h_mult=1.5,
    tp_r_multiple=1.5,
    max_hold_bars_1h=32,
    breakeven_trigger_r=1.0,
    macro_ema200_filter=True,
    allow_short=True,
    rsi_min=40.0,
    rsi_max=60.0,
    breakout_4h=Breakout4HConfig(
        enabled=True,
        allow_short=False,
        lookback_bars_4h=20,
        sl_atr_4h_mult=2.0,
        tp_r_multiple=1.5,
        max_hold_bars_1h=48,
        breakeven_trigger_r=1.0,
    ),
)


def test_live_signals_match_batch_pipeline_bar_by_bar():
    df_1h, df_4h, funding_1h, funding_4h = _make_market_data(hours=1800)
    expected = _batch_signals(df_1h, df_4h, funding_1h, funding_4h, STRATEGY)

    seed_4h_bars = 220  # beyond the 150-bar sensor warmup
    seed_1h_bars = seed_4h_bars * 4
    builder = LiveContextBuilder(
        df_1h=df_1h.iloc[:seed_1h_bars],
        funding_1h=funding_1h.iloc[:seed_1h_bars],
        df_4h=df_4h.iloc[:seed_4h_bars],
        funding_4h=funding_4h.iloc[:seed_4h_bars],
        strategy=STRATEGY,
        router=RouterParams(),
    )
    assert builder.is_ready

    observed: dict[pd.Timestamp, SIGNAL_TUPLE] = {}
    appended_4h = seed_4h_bars
    for i in range(seed_1h_bars, len(df_1h)):
        builder.append_closed_1h(
            _candle(df_1h.iloc[i]), float(funding_1h.iloc[i])
        )
        if (i + 1) % 4 == 0:
            builder.append_closed_4h(_candle_4h(df_4h.iloc[appended_4h]))
            appended_4h += 1

        ts = pd.Timestamp(df_1h.iloc[i]["timestamp"])
        signal = builder.evaluate_entry_signal()
        if signal is not None:
            observed[ts] = (
                signal.side,
                signal.r_distance,
                signal.tp_r_multiple,
                signal.max_hold_bars_1h,
                signal.breakeven_trigger_r,
            )

    comparable = set(expected) & set(observed)
    assert len(comparable) > 20, "parity test must cover a meaningful number of bars"
    for ts in sorted(comparable):
        assert observed[ts] == expected[ts], f"signal drift at {ts}"

    # Every signal the batch pipeline finds inside the live-evaluated range must
    # also be found live (no missed detections, no extra ones).
    live_range = df_1h["timestamp"].iloc[seed_1h_bars:]
    batch_in_range = {ts for ts in expected if ts in set(live_range)}
    assert batch_in_range == set(observed.keys() & batch_in_range)
    assert observed.keys() >= batch_in_range


def test_builder_rejects_gaps_and_stale_candles():
    df_1h, df_4h, funding_1h, funding_4h = _make_market_data(hours=1200)
    seed_1h = 880
    builder = LiveContextBuilder(
        df_1h=df_1h.iloc[:seed_1h],
        funding_1h=funding_1h.iloc[:seed_1h],
        df_4h=df_4h.iloc[:220],
        funding_4h=funding_4h.iloc[:220],
        strategy=STRATEGY,
    )

    stale = _candle(df_1h.iloc[seed_1h - 1])
    with pytest.raises(ValueError, match="not newer"):
        builder.append_closed_1h(stale, 0.0001)

    gapped = _candle(df_1h.iloc[seed_1h + 1])  # skips one hour
    with pytest.raises(ValueError, match="gap"):
        builder.append_closed_1h(gapped, 0.0001)


def test_builder_validates_inputs():
    df_1h, df_4h, funding_1h, funding_4h = _make_market_data(hours=1200)
    with pytest.raises(ValueError, match="timezone-aware"):
        naive = df_1h.copy()
        naive["timestamp"] = naive["timestamp"].dt.tz_localize(None)
        LiveContextBuilder(
            df_1h=naive,
            funding_1h=funding_1h,
            df_4h=df_4h,
            funding_4h=funding_4h,
            strategy=STRATEGY,
        )
    with pytest.raises(ValueError, match="duplicates"):
        dup = pd.concat([funding_1h, funding_1h.iloc[[-1]]])
        LiveContextBuilder(
            df_1h=df_1h,
            funding_1h=dup,
            df_4h=df_4h,
            funding_4h=funding_4h,
            strategy=STRATEGY,
        )
