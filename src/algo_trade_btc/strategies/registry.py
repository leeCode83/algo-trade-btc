"""Registry of the 6 separated directional strategies (3 families x 2 sides, todo 5.4)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from algo_trade_btc.router.state_machine import Regime
from algo_trade_btc.strategies.models import StrategySignal, StrategySpec

DEFAULT_CONFIG_PATH = Path("config/default.yaml")


def build_default_strategies(config_path: Path = DEFAULT_CONFIG_PATH) -> tuple[StrategySpec, ...]:
    """Load and validate all 6 directional strategy modules from YAML config."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("strategies") or {}
    tp_cfg = cfg.get("trend_pullback") or {}
    mr_cfg = cfg.get("mean_rev") or {}
    fs_cfg = cfg.get("funding_squeeze") or {}

    return (
        StrategySpec(
            name="TrendPullback_Long",
            family="TREND_PULLBACK",
            side="LONG",
            allowed_regime=Regime.TRENDING,
            sl_atr_mult=float(tp_cfg.get("sl_atr_mult", 2.0)),
            tp_r_multiple=float(tp_cfg.get("tp_r_multiple", 2.0)),
            breakeven_trigger_r=float(tp_cfg.get("breakeven_trigger_r", 1.0)),
            time_stop_bars=int(tp_cfg.get("time_stop_bars", 8)),
            reduce_only=True,
            enabled=bool(tp_cfg.get("enabled", True)),
        ),
        StrategySpec(
            name="TrendPullback_Short",
            family="TREND_PULLBACK",
            side="SHORT",
            allowed_regime=Regime.TRENDING,
            sl_atr_mult=float(tp_cfg.get("sl_atr_mult", 2.0)),
            tp_r_multiple=float(tp_cfg.get("tp_r_multiple", 2.0)),
            breakeven_trigger_r=float(tp_cfg.get("breakeven_trigger_r", 1.0)),
            time_stop_bars=int(tp_cfg.get("time_stop_bars", 8)),
            reduce_only=True,
            enabled=bool(tp_cfg.get("enabled", True)),
        ),
        StrategySpec(
            name="MeanRev_Long",
            family="MEAN_REV",
            side="LONG",
            allowed_regime=Regime.RANGING,
            sl_atr_mult=float(mr_cfg.get("sl_atr_mult", 1.5)),
            tp_r_multiple=float(mr_cfg.get("tp_r_multiple", 1.5)),
            breakeven_trigger_r=float(mr_cfg.get("breakeven_trigger_r", 1.0)),
            time_stop_bars=int(mr_cfg.get("time_stop_bars", 6)),
            reduce_only=True,
            enabled=bool(mr_cfg.get("enabled", True)),
        ),
        StrategySpec(
            name="MeanRev_Short",
            family="MEAN_REV",
            side="SHORT",
            allowed_regime=Regime.RANGING,
            sl_atr_mult=float(mr_cfg.get("sl_atr_mult", 1.5)),
            tp_r_multiple=float(mr_cfg.get("tp_r_multiple", 1.5)),
            breakeven_trigger_r=float(mr_cfg.get("breakeven_trigger_r", 1.0)),
            time_stop_bars=int(mr_cfg.get("time_stop_bars", 6)),
            reduce_only=True,
            enabled=bool(mr_cfg.get("enabled", True)),
        ),
        StrategySpec(
            name="FundingSqueeze_Long",
            family="FUNDING_SQUEEZE",
            side="LONG",
            allowed_regime=Regime.FUNDING_EXTREME,
            sl_atr_mult=float(fs_cfg.get("sl_atr_mult", 2.0)),
            tp_r_multiple=float(fs_cfg.get("tp_r_multiple", 1.8)),
            breakeven_trigger_r=float(fs_cfg.get("breakeven_trigger_r", 1.0)),
            time_stop_hours=int(fs_cfg.get("time_stop_hours", 24)),
            reduce_only=True,
            enabled=bool(fs_cfg.get("enabled", True)),
        ),
        StrategySpec(
            name="FundingSqueeze_Short",
            family="FUNDING_SQUEEZE",
            side="SHORT",
            allowed_regime=Regime.FUNDING_EXTREME,
            sl_atr_mult=float(fs_cfg.get("sl_atr_mult", 2.0)),
            tp_r_multiple=float(fs_cfg.get("tp_r_multiple", 1.8)),
            breakeven_trigger_r=float(fs_cfg.get("breakeven_trigger_r", 1.0)),
            time_stop_hours=int(fs_cfg.get("time_stop_hours", 24)),
            reduce_only=True,
            enabled=bool(fs_cfg.get("enabled", True)),
        ),
    )


def _should_trigger(spec: StrategySpec, row: Mapping[str, Any]) -> bool:
    close = float(row["close"])
    ema20 = float(row["ema_20"])
    ema50 = float(row["ema_50"])
    funding_pct = float(row["funding_pct_180d"])
    rsi_14 = float(row.get("rsi_14", 50.0))

    if spec.family == "TREND_PULLBACK":
        if spec.side == "LONG":
            return ema20 > ema50 and close <= ema20 * 1.005 and close >= ema50
        return ema20 < ema50 and close >= ema20 * 0.995 and close <= ema50

    if spec.family == "MEAN_REV":
        # Require RSI(14) exhaustion (<30 / >70) as specified in the research report.
        if spec.side == "LONG":
            return close < ema20 * 0.99 and rsi_14 < 30.0
        return close > ema20 * 1.01 and rsi_14 > 70.0

    if spec.family == "FUNDING_SQUEEZE":
        # Require price-turn confirmation across EMA20 so we don't fade runaway trends.
        if spec.side == "LONG":
            return funding_pct < 0.10 and close > ema20
        return funding_pct > 0.90 and close < ema20

    return False


def evaluate_strategy_signal(
    spec: StrategySpec,
    row: Mapping[str, Any],
    active_regime: Regime,
    entry_price: float,
) -> StrategySignal | None:
    """Return a validated ``StrategySignal`` iff regime matches and entry condition holds."""
    if not spec.enabled or active_regime != spec.allowed_regime:
        return None
    if not _should_trigger(spec, row):
        return None

    atr = float(row["atr_14"])
    if atr <= 0 or entry_price <= 0:
        return None

    sl_dist = atr * spec.sl_atr_mult
    if spec.side == "LONG":
        sl = entry_price - sl_dist
        tp = entry_price + (sl_dist * spec.tp_r_multiple)
        be = entry_price + (sl_dist * spec.breakeven_trigger_r)
    else:
        sl = entry_price + sl_dist
        tp = entry_price - (sl_dist * spec.tp_r_multiple)
        be = entry_price - (sl_dist * spec.breakeven_trigger_r)

    return StrategySignal(
        strategy_name=spec.name,
        side=spec.side,
        entry_price=entry_price,
        stop_loss=sl,
        take_profit=tp,
        breakeven_trigger_price=be,
        reduce_only=True,
    )
