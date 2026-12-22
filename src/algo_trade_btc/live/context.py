"""Rolling-window market context and per-bar signal evaluation for the live engine.

The builder keeps the full closed-candle history seeded from the processed parquet
files and appends live closed candles from the WebSocket stream. Every evaluation
recomputes the same pure pipeline as the backtest (sensors -> regime -> hysteresis
-> 4H context -> 1H merge -> indicators -> ``resolve_mtf_entry_signal``), so a live
signal is identical to what the backtester would have produced on the same bars
(todo 7.x signal parity). Recompute-per-closed-bar is cheap at 1H/4H cadence.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pandas as pd
import yaml

from algo_trade_btc.backtest.mtf_runner import (
    MtfStrategyConfig,
    align_closed_4h_to_1h,
    build_4h_context,
    compute_mtf_indicators,
    resolve_mtf_entry_signal,
)
from algo_trade_btc.data.warmup import MIN_WARMUP_BARS_4H
from algo_trade_btc.live.ws_client import ClosedCandle
from algo_trade_btc.router import Regime, compute_regime_sensors
from algo_trade_btc.router.hysteresis import HysteresisState, step_hysteresis
from algo_trade_btc.router.state_machine import classify_regime_bar

DEFAULT_CONFIG_PATH = Path("config/default.yaml")


@dataclass(frozen=True)
class RouterParams:
    """Sensor periods and regime thresholds (mirrors the ``router:`` YAML section)."""

    atr_period: int = 14
    atr_baseline_window: int = 50
    adx_period: int = 14
    chop_period: int = 14
    funding_percentile_days: int = 180
    chaos_atr_zscore: float = 2.0
    chaos_atr_ratio: float = 1.5
    funding_low_pct: float = 0.10
    funding_high_pct: float = 0.90
    adx_trending_min: float = 25.0
    adx_ranging_max: float = 20.0
    chop_ranging_min: float = 61.8
    hysteresis_bars: int = 3

    def __post_init__(self) -> None:
        if self.atr_period <= 0 or self.adx_period <= 0 or self.chop_period <= 0:
            raise ValueError("router periods must be > 0")
        if self.atr_baseline_window <= 0 or self.funding_percentile_days <= 0:
            raise ValueError("router windows must be > 0")
        if self.hysteresis_bars != 3:
            raise ValueError(
                f"router.hysteresis_bars must be locked to 3, got {self.hysteresis_bars}"
            )


@dataclass(frozen=True)
class LiveEntrySignal:
    """The live equivalent of one backtest entry tuple."""

    side: Literal["LONG", "SHORT"]
    r_distance: float
    tp_r_multiple: float
    max_hold_bars_1h: int
    breakeven_trigger_r: float


def load_router_params(config_path: Path = DEFAULT_CONFIG_PATH) -> RouterParams:
    """Load the ``router:`` YAML section into explicit parameters."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("router") or {}
    return RouterParams(
        atr_period=int(cfg.get("atr_period", 14)),
        atr_baseline_window=int(cfg.get("atr_baseline_window", 50)),
        adx_period=int(cfg.get("adx_period", 14)),
        chop_period=int(cfg.get("chop_period", 14)),
        funding_percentile_days=int(cfg.get("funding_percentile_days", 180)),
        chaos_atr_zscore=float(cfg.get("chaos_atr_zscore", 2.0)),
        chaos_atr_ratio=float(cfg.get("chaos_atr_ratio", 1.5)),
        funding_low_pct=float(cfg.get("funding_low_pct", 0.10)),
        funding_high_pct=float(cfg.get("funding_high_pct", 0.90)),
        adx_trending_min=float(cfg.get("adx_trending_min", 25.0)),
        adx_ranging_max=float(cfg.get("adx_ranging_max", 20.0)),
        chop_ranging_min=float(cfg.get("chop_ranging_min", 61.8)),
        hysteresis_bars=int(cfg.get("hysteresis_bars", 3)),
    )


