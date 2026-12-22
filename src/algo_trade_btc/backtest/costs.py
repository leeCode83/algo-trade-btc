"""Realistic Lighter backtest cost model: hourly funding, slippage, and latency (todo 3.3)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pandas as pd
import yaml

from algo_trade_btc.risk.sizing import HARD_MAX_RISK_FRACTION

DEFAULT_CONFIG_PATH = Path("config/default.yaml")
Side = Literal["LONG", "SHORT"]


@dataclass(frozen=True)
class BacktestCostModel:
    """Externalized fee, slippage, and execution latency parameters."""

    fee_rate_maker: float
    fee_rate_taker: float
    slippage_bps_per_side: float
    taker_latency_ms: int
    risk_per_trade_pct: float
    initial_capital: float
    entry_slippage_bps: float | None = None
    exit_slippage_bps: float | None = None
    tp_slippage_bps: float | None = None
    entry_fill_mode: Literal["immediate", "touch_limit"] = "immediate"
    touch_buffer_bps: float = 0.0

    @property
    def effective_entry_slippage_bps(self) -> float:
        return (
            self.slippage_bps_per_side
            if self.entry_slippage_bps is None
            else self.entry_slippage_bps
        )

    @property
    def effective_exit_slippage_bps(self) -> float:
        return (
            self.slippage_bps_per_side
            if self.exit_slippage_bps is None
            else self.exit_slippage_bps
        )

    @property
    def effective_tp_slippage_bps(self) -> float:
        """Maker Limit reduceOnly Take-Profit slippage (falls back to exit slippage if unset)."""
        return (
            self.effective_exit_slippage_bps
            if self.tp_slippage_bps is None
            else self.tp_slippage_bps
        )

    def __post_init__(self) -> None:
        if self.slippage_bps_per_side < 0:
            raise ValueError(
                f"slippage_bps_per_side must be >= 0, got {self.slippage_bps_per_side}"
            )
        if self.entry_slippage_bps is not None and self.entry_slippage_bps < 0:
            raise ValueError(f"entry_slippage_bps must be >= 0, got {self.entry_slippage_bps}")
        if self.exit_slippage_bps is not None and self.exit_slippage_bps < 0:
            raise ValueError(f"exit_slippage_bps must be >= 0, got {self.exit_slippage_bps}")
        if self.tp_slippage_bps is not None and self.tp_slippage_bps < 0:
            raise ValueError(f"tp_slippage_bps must be >= 0, got {self.tp_slippage_bps}")
        if self.taker_latency_ms < 0:
            raise ValueError(f"taker_latency_ms must be >= 0, got {self.taker_latency_ms}")
        if self.entry_fill_mode not in ("immediate", "touch_limit"):
            raise ValueError(
                "entry_fill_mode must be 'immediate' or 'touch_limit', "
                f"got {self.entry_fill_mode!r}"
            )
        if self.touch_buffer_bps < 0:
            raise ValueError(f"touch_buffer_bps must be >= 0, got {self.touch_buffer_bps}")
        if not (0.0 < self.risk_per_trade_pct <= HARD_MAX_RISK_FRACTION):
            raise ValueError(
                f"risk_per_trade_pct must be in (0, {HARD_MAX_RISK_FRACTION}], "
                f"got {self.risk_per_trade_pct}"
            )


def load_cost_model(config_path: Path = DEFAULT_CONFIG_PATH) -> BacktestCostModel:
    """Load ``BacktestCostModel`` from YAML config."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("backtest") or {}
    entry_raw = cfg.get("entry_slippage_bps")
    exit_raw = cfg.get("exit_slippage_bps")
    tp_raw = cfg.get("tp_slippage_bps")
    fill_mode_raw = str(cfg.get("entry_fill_mode", "immediate")).lower()
    fill_mode: Literal["immediate", "touch_limit"] = (
        "touch_limit" if fill_mode_raw == "touch_limit" else "immediate"
    )
    risk_cfg = raw.get("risk") or {}
    max_risk_cfg = risk_cfg.get("max_risk_fraction_1r")
    model = BacktestCostModel(
        fee_rate_maker=float(cfg.get("fee_rate_maker", 0.0)),
        fee_rate_taker=float(cfg.get("fee_rate_taker", 0.0)),
        slippage_bps_per_side=float(cfg["slippage_bps_per_side"]),
        taker_latency_ms=int(cfg["taker_latency_ms"]),
        risk_per_trade_pct=float(cfg["risk_per_trade_pct"]),
        initial_capital=float(cfg["initial_capital"]),
        entry_slippage_bps=None if entry_raw is None else float(entry_raw),
        exit_slippage_bps=None if exit_raw is None else float(exit_raw),
        tp_slippage_bps=None if tp_raw is None else float(tp_raw),
        entry_fill_mode=fill_mode,
        touch_buffer_bps=float(cfg.get("touch_buffer_bps", 0.0)),
    )
    if max_risk_cfg is not None and model.risk_per_trade_pct > float(max_risk_cfg):
        raise ValueError(
            f"backtest.risk_per_trade_pct ({model.risk_per_trade_pct}) exceeds "
            f"risk.max_risk_fraction_1r ({float(max_risk_cfg)}) in {config_path}"
        )
    return model


