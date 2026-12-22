"""Causal multi-timeframe backtest runner: 4H regime compass + 1H pullback entry."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
import yaml

from algo_trade_btc.backtest.compounded import (
    format_compounded_report,
    simulate_compounded_equity,
)
from algo_trade_btc.backtest.costs import (
    DEFAULT_CONFIG_PATH,
    BacktestCostModel,
    apply_taker_slippage,
    is_entry_limit_filled,
    load_cost_model,
)
from algo_trade_btc.backtest.intrabar import resolve_intrabar_exit
from algo_trade_btc.backtest.metrics import (
    DiagnosticReport,
    TradeRecord,
    build_diagnostic_report,
    compute_consistency_metrics,
    format_consistency_report,
    format_diagnostic_report,
)
from algo_trade_btc.backtest.monte_carlo import (
    run_compounded_monte_carlo,
    run_monte_carlo_dd95,
)
from algo_trade_btc.backtest.sample_check import (
    DEFAULT_EXPERIMENT_LOG,
    DEFAULT_PROCESSED_DIR,
    _next_trial_id,
    append_experiment_log,
    evaluate_sample_adequacy,
    load_research_4h_dataset,
)
from algo_trade_btc.backtest.walk_forward import _filter_window_trades, compute_trade_metrics
from algo_trade_btc.data.splits import DEFAULT_SPLITS_PATH, load_split_config
from algo_trade_btc.risk import load_drawdown_throttle_config, load_hwm_reserve_ratio
from algo_trade_btc.router import (
    Regime,
    apply_regime_hysteresis,
    classify_regime_series,
    compute_regime_sensors,
)


def _compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_c = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_c).abs(), (df["low"] - prev_c).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()


def _compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    return (100.0 - 100.0 / (1.0 + rs)).fillna(50.0)


@dataclass(frozen=True)
class Breakout4HConfig:
    """Parameters for the secondary 4H closed-bar Donchian breakout sleeve."""

    enabled: bool = True
    allow_short: bool = True
    lookback_bars_4h: int = 20
    sl_atr_4h_mult: float = 2.0
    tp_r_multiple: float = 2.5
    max_hold_bars_1h: int = 48
    breakeven_trigger_r: float = 1.0

    def __post_init__(self) -> None:
        if self.lookback_bars_4h < 2:
            raise ValueError(f"lookback_bars_4h must be >= 2, got {self.lookback_bars_4h}")
        if self.sl_atr_4h_mult <= 0 or self.tp_r_multiple <= 0:
            raise ValueError("breakout_4h SL/TP multipliers must be > 0")


@dataclass(frozen=True)
class MeanRev1HConfig:
    """Parameters for the 1H mean-reversion sleeve active in RANGING regimes (R2-D)."""

    enabled: bool = False
    rsi_oversold: float = 30.0
    rsi_overbought: float = 70.0
    ema21_stretch_pct: float = 0.01
    sl_atr_4h_mult: float = 1.5
    tp_r_multiple: float = 0.9
    max_hold_bars_1h: int = 24
    breakeven_trigger_r: float = 0.6


@dataclass(frozen=True)
class FundingSqueeze1HConfig:
    """Parameters for 1H extreme-negative-funding squeeze sleeve (R2-D backup)."""

    enabled: bool = False
    funding_low_pct: float = 0.10
    sl_atr_4h_mult: float = 1.5
    tp_r_multiple: float = 1.0
    max_hold_bars_1h: int = 24
    breakeven_trigger_r: float = 0.6


@dataclass(frozen=True)
class MtfStrategyConfig:
    """Externalized parameters for the causal 4H-compass + 1H-pullback & 4H-breakout system."""

    sl_atr_mult: float = 2.5
    sl_timeframe: Literal["1h", "4h"] = "4h"
    sl_atr_4h_mult: float = 1.5
    tp_r_multiple: float = 3.0
    max_hold_bars_1h: int = 32
    breakeven_trigger_r: float = 1.0
    breakeven_offset_r: float = 0.0
    partial_tp_enabled: bool = False
    partial_tp_r: float = 1.0
    partial_tp_fraction: float = 0.5
    macro_ema200_filter: bool = False
    allow_short: bool = True
    rsi_min: float = 40.0
    rsi_max: float = 60.0
    loss_cooldown_bars: int = 8
    unblock_funding_when_disabled: bool = False
    pullback_1h_enabled: bool = True
    ema200_slope_bars_4h: int = 0
    ema21_pullback_low_mult: float = 0.99
    ema21_pullback_high_mult: float = 1.003
    breakout_4h: Breakout4HConfig = field(default_factory=Breakout4HConfig)
    mean_rev_1h: MeanRev1HConfig = field(default_factory=MeanRev1HConfig)
    funding_squeeze_1h: FundingSqueeze1HConfig = field(default_factory=FundingSqueeze1HConfig)

    def __post_init__(self) -> None:
        if self.sl_timeframe not in ("1h", "4h"):
            raise ValueError(f"sl_timeframe must be '1h' or '4h', got {self.sl_timeframe!r}")
        if not (0.0 < self.partial_tp_fraction < 1.0):
            raise ValueError(
                f"partial_tp_fraction must be in (0, 1), got {self.partial_tp_fraction}"
            )
        if self.partial_tp_r <= 0:
            raise ValueError(f"partial_tp_r must be > 0, got {self.partial_tp_r}")
        if self.loss_cooldown_bars < 0:
            raise ValueError(
                f"loss_cooldown_bars must be >= 0, got {self.loss_cooldown_bars}"
            )
        if self.ema200_slope_bars_4h < 0:
            raise ValueError(
                f"ema200_slope_bars_4h must be >= 0, got {self.ema200_slope_bars_4h}"
            )
        if not (0.0 < self.ema21_pullback_low_mult <= self.ema21_pullback_high_mult):
            raise ValueError(
                "ema21_pullback multipliers must satisfy 0 < low <= high, got "
                f"{self.ema21_pullback_low_mult}, {self.ema21_pullback_high_mult}"
            )


def load_mtf_strategy_config(config_path: Path = DEFAULT_CONFIG_PATH) -> MtfStrategyConfig:
    """Load ``MtfStrategyConfig`` from YAML config."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("mtf_strategy") or {}
    bo_cfg = cfg.get("breakout_4h") or {}
    mr_cfg = cfg.get("mean_rev_1h") or {}
    fs_cfg = cfg.get("funding_squeeze_1h") or {}
    breakout = Breakout4HConfig(
        enabled=bool(bo_cfg.get("enabled", True)),
        allow_short=bool(bo_cfg.get("allow_short", True)),
        lookback_bars_4h=int(bo_cfg.get("lookback_bars_4h", 20)),
        sl_atr_4h_mult=float(bo_cfg.get("sl_atr_4h_mult", 2.0)),
        tp_r_multiple=float(bo_cfg.get("tp_r_multiple", 2.5)),
        max_hold_bars_1h=int(bo_cfg.get("max_hold_bars_1h", 48)),
        breakeven_trigger_r=float(bo_cfg.get("breakeven_trigger_r", 1.0)),
    )
    mean_rev = MeanRev1HConfig(
        enabled=bool(mr_cfg.get("enabled", False)),
        rsi_oversold=float(mr_cfg.get("rsi_oversold", 30.0)),
        rsi_overbought=float(mr_cfg.get("rsi_overbought", 70.0)),
        ema21_stretch_pct=float(mr_cfg.get("ema21_stretch_pct", 0.01)),
        sl_atr_4h_mult=float(mr_cfg.get("sl_atr_4h_mult", 1.5)),
        tp_r_multiple=float(mr_cfg.get("tp_r_multiple", 0.9)),
        max_hold_bars_1h=int(mr_cfg.get("max_hold_bars_1h", 24)),
        breakeven_trigger_r=float(mr_cfg.get("breakeven_trigger_r", 0.6)),
    )
    funding_sq = FundingSqueeze1HConfig(
        enabled=bool(fs_cfg.get("enabled", False)),
        funding_low_pct=float(fs_cfg.get("funding_low_pct", 0.10)),
        sl_atr_4h_mult=float(fs_cfg.get("sl_atr_4h_mult", 1.5)),
        tp_r_multiple=float(fs_cfg.get("tp_r_multiple", 1.0)),
        max_hold_bars_1h=int(fs_cfg.get("max_hold_bars_1h", 24)),
        breakeven_trigger_r=float(fs_cfg.get("breakeven_trigger_r", 0.6)),
    )
    sl_tf_raw = str(cfg.get("sl_timeframe", "4h")).lower()
    sl_tf: Literal["1h", "4h"] = "1h" if sl_tf_raw == "1h" else "4h"
    return MtfStrategyConfig(
        sl_atr_mult=float(cfg.get("sl_atr_mult", 2.5)),
        sl_timeframe=sl_tf,
        sl_atr_4h_mult=float(cfg.get("sl_atr_4h_mult", 1.5)),
        tp_r_multiple=float(cfg.get("tp_r_multiple", 3.0)),
        max_hold_bars_1h=int(cfg.get("max_hold_bars_1h", 32)),
        breakeven_trigger_r=float(cfg.get("breakeven_trigger_r", 1.0)),
        breakeven_offset_r=float(cfg.get("breakeven_offset_r", 0.0)),
        partial_tp_enabled=bool(cfg.get("partial_tp_enabled", False)),
        partial_tp_r=float(cfg.get("partial_tp_r", 1.0)),
        partial_tp_fraction=float(cfg.get("partial_tp_fraction", 0.5)),
        macro_ema200_filter=bool(cfg.get("macro_ema200_filter", False)),
        allow_short=bool(cfg.get("allow_short", True)),
        rsi_min=float(cfg.get("rsi_min", 40.0)),
        rsi_max=float(cfg.get("rsi_max", 60.0)),
        loss_cooldown_bars=int(cfg.get("loss_cooldown_bars", 8)),
        unblock_funding_when_disabled=bool(cfg.get("unblock_funding_when_disabled", False)),
        pullback_1h_enabled=bool(cfg.get("pullback_1h_enabled", True)),
        ema200_slope_bars_4h=int(cfg.get("ema200_slope_bars_4h", 0)),
        ema21_pullback_low_mult=float(cfg.get("ema21_pullback_low_mult", 0.99)),
        ema21_pullback_high_mult=float(cfg.get("ema21_pullback_high_mult", 1.003)),
        breakout_4h=breakout,
        mean_rev_1h=mean_rev,
        funding_squeeze_1h=funding_sq,
    )