class LiveContextBuilder:
    """Feeds closed candles in, hands out regime state and entry signals."""

    def __init__(
        self,
        *,
        df_1h: pd.DataFrame,
        funding_1h: pd.Series,
        df_4h: pd.DataFrame,
        funding_4h: pd.Series,
        strategy: MtfStrategyConfig,
        router: RouterParams | None = None,
    ) -> None:
        self._df_1h = _validate_candles(df_1h, "df_1h")
        self._df_4h = _validate_candles(df_4h, "df_4h")
        self._funding_1h = _validate_funding(funding_1h, self._df_1h)
        self._funding_4h = _validate_funding(funding_4h, self._df_4h)
        self._strategy = strategy
        self._router = router or RouterParams()

        # Replay the seed window through the batch pipeline so the hysteresis state
        # starts exactly where the backtest path would have been on the same bars.
        sensors = self._compute_sensors(self._df_4h)
        fs_enabled = strategy.funding_squeeze_1h.enabled
        funding_extreme_enabled = not (strategy.unblock_funding_when_disabled and not fs_enabled)
        candidates = []
        current = Regime.RANGING
        for _, row in sensors.iterrows():
            current = classify_regime_bar(
                row,
                current,
                chaos_atr_zscore=self._router.chaos_atr_zscore,
                chaos_atr_ratio=self._router.chaos_atr_ratio,
                funding_low_pct=self._router.funding_low_pct,
                funding_high_pct=self._router.funding_high_pct,
                adx_trending_min=self._router.adx_trending_min,
                adx_ranging_max=self._router.adx_ranging_max,
                chop_ranging_min=self._router.chop_ranging_min,
                funding_extreme_enabled=funding_extreme_enabled,
            )
            candidates.append(current)
        if not candidates:
            raise ValueError("4H seed window produced no sensor rows")
        # Mirror apply_regime_hysteresis exactly: the first candidate seeds the state.
        self._hysteresis = HysteresisState(active_regime=candidates[0])
        for candidate in candidates:
            step_hysteresis(
                self._hysteresis, candidate, hysteresis_bars=self._router.hysteresis_bars
            )
        self._active_regime = self._hysteresis.active_regime
        # Lazily rebuilt whenever the last closed 4H bar changes (see evaluate_entry_signal).
        self._ctx_cache: pd.DataFrame | None = None
        self._ctx_cache_key: pd.Timestamp | None = None

    @property
    def active_regime(self) -> Regime:
        return self._active_regime

    @property
    def hysteresis_state(self) -> HysteresisState:
        return self._hysteresis

    @property
    def is_ready(self) -> bool:
        return len(self._df_4h) >= MIN_WARMUP_BARS_4H

    def append_closed_1h(self, candle: ClosedCandle, funding_rate_1h: float) -> None:
        """Append one closed 1H candle and its hourly-equivalent funding rate."""
        self._append_candle(self._df_1h, candle, "1h")
        self._funding_1h.loc[candle.timestamp] = float(funding_rate_1h)

    def append_closed_4h(self, candle: ClosedCandle) -> None:
        """Append one closed 4H candle and advance the regime state machine."""
        self._append_candle(self._df_4h, candle, "4h")
        self._funding_4h.loc[candle.timestamp] = self._funding_4h_at(candle.timestamp)
        self.step_regime()

    def step_regime(self) -> Regime:
        """Recompute sensors and advance hysteresis by one closed 4H bar."""
        sensors = self._compute_sensors(self._df_4h)
        fs_enabled = self._strategy.funding_squeeze_1h.enabled
        funding_extreme_enabled = not (
            self._strategy.unblock_funding_when_disabled and not fs_enabled
        )
        candidate = classify_regime_bar(
            sensors.iloc[-1],
            self._active_regime,
            chaos_atr_zscore=self._router.chaos_atr_zscore,
            chaos_atr_ratio=self._router.chaos_atr_ratio,
            funding_low_pct=self._router.funding_low_pct,
            funding_high_pct=self._router.funding_high_pct,
            adx_trending_min=self._router.adx_trending_min,
            adx_ranging_max=self._router.adx_ranging_max,
            chop_ranging_min=self._router.chop_ranging_min,
            funding_extreme_enabled=funding_extreme_enabled,
        )
        self._active_regime = step_hysteresis(
            self._hysteresis, candidate, hysteresis_bars=self._router.hysteresis_bars
        )
        return self._active_regime

    def evaluate_entry_signal(self) -> LiveEntrySignal | None:
        """Evaluate the MTF entry signal on the latest closed 1H bar (None = no entry)."""
        if not self.is_ready or len(self._df_1h) < 30:
            return None

        # Sensors and 4H context only change when a 4H candle closes; cache them by
        # the last closed 4H bar so hourly evaluation stays cheap.
        last_4h_ts = self._df_4h["timestamp"].iloc[-1]
        if self._ctx_cache_key != last_4h_ts:
            sensors = self._compute_sensors(self._df_4h)
            active_series = pd.Series(
                [self._active_regime.value] * len(self._df_4h), index=self._df_4h.index
            )
            self._ctx_cache = build_4h_context(
                self._df_4h,
                sensors,
                active_series,
                breakout_lookback_bars_4h=self._strategy.breakout_4h.lookback_bars_4h,
                ema200_slope_bars_4h=self._strategy.ema200_slope_bars_4h,
            )
            self._ctx_cache_key = last_4h_ts
        merged = compute_mtf_indicators(align_closed_4h_to_1h(self._df_1h, self._ctx_cache))
        row = merged.iloc[-1]

        atr_1h = float(row["atr14"])
        atr_4h = float(row["atr_14_4h"])
        if not math.isfinite(atr_1h) or atr_1h <= 0 or not math.isfinite(atr_4h) or atr_4h <= 0:
            return None
        vol_base = float(row["vol_ma20"]) if math.isfinite(row["vol_ma20"]) else 0.0

        signal = resolve_mtf_entry_signal(
            row,
            close=float(row["close"]),
            e21=float(row["ema21"]),
            atr_1h=atr_1h,
            atr_4h=atr_4h,
            vol_base=vol_base,
            rsi=float(row["rsi14"]),
            sl_timeframe=self._strategy.sl_timeframe,
            sl_atr_mult=self._strategy.sl_atr_mult,
            sl_atr_4h_mult=self._strategy.sl_atr_4h_mult,
            tp_r_multiple=self._strategy.tp_r_multiple,
            max_hold_bars_1h=self._strategy.max_hold_bars_1h,
            breakeven_trigger_r=self._strategy.breakeven_trigger_r,
            rsi_min=self._strategy.rsi_min,
            rsi_max=self._strategy.rsi_max,
            breakout_cfg=self._strategy.breakout_4h,
            macro_ema200_filter=self._strategy.macro_ema200_filter,
            allow_short=self._strategy.allow_short,
            pullback_1h_enabled=self._strategy.pullback_1h_enabled,
            ema21_pullback_low_mult=self._strategy.ema21_pullback_low_mult,
            ema21_pullback_high_mult=self._strategy.ema21_pullback_high_mult,
            mean_rev_cfg=self._strategy.mean_rev_1h,
            funding_sq_cfg=self._strategy.funding_squeeze_1h,
        )
        if signal is None:
            return None
        side, r_distance, tp_r, hold_bars, be_r = signal
        return LiveEntrySignal(
            side=side,  # type: ignore[arg-type]
            r_distance=r_distance,
            tp_r_multiple=tp_r,
            max_hold_bars_1h=hold_bars,
            breakeven_trigger_r=be_r,
        )

    def _compute_sensors(self, df_4h: pd.DataFrame) -> pd.DataFrame:
        return compute_regime_sensors(
            df_4h,
            self._funding_4h,
            atr_period=self._router.atr_period,
            atr_baseline_window=self._router.atr_baseline_window,
            adx_period=self._router.adx_period,
            chop_period=self._router.chop_period,
            funding_percentile_days=self._router.funding_percentile_days,
        )

    def _funding_4h_at(self, ts: pd.Timestamp) -> float:
        # Hourly-equivalent funding summed over the 4H bucket [ts-4h, ts-1h] (the four
        # hours inside the candle opening at ts-4h), mirroring the resample("4h").sum()
        # in sample_check.load_research_4h_dataset.
        window = self._funding_1h.loc[ts - pd.Timedelta(hours=4) : ts - pd.Timedelta(hours=1)]
        return float(window.sum()) if not window.empty else 0.0

    @staticmethod
    def _append_candle(df: pd.DataFrame, candle: ClosedCandle, label: str) -> None:
        expected = df["timestamp"].iloc[-1] + pd.Timedelta(hours=4 if label == "4h" else 1)
        if candle.timestamp <= df["timestamp"].iloc[-1]:
            raise ValueError(
                f"{label} candle {candle.timestamp} is not newer than the last closed bar "
                f"{df['timestamp'].iloc[-1]}"
            )
        if candle.timestamp != expected:
            raise ValueError(
                f"{label} candle {candle.timestamp} leaves a gap; expected {expected}"
            )
        df.loc[len(df)] = candle.to_df_row()