def is_entry_limit_filled(
    *,
    side: Side,
    limit_price: float,
    bar_high: float,
    bar_low: float,
    entry_fill_mode: Literal["immediate", "touch_limit"],
    touch_buffer_bps: float = 0.0,
) -> bool:
    """Return True if a passive Post-Only entry order fills on bar T+1."""
    if entry_fill_mode == "immediate":
        return True
    buf = touch_buffer_bps / 10_000.0
    if side == "LONG":
        return bar_low <= limit_price * (1.0 - buf)
    return bar_high >= limit_price * (1.0 + buf)


def apply_taker_slippage(
    price: float,
    *,
    side: Side,
    is_entry: bool,
    slippage_bps: float,
) -> float:
    """Adjust execution price adversely for taker slippage (buy higher, sell lower)."""
    if price <= 0:
        raise ValueError(f"price must be > 0, got {price}")
    if slippage_bps < 0:
        raise ValueError(f"slippage_bps must be >= 0, got {slippage_bps}")

    side_norm = side.upper()
    if side_norm not in ("LONG", "SHORT"):
        raise ValueError(f"side must be 'LONG' or 'SHORT', got {side!r}")

    slip_frac = slippage_bps / 10_000.0
    is_buy = (side_norm == "LONG" and is_entry) or (side_norm == "SHORT" and not is_entry)
    return float(price * (1.0 + slip_frac if is_buy else 1.0 - slip_frac))


def compute_funding_payment(
    *,
    notional_usd: float,
    side: Side,
    funding_rates_1h: pd.Series,
) -> float:
    """Compute signed USD funding PnL across all hourly boundaries while a position is open.

    Convention (matches perpetual futures): when funding rate > 0, LONG pays (negative PnL)
    and SHORT receives (positive PnL); when funding rate < 0, the opposite holds.
    """
    if notional_usd <= 0:
        raise ValueError(f"notional_usd must be > 0, got {notional_usd}")
    side_norm = side.upper()
    if side_norm not in ("LONG", "SHORT"):
        raise ValueError(f"side must be 'LONG' or 'SHORT', got {side!r}")
    if funding_rates_1h.empty:
        return 0.0

    total_rate = float(funding_rates_1h.sum())
    direction_sign = -1.0 if side_norm == "LONG" else 1.0
    return float(direction_sign * notional_usd * total_rate)


def collect_position_funding_rates(
    funding_1h_df: pd.DataFrame,
    *,
    entry_time: pd.Timestamp,
    exit_time: pd.Timestamp,
) -> pd.Series:
    """Select hourly funding rates settled while ``entry_time < ts <= exit_time``."""
    if exit_time < entry_time:
        raise ValueError(f"exit_time ({exit_time}) must be >= entry_time ({entry_time})")
    mask = (funding_1h_df["timestamp"] > entry_time) & (funding_1h_df["timestamp"] <= exit_time)
    return funding_1h_df.loc[mask, "funding_rate_1h"]


def compute_execution_timestamp(
    signal_ts: pd.Timestamp,
    *,
    latency_ms: int = 300,
) -> pd.Timestamp:
    """Apply taker/cancel execution latency to a signal timestamp."""
    if latency_ms < 0:
        raise ValueError(f"latency_ms must be >= 0, got {latency_ms}")
    return signal_ts + pd.Timedelta(milliseconds=latency_ms)