def resolve_mtf_entry_signal(
    row: pd.Series,
    *,
    close: float,
    e21: float,
    atr_1h: float,
    atr_4h: float,
    vol_base: float,
    rsi: float,
    sl_timeframe: Literal["1h", "4h"],
    sl_atr_mult: float,
    sl_atr_4h_mult: float,
    tp_r_multiple: float,
    max_hold_bars_1h: int,
    breakeven_trigger_r: float,
    rsi_min: float,
    rsi_max: float,
    breakout_cfg: Breakout4HConfig,
    macro_ema200_filter: bool = False,
    allow_short: bool = True,
    pullback_1h_enabled: bool = True,
    ema21_pullback_low_mult: float = 0.99,
    ema21_pullback_high_mult: float = 1.003,
    mean_rev_cfg: MeanRev1HConfig | None = None,
    funding_sq_cfg: FundingSqueeze1HConfig | None = None,
) -> tuple[str, float, float, int, float] | None:
    """Resolve Priority 1 (1H TrendPullback) then Priority 2 (4H Range Breakout) causally.

    Public so the live/paper engine evaluates signals through the exact same
    pure function as the backtest (one source of truth; todo 7.x signal parity).
    """
    regime_val = str(row["active_regime"])
    if regime_val == Regime.HIGH_VOL_CHAOS.value:
        return None

    c4 = float(row["close_4h"])
    ema200_4h = float(row["ema_200_4h"])
    macro_long_ok = (not macro_ema200_filter) or (c4 > ema200_4h)
    macro_short_ok = (not macro_ema200_filter) or (c4 < ema200_4h)

    # Priority 1: 1H pullback aligned with closed 4H TRENDING regime.
    if (
        pullback_1h_enabled
        and regime_val == Regime.TRENDING.value
        and float(row["volume"]) >= vol_base
        and rsi_min <= rsi <= rsi_max
    ):
        slope_up_ok = bool(row.get("ema200_slope_up_4h", True))
        slope_dn_ok = bool(row.get("ema200_slope_dn_4h", True))
        up_trend = (
            float(row["ema_20_4h"]) > float(row["ema_50_4h"]) > ema200_4h and slope_up_ok
        )
        dn_trend = (
            float(row["ema_20_4h"]) < float(row["ema_50_4h"]) < ema200_4h and slope_dn_ok
        )
        side: str | None = None
        if (
            up_trend
            and macro_long_ok
            and e21 * ema21_pullback_low_mult <= close <= e21 * ema21_pullback_high_mult
        ):
            side = "LONG"
        elif (
            allow_short
            and dn_trend
            and macro_short_ok
            and e21 * (2.0 - ema21_pullback_high_mult)
            <= close
            <= e21 * (2.0 - ema21_pullback_low_mult)
        ):
            side = "SHORT"
        if side is not None:
            r_dist = atr_4h * sl_atr_4h_mult if sl_timeframe == "4h" else atr_1h * sl_atr_mult
            return side, r_dist, tp_r_multiple, max_hold_bars_1h, breakeven_trigger_r

    # Priority 2: Uncorrelated 4H closed-bar Donchian breakout (evaluated once per 4H close).
    if breakout_cfg.enabled and pd.notna(row["close_time"]):
        is_4h_close = pd.Timestamp(row["timestamp"]) == pd.Timestamp(row["close_time"])
        hi = float(row["donchian_high_4h"])
        lo = float(row["donchian_low_4h"])
        if is_4h_close and np.isfinite(hi) and np.isfinite(lo):
            if c4 > hi and macro_long_ok and float(row["ema_20_4h"]) >= float(row["ema_50_4h"]):
                return (
                    "LONG",
                    atr_4h * breakout_cfg.sl_atr_4h_mult,
                    breakout_cfg.tp_r_multiple,
                    breakout_cfg.max_hold_bars_1h,
                    breakout_cfg.breakeven_trigger_r,
                )
            if (
                allow_short
                and breakout_cfg.allow_short
                and c4 < lo
                and macro_short_ok
                and float(row["ema_20_4h"]) <= float(row["ema_50_4h"])
            ):
                return (
                    "SHORT",
                    atr_4h * breakout_cfg.sl_atr_4h_mult,
                    breakout_cfg.tp_r_multiple,
                    breakout_cfg.max_hold_bars_1h,
                    breakout_cfg.breakeven_trigger_r,
                )

    # Priority 3 (R2-D): 1H Mean Reversion active strictly in 4H RANGING regime.
    if mean_rev_cfg is not None and mean_rev_cfg.enabled and regime_val == Regime.RANGING.value:
        stretch = mean_rev_cfg.ema21_stretch_pct
        if rsi < mean_rev_cfg.rsi_oversold and close <= e21 * (1.0 - stretch):
            return (
                "LONG",
                atr_4h * mean_rev_cfg.sl_atr_4h_mult,
                mean_rev_cfg.tp_r_multiple,
                mean_rev_cfg.max_hold_bars_1h,
                mean_rev_cfg.breakeven_trigger_r,
            )
        if rsi > mean_rev_cfg.rsi_overbought and close >= e21 * (1.0 + stretch):
            return (
                "SHORT",
                atr_4h * mean_rev_cfg.sl_atr_4h_mult,
                mean_rev_cfg.tp_r_multiple,
                mean_rev_cfg.max_hold_bars_1h,
                mean_rev_cfg.breakeven_trigger_r,
            )

    # Priority 4 (R2-D backup): Long-only extreme negative funding squeeze (Memon et al. 2026).
    if (
        funding_sq_cfg is not None
        and funding_sq_cfg.enabled
        and regime_val == Regime.FUNDING_EXTREME.value
        and float(row["funding_pct_180d"]) < funding_sq_cfg.funding_low_pct
        and close > e21
    ):
        return (
            "LONG",
            atr_4h * funding_sq_cfg.sl_atr_4h_mult,
            funding_sq_cfg.tp_r_multiple,
            funding_sq_cfg.max_hold_bars_1h,
            funding_sq_cfg.breakeven_trigger_r,
        )

    return None