def _validate_candles(df: pd.DataFrame, name: str) -> pd.DataFrame:
    required = {"timestamp", "open", "high", "low", "close", "volume"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"{name} is missing columns: {sorted(missing)}")
    if df.empty:
        raise ValueError(f"{name} must not be empty")
    if not pd.api.types.is_datetime64_any_dtype(df["timestamp"]):
        raise ValueError(f"{name}.timestamp must be datetime64")
    if df["timestamp"].dt.tz is None:
        raise ValueError(f"{name}.timestamp must be timezone-aware UTC")
    if not df["timestamp"].is_monotonic_increasing:
        raise ValueError(f"{name}.timestamp must be sorted ascending")
    return df.copy().reset_index(drop=True)


def _validate_funding(funding: pd.Series, df: pd.DataFrame, name: str = "funding") -> pd.Series:
    if funding.empty:
        raise ValueError(f"{name} series must not be empty")
    if not isinstance(funding.index, pd.DatetimeIndex):
        raise ValueError(f"{name} must be indexed by timestamp")
    if funding.index.tz is None:
        raise ValueError(f"{name} index must be timezone-aware UTC")
    if funding.index.has_duplicates:
        raise ValueError(f"{name} index must not contain duplicates")
    if funding.index[-1] < df["timestamp"].iloc[-1]:
        raise ValueError(f"{name} must cover the last candle at {df['timestamp'].iloc[-1]}")
    return funding.astype("float64").copy()