def align_closed_4h_to_1h(df_1h: pd.DataFrame, df_4h_ctx: pd.DataFrame) -> pd.DataFrame:
    """Attach the latest *closed* 4H regime row to each 1H bar (0 look-ahead).

    A 4H bar opening at ``t`` closes at ``t + 4h``, so it is only exposed to
    1H bars with ``timestamp >= t + 4h``.
    """
    ctx = df_4h_ctx.copy()
    ctx["close_time"] = ctx["timestamp"] + pd.Timedelta(hours=4)
    return pd.merge_asof(
        df_1h.sort_values("timestamp"),
        ctx.drop(columns=["timestamp"]).sort_values("close_time"),
        left_on="timestamp",
        right_on="close_time",
        direction="backward",
    )


def build_4h_context(
    df_4h: pd.DataFrame,
    sensors_4h: pd.DataFrame,
    active_4h: pd.Series,
    *,
    breakout_lookback_bars_4h: int,
    ema200_slope_bars_4h: int = 0,
) -> pd.DataFrame:
    """Assemble the causal 4H context frame consumed by ``resolve_mtf_entry_signal``.

    Public so the live engine builds context identically to the backtest. Donchian
    extremes are shifted by 1 closed 4H bar so breakout comparisons have 0 look-ahead.
    """
    if breakout_lookback_bars_4h <= 0:
        raise ValueError(
            f"breakout_lookback_bars_4h must be > 0, got {breakout_lookback_bars_4h}"
        )
    if ema200_slope_bars_4h < 0:
        raise ValueError(f"ema200_slope_bars_4h must be >= 0, got {ema200_slope_bars_4h}")

    lb = breakout_lookback_bars_4h
    don_hi = df_4h["high"].shift(1).rolling(lb, min_periods=lb).max()
    don_lo = df_4h["low"].shift(1).rolling(lb, min_periods=lb).min()

    ema200_s = sensors_4h["ema_200"]
    if ema200_slope_bars_4h > 0:
        slope_up = (ema200_s > ema200_s.shift(ema200_slope_bars_4h)).fillna(False)
        slope_dn = (ema200_s < ema200_s.shift(ema200_slope_bars_4h)).fillna(False)
    else:
        slope_up = pd.Series(True, index=df_4h.index)
        slope_dn = pd.Series(True, index=df_4h.index)

    return pd.DataFrame(
        {
            "timestamp": df_4h["timestamp"].to_numpy(),
            "active_regime": active_4h.to_numpy(),
            "ema_20_4h": sensors_4h["ema_20"].to_numpy(),
            "ema_50_4h": sensors_4h["ema_50"].to_numpy(),
            "ema_200_4h": ema200_s.to_numpy(),
            "ema200_slope_up_4h": slope_up.to_numpy(),
            "ema200_slope_dn_4h": slope_dn.to_numpy(),
            "atr_14_4h": sensors_4h["atr_14"].to_numpy(),
            "funding_pct_180d": sensors_4h["funding_pct_180d"].to_numpy(),
            "close_4h": df_4h["close"].to_numpy(),
            "donchian_high_4h": don_hi.to_numpy(),
            "donchian_low_4h": don_lo.to_numpy(),
        }
    )


def compute_mtf_indicators(merged: pd.DataFrame) -> pd.DataFrame:
    """Add ema21 / atr14 / rsi14 / volume MA columns to the merged 1H frame.

    The volume baseline is shifted by 1 bar so the current candle never inflates
    its own 20-bar average (0 look-ahead).
    """
    out = merged.copy()
    out["ema21"] = merged["close"].ewm(span=21, adjust=False).mean()
    out["atr14"] = _compute_atr(merged, 14)
    out["rsi14"] = _compute_rsi(merged["close"], 14)
    out["vol_ma20"] = merged["volume"].shift(1).rolling(20, min_periods=20).mean()
    return out


def run_mtf_simulation(
    df_1h: pd.DataFrame,
    funding_1h: pd.Series,
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    *,
    warmup_end: pd.Timestamp,
    cost_model: BacktestCostModel,
    sl_atr_mult: float = 2.5,
    sl_timeframe: Literal["1h", "4h"] = "4h",
    sl_atr_4h_mult: float = 1.5,
    tp_r_multiple: float = 3.0,
    max_hold_bars_1h: int = 32,
    breakeven_trigger_r: float = 1.0,
    breakeven_offset_r: float = 0.0,
    partial_tp_enabled: bool = False,
    partial_tp_r: float = 1.0,
    partial_tp_fraction: float = 0.5,
    macro_ema200_filter: bool = False,
    allow_short: bool = True,
    rsi_min: float = 40.0,
    rsi_max: float = 60.0,
    loss_cooldown_bars: int = 8,
    unblock_funding_when_disabled: bool = False,
    pullback_1h_enabled: bool = True,
    ema200_slope_bars_4h: int = 0,
    ema21_pullback_low_mult: float = 0.99,
    ema21_pullback_high_mult: float = 1.003,
    breakout_4h: Breakout4HConfig | None = None,
    mean_rev_1h: MeanRev1HConfig | None = None,
    funding_squeeze_1h: FundingSqueeze1HConfig | None = None,
) -> tuple[list[TradeRecord], DiagnosticReport]:
    """Run deterministic 4H-compass + 1H-pullback & 4H-breakout simulation (T+1)."""
    if loss_cooldown_bars < 0:
        raise ValueError(f"loss_cooldown_bars must be >= 0, got {loss_cooldown_bars}")
    if sl_timeframe not in ("1h", "4h"):
        raise ValueError(f"sl_timeframe must be '1h' or '4h', got {sl_timeframe!r}")
    bo_cfg = breakout_4h if breakout_4h is not None else Breakout4HConfig(enabled=False)

    sensors_4h = compute_regime_sensors(df_4h, funding_4h)
    fs_enabled = funding_squeeze_1h is not None and funding_squeeze_1h.enabled
    funding_extreme_enabled = not (unblock_funding_when_disabled and not fs_enabled)
    active_4h = apply_regime_hysteresis(
        classify_regime_series(sensors_4h, funding_extreme_enabled=funding_extreme_enabled)
    )

    ctx_4h = build_4h_context(
        df_4h,
        sensors_4h,
        active_4h,
        breakout_lookback_bars_4h=bo_cfg.lookback_bars_4h,
        ema200_slope_bars_4h=ema200_slope_bars_4h,
    )
    merged = compute_mtf_indicators(align_closed_4h_to_1h(df_1h, ctx_4h))

    funding_arr = funding_1h.to_numpy(dtype="float64")
    trades: list[TradeRecord] = []
    open_side: str | None = None
    open_entry_time: pd.Timestamp | None = None
    open_sl = open_tp = open_be = open_entry = open_ef = open_r = 0.0
    open_ptp = 0.0
    open_idx = 0
    open_hold_bars = max_hold_bars_1h
    partial_taken = False
    leg1_gross_r = leg1_fund_r = leg1_slip_r = 0.0
    cooldown_until_idx = -1

    mask_after = merged["timestamp"] >= warmup_end
    if not bool(mask_after.any()):
        return [], build_diagnostic_report(
            [], total_hours=1.0, risk_per_trade_pct=cost_model.risk_per_trade_pct
        )
    start_idx = int(mask_after.idxmax())

    for i in range(start_idx, len(merged) - 1):
        nb = merged.iloc[i + 1]
        nts = pd.Timestamp(nb["timestamp"])

        if open_side is not None and open_entry_time is not None:
            direction = 1.0 if open_side == "LONG" else -1.0
            # Check conservative SL vs partial TP first when partial TP has not yet been taken.
            if partial_tp_enabled and not partial_taken:
                ptp_reason, ptp_raw = resolve_intrabar_exit(
                    side=open_side,  # type: ignore[arg-type]
                    bar_open=float(nb["open"]),
                    bar_high=float(nb["high"]),
                    bar_low=float(nb["low"]),
                    stop_loss=open_sl,
                    take_profit=open_ptp,
                )
                if ptp_reason == "TP" and ptp_raw is not None:
                    ef_p = apply_taker_slippage(
                        ptp_raw,
                        side=open_side,  # type: ignore[arg-type]
                        is_entry=False,
                        slippage_bps=cost_model.effective_tp_slippage_bps,
                    )
                    leg1_gross_r = direction * (ptp_raw - open_entry) / open_r
                    leg1_slip_r = -(abs(open_ef - open_entry) + abs(ef_p - ptp_raw)) / open_r
                    fund_p = float(funding_arr[open_idx + 1 : i + 2].sum())
                    leg1_fund_r = -direction * fund_p * (open_entry / open_r)
                    partial_taken = True
                    open_sl = (
                        max(open_sl, open_entry)
                        if open_side == "LONG"
                        else min(open_sl, open_entry)
                    )

            reason, raw_exit = resolve_intrabar_exit(
                side=open_side,  # type: ignore[arg-type]
                bar_open=float(nb["open"]),
                bar_high=float(nb["high"]),
                bar_low=float(nb["low"]),
                stop_loss=open_sl,
                take_profit=open_tp,
            )
            time_stopped = False
            if reason is None and (i + 1 - open_idx) >= open_hold_bars:
                reason, raw_exit = "SL", float(nb["close"])
                time_stopped = True

            if reason is not None and raw_exit is not None:
                # Maker Limit reduceOnly TP orders pay tp_slippage_bps; SL/time-stop pay taker.
                exit_slip_bps = (
                    cost_model.effective_tp_slippage_bps
                    if (reason == "TP" and not time_stopped)
                    else cost_model.effective_exit_slippage_bps
                )
                ef = apply_taker_slippage(
                    raw_exit,
                    side=open_side,  # type: ignore[arg-type]
                    is_entry=False,
                    slippage_bps=exit_slip_bps,
                )
                leg2_gross_r = direction * (raw_exit - open_entry) / open_r
                leg2_slip_r = -(abs(open_ef - open_entry) + abs(ef - raw_exit)) / open_r
                fund_sum = float(funding_arr[open_idx + 1 : i + 2].sum())
                leg2_fund_r = -direction * fund_sum * (open_entry / open_r)
                if partial_taken:
                    w1 = partial_tp_fraction
                    w2 = 1.0 - w1
                    gross_r = w1 * leg1_gross_r + w2 * leg2_gross_r
                    slip_r = w1 * leg1_slip_r + w2 * leg2_slip_r
                    fund_r = w1 * leg1_fund_r + w2 * leg2_fund_r
                else:
                    gross_r = leg2_gross_r
                    slip_r = leg2_slip_r
                    fund_r = leg2_fund_r
                net_r = gross_r + fund_r + slip_r
                trades.append(
                    TradeRecord(
                        side=open_side,  # type: ignore[arg-type]
                        entry_time=open_entry_time,
                        exit_time=nts,
                        gross_r=gross_r,
                        funding_r=fund_r,
                        slippage_r=slip_r,
                        net_r=net_r,
                        entry_price=open_entry,
                        sl_distance_pct=(open_r / open_entry) if open_entry > 0 else None,
                    )
                )
                # Prevent immediate whipsaw re-entry into an unstable move after a loss.
                if net_r < 0.0 and loss_cooldown_bars > 0:
                    cooldown_until_idx = (i + 1) + loss_cooldown_bars
                open_side = None
                open_entry_time = None
                partial_taken = False
            else:
                if open_side == "LONG" and float(nb["high"]) >= open_be:
                    open_sl = max(open_sl, open_entry + open_r * breakeven_offset_r)
                elif open_side == "SHORT" and float(nb["low"]) <= open_be:
                    open_sl = min(open_sl, open_entry - open_r * breakeven_offset_r)
            continue

        if i < cooldown_until_idx:
            continue

        row = merged.iloc[i]
        atr_1h = float(row["atr14"])
        atr_4h = float(row["atr_14_4h"])
        if not np.isfinite(atr_1h) or atr_1h <= 0 or not np.isfinite(atr_4h) or atr_4h <= 0:
            continue
        vol_base = (
            float(row["vol_ma20"]) if np.isfinite(row["vol_ma20"]) else 0.0
        )
        rsi = float(row["rsi14"])
        signal = resolve_mtf_entry_signal(
            row,
            close=float(row["close"]),
            e21=float(row["ema21"]),
            atr_1h=atr_1h,
            atr_4h=atr_4h,
            vol_base=vol_base,
            rsi=rsi,
            sl_timeframe=sl_timeframe,
            sl_atr_mult=sl_atr_mult,
            sl_atr_4h_mult=sl_atr_4h_mult,
            tp_r_multiple=tp_r_multiple,
            max_hold_bars_1h=max_hold_bars_1h,
            breakeven_trigger_r=breakeven_trigger_r,
            rsi_min=rsi_min,
            rsi_max=rsi_max,
            breakout_cfg=bo_cfg,
            macro_ema200_filter=macro_ema200_filter,
            allow_short=allow_short,
            pullback_1h_enabled=pullback_1h_enabled,
            ema21_pullback_low_mult=ema21_pullback_low_mult,
            ema21_pullback_high_mult=ema21_pullback_high_mult,
            mean_rev_cfg=mean_rev_1h,
            funding_sq_cfg=funding_squeeze_1h,
        )

        if signal is not None:
            side, chosen_r, chosen_tp_r, chosen_hold, chosen_be_r = signal
            limit_price = float(nb["open"])
            if not is_entry_limit_filled(
                side=side,  # type: ignore[arg-type]
                limit_price=limit_price,
                bar_high=float(nb["high"]),
                bar_low=float(nb["low"]),
                entry_fill_mode=cost_model.entry_fill_mode,
                touch_buffer_bps=cost_model.touch_buffer_bps,
            ):
                continue
            open_side = side
            open_entry = limit_price
            open_entry_time = nts
            open_idx = i + 1
            open_ef = apply_taker_slippage(
                open_entry,
                side=side,  # type: ignore[arg-type]
                is_entry=True,
                slippage_bps=cost_model.effective_entry_slippage_bps,
            )
            open_r = chosen_r
            open_hold_bars = chosen_hold
            partial_taken = False
            if side == "LONG":
                open_sl = open_entry - open_r
                open_tp = open_entry + open_r * chosen_tp_r
                open_be = open_entry + open_r * chosen_be_r
                open_ptp = open_entry + open_r * partial_tp_r
            else:
                open_sl = open_entry + open_r
                open_tp = open_entry - open_r * chosen_tp_r
                open_be = open_entry - open_r * chosen_be_r
                open_ptp = open_entry - open_r * partial_tp_r

    total_hours = max(1.0, float(len(merged) - start_idx))
    report = build_diagnostic_report(
        trades,
        total_hours=total_hours,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
    )
    return trades, report


def load_research_1h_dataset(
    processed_dir: Path = DEFAULT_PROCESSED_DIR,
    splits_path: Path = DEFAULT_SPLITS_PATH,
) -> tuple[pd.DataFrame, pd.Series, pd.Timestamp]:
    """Load 1H OHLCV and 1H funding strictly inside the locked 80% Research split."""
    split_cfg = load_split_config(splits_path)
    research_end = pd.Timestamp(split_cfg["outer"]["research_end"])
    warmup_end = pd.Timestamp(split_cfg["warmup"]["warmup_end"])

    df_1h = pd.read_parquet(processed_dir / "btcusdt_perp_1h.parquet")
    df_1h = (
        df_1h.loc[df_1h["timestamp"] <= research_end]
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    f_1h_df = pd.read_parquet(processed_dir / "btcusdt_perp_funding_1h.parquet")
    f_1h = pd.Series(
        f_1h_df.set_index("timestamp")["funding_rate_1h"]
        .reindex(pd.DatetimeIndex(df_1h["timestamp"]))
        .fillna(0.0)
        .to_numpy(dtype="float64"),
        index=df_1h.index,
    )
    return df_1h, f_1h, warmup_end


def evaluate_mtf_walk_forward(
    trades: list[TradeRecord],
    split_cfg: dict[str, Any],
    *,
    risk_per_trade_pct: float,
) -> dict[str, Any]:
    """Aggregate MTF trades across the 15 purged walk-forward folds."""
    folds = split_cfg["inner_walk_forward"]["folds"]
    val_trades: list[TradeRecord] = []
    train_trades: list[TradeRecord] = []
    pos_folds = 0
    for f in folds:
        fv = _filter_window_trades(
            trades, pd.Timestamp(f["val_start"]), pd.Timestamp(f["val_end"])
        )
        ft = _filter_window_trades(
            trades, pd.Timestamp(f["train_start"]), pd.Timestamp(f["train_end"])
        )
        val_trades.extend(fv)
        train_trades.extend(ft)
        if sum(t.net_r for t in fv) > 0:
            pos_folds += 1

    vm = compute_trade_metrics(
        val_trades, risk_per_trade_pct=risk_per_trade_pct, years=len(folds) * 0.25
    )
    tm = compute_trade_metrics(
        train_trades, risk_per_trade_pct=risk_per_trade_pct, years=len(folds) * 1.0
    )
    pos_pct = (pos_folds / len(folds) * 100.0) if folds else 0.0
    tr_sh = tm["sharpe_ratio"]
    drop_pct = ((tr_sh - vm["sharpe_ratio"]) / tr_sh * 100.0) if tr_sh > 0 else 0.0
    targets = {
        "expectancy_gt_0": vm["expectancy_r"] > 0.0,
        "profit_factor_ge_1_30": vm["profit_factor"] >= 1.30,
        "sharpe_ge_1_0": vm["sharpe_ratio"] >= 1.0,
        "calmar_ge_0_8": vm["calmar_ratio"] >= 0.8,
        "max_dd_le_25": vm["max_drawdown_pct"] <= 25.0,
        "positive_folds_ge_60": pos_pct >= 60.0,
        "sharpe_drop_le_40": drop_pct <= 40.0,
    }
    return {
        "fold_count": len(folds),
        "positive_folds": pos_folds,
        "positive_fold_pct": round(pos_pct, 2),
        "sharpe_drop_pct": round(drop_pct, 2),
        "train_aggregate": tm,
        "val_aggregate": vm,
        "targets": targets,
        "passed": all(targets.values()),
        "oos_net_rs": [t.net_r for t in val_trades],
    }


def main() -> None:
    """Run causal MTF simulation (6.1–6.3) and log trial to experiments/log.jsonl."""
    df_4h, funding_4h, _ = load_research_4h_dataset()
    df_1h, funding_1h, warmup_end = load_research_1h_dataset()
    split_cfg = load_split_config()
    cost_model = load_cost_model()
    mtf_cfg = load_mtf_strategy_config()
    reserve_ratio = load_hwm_reserve_ratio()
    throttle_cfg = load_drawdown_throttle_config()

    trades, diag = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cost_model,
        sl_atr_mult=mtf_cfg.sl_atr_mult,
        sl_timeframe=mtf_cfg.sl_timeframe,
        sl_atr_4h_mult=mtf_cfg.sl_atr_4h_mult,
        tp_r_multiple=mtf_cfg.tp_r_multiple,
        max_hold_bars_1h=mtf_cfg.max_hold_bars_1h,
        breakeven_trigger_r=mtf_cfg.breakeven_trigger_r,
        breakeven_offset_r=mtf_cfg.breakeven_offset_r,
        partial_tp_enabled=mtf_cfg.partial_tp_enabled,
        partial_tp_r=mtf_cfg.partial_tp_r,
        partial_tp_fraction=mtf_cfg.partial_tp_fraction,
        macro_ema200_filter=mtf_cfg.macro_ema200_filter,
        allow_short=mtf_cfg.allow_short,
        rsi_min=mtf_cfg.rsi_min,
        rsi_max=mtf_cfg.rsi_max,
        loss_cooldown_bars=mtf_cfg.loss_cooldown_bars,
        unblock_funding_when_disabled=mtf_cfg.unblock_funding_when_disabled,
        pullback_1h_enabled=mtf_cfg.pullback_1h_enabled,
        ema200_slope_bars_4h=mtf_cfg.ema200_slope_bars_4h,
        ema21_pullback_low_mult=mtf_cfg.ema21_pullback_low_mult,
        ema21_pullback_high_mult=mtf_cfg.ema21_pullback_high_mult,
        breakout_4h=mtf_cfg.breakout_4h,
        mean_rev_1h=mtf_cfg.mean_rev_1h,
        funding_squeeze_1h=mtf_cfg.funding_squeeze_1h,
    )
    sample = evaluate_sample_adequacy(trades)
    consistency = compute_consistency_metrics(trades)
    research_years = (
        pd.Timestamp(split_cfg["outer"]["research_end"]) - warmup_end
    ).total_seconds() / (365.25 * 86400.0)
    compounded = simulate_compounded_equity(
        [t.net_r for t in trades],
        initial_capital=cost_model.initial_capital,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        years=max(1.0 / 365.0, research_years),
        reserve_ratio=reserve_ratio,
        throttle_config=throttle_cfg,
    )
    compounded_mc = run_compounded_monte_carlo(
        [t.net_r for t in trades],
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        initial_capital=cost_model.initial_capital,
        reserve_ratio=reserve_ratio,
        throttle_config=throttle_cfg,
        iterations=2000,
        seed=42,
    )
    wf = evaluate_mtf_walk_forward(
        trades, split_cfg, risk_per_trade_pct=cost_model.risk_per_trade_pct
    )
    oos_net_rs = wf.pop("oos_net_rs")
    mc = run_monte_carlo_dd95(
        oos_net_rs,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        iterations=1000,
        seed=42,
    )

    tid = _next_trial_id(DEFAULT_EXPERIMENT_LOG)
    append_experiment_log(
        {
            "trial_id": tid,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "split": "mtf_4h_compass_1h_pullback_plus_4h_breakout_research_80pct",
            "holdout_access_count": 0,
            "note": (
                f"4H compass + 1H pullback (SL={mtf_cfg.sl_timeframe}, "
                f"CD={mtf_cfg.loss_cooldown_bars}h) + 4H breakout "
                f"(enabled={mtf_cfg.breakout_4h.enabled}, "
                f"lb={mtf_cfg.breakout_4h.lookback_bars_4h})"
            ),
            "params": {
                "cost_model": asdict(cost_model),
                "mtf_strategy": asdict(mtf_cfg),
                "hwm_reserve_ratio": reserve_ratio,
                "drawdown_throttle": asdict(throttle_cfg),
            },
            "diagnostics": diag.__dict__,
            "consistency": asdict(consistency),
            "compounded": asdict(compounded),
            "compounded_mc_2000": compounded_mc,
            "todo_6_1": sample.__dict__,
            "todo_6_2": wf,
            "todo_6_3": mc,
        }
    )

    print(f"Trial ID: {tid}")
    print(format_diagnostic_report(diag))
    print(format_compounded_report(compounded))
    print(
        f"Compounded MC2000: status={'PASS' if compounded_mc['passed'] else 'FAIL'} "
        f"dd50={compounded_mc['dd50_pct']}% dd95={compounded_mc['dd95_pct']}% "
        f"P(DD>=50%)={compounded_mc['prob_dd_ge_50_pct']}% "
        f"MedEnd={compounded_mc['median_final_equity']:.2f} USDC"
    )
    print(format_consistency_report(consistency))
    print(
        f"Sample 6.1: status={'PASS' if sample.passed else 'FAIL'} total={sample.total_trades} "
        f"L={sample.long_pct:.2f}% S={sample.short_pct:.2f}% y2022={sample.trades_2022}"
    )
    print(f"WF 6.2 Status : {'PASS' if wf['passed'] else 'FAIL'}")
    print(f"Train Agg     : {wf['train_aggregate']}")
    print(f"Val Agg       : {wf['val_aggregate']}")
    print(f"Positive Folds: {wf['positive_folds']}/{wf['fold_count']} ({wf['positive_fold_pct']}%)")
    print(f"Sharpe Drop   : {wf['sharpe_drop_pct']}%")
    print(f"Targets       : {wf['targets']}")
    print(
        f"MC 6.3 Status : {'PASS' if mc['passed'] else 'FAIL'} "
        f"dd50={mc['dd50_pct']}% dd95={mc['dd95_pct']}% dd99={mc['dd99_pct']}% "
        f"1R={mc['calibrated_risk_pct']}%"
    )


if __name__ == "__main__":
    main()
