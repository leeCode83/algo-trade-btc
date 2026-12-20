"""Causal multi-timeframe backtest runner: 4H regime compass + 1H pullback entry."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from algo_trade_btc.backtest.costs import (
    DEFAULT_CONFIG_PATH,
    BacktestCostModel,
    apply_taker_slippage,
    load_cost_model,
)
from algo_trade_btc.backtest.intrabar import resolve_intrabar_exit
from algo_trade_btc.backtest.metrics import (
    DiagnosticReport,
    TradeRecord,
    build_diagnostic_report,
    format_diagnostic_report,
)
from algo_trade_btc.backtest.monte_carlo import run_monte_carlo_dd95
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
class MtfStrategyConfig:
    """Externalized parameters for the causal 4H-compass + 1H-pullback strategy."""

    sl_atr_mult: float = 2.5
    tp_r_multiple: float = 3.0
    max_hold_bars_1h: int = 32
    breakeven_trigger_r: float = 1.0
    rsi_min: float = 40.0
    rsi_max: float = 60.0
    loss_cooldown_bars: int = 8

    def __post_init__(self) -> None:
        if self.loss_cooldown_bars < 0:
            raise ValueError(
                f"loss_cooldown_bars must be >= 0, got {self.loss_cooldown_bars}"
            )


def load_mtf_strategy_config(config_path: Path = DEFAULT_CONFIG_PATH) -> MtfStrategyConfig:
    """Load ``MtfStrategyConfig`` from YAML config."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("mtf_strategy") or {}
    return MtfStrategyConfig(
        sl_atr_mult=float(cfg.get("sl_atr_mult", 2.5)),
        tp_r_multiple=float(cfg.get("tp_r_multiple", 3.0)),
        max_hold_bars_1h=int(cfg.get("max_hold_bars_1h", 32)),
        breakeven_trigger_r=float(cfg.get("breakeven_trigger_r", 1.0)),
        rsi_min=float(cfg.get("rsi_min", 40.0)),
        rsi_max=float(cfg.get("rsi_max", 60.0)),
        loss_cooldown_bars=int(cfg.get("loss_cooldown_bars", 8)),
    )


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


def run_mtf_simulation(
    df_1h: pd.DataFrame,
    funding_1h: pd.Series,
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    *,
    warmup_end: pd.Timestamp,
    cost_model: BacktestCostModel,
    sl_atr_mult: float = 2.5,
    tp_r_multiple: float = 3.0,
    max_hold_bars_1h: int = 32,
    breakeven_trigger_r: float = 1.0,
    rsi_min: float = 40.0,
    rsi_max: float = 60.0,
    loss_cooldown_bars: int = 8,
) -> tuple[list[TradeRecord], DiagnosticReport]:
    """Run deterministic 4H-compass + 1H-pullback simulation with T+1 execution."""
    if loss_cooldown_bars < 0:
        raise ValueError(f"loss_cooldown_bars must be >= 0, got {loss_cooldown_bars}")

    sensors_4h = compute_regime_sensors(df_4h, funding_4h)
    active_4h = apply_regime_hysteresis(classify_regime_series(sensors_4h))

    ctx_4h = pd.DataFrame(
        {
            "timestamp": df_4h["timestamp"].to_numpy(),
            "active_regime": active_4h.to_numpy(),
            "ema_20_4h": sensors_4h["ema_20"].to_numpy(),
            "ema_50_4h": sensors_4h["ema_50"].to_numpy(),
            "ema_200_4h": sensors_4h["ema_200"].to_numpy(),
        }
    )
    merged = align_closed_4h_to_1h(df_1h, ctx_4h)

    ema21 = merged["close"].ewm(span=21, adjust=False).mean()
    atr14 = _compute_atr(merged, 14)
    rsi14 = _compute_rsi(merged["close"], 14)
    # Shift volume baseline by 1 bar so the current candle never inflates its own MA.
    vol_ma = merged["volume"].shift(1).rolling(20, min_periods=20).mean()

    funding_arr = funding_1h.to_numpy(dtype="float64")
    trades: list[TradeRecord] = []
    open_side: str | None = None
    open_entry_time: pd.Timestamp | None = None
    open_sl = open_tp = open_be = open_entry = open_ef = open_r = 0.0
    open_idx = 0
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
            reason, raw_exit = resolve_intrabar_exit(
                side=open_side,  # type: ignore[arg-type]
                bar_open=float(nb["open"]),
                bar_high=float(nb["high"]),
                bar_low=float(nb["low"]),
                stop_loss=open_sl,
                take_profit=open_tp,
            )
            time_stopped = False
            if reason is None and (i + 1 - open_idx) >= max_hold_bars_1h:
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
                direction = 1.0 if open_side == "LONG" else -1.0
                gross_r = direction * (raw_exit - open_entry) / open_r
                slip_r = -(abs(open_ef - open_entry) + abs(ef - raw_exit)) / open_r
                fund_sum = float(funding_arr[open_idx + 1 : i + 2].sum())
                fund_r = -direction * fund_sum * (open_entry / open_r)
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
                    )
                )
                # Prevent immediate whipsaw re-entry into an unstable move after a loss.
                if net_r < 0.0 and loss_cooldown_bars > 0:
                    cooldown_until_idx = (i + 1) + loss_cooldown_bars
                open_side = None
                open_entry_time = None
            else:
                if open_side == "LONG" and float(nb["high"]) >= open_be:
                    open_sl = max(open_sl, open_entry)
                elif open_side == "SHORT" and float(nb["low"]) <= open_be:
                    open_sl = min(open_sl, open_entry)
            continue

        if i < cooldown_until_idx:
            continue

        row = merged.iloc[i]
        if row["active_regime"] != Regime.TRENDING.value:
            continue
        atr = float(atr14.iloc[i])
        if not np.isfinite(atr) or atr <= 0:
            continue
        vol_base = float(vol_ma.iloc[i]) if np.isfinite(vol_ma.iloc[i]) else 0.0
        if float(row["volume"]) < vol_base:
            continue
        rsi = float(rsi14.iloc[i])
        if not (rsi_min <= rsi <= rsi_max):
            continue

        close = float(row["close"])
        e21 = float(ema21.iloc[i])
        up_trend = float(row["ema_20_4h"]) > float(row["ema_50_4h"]) > float(row["ema_200_4h"])
        dn_trend = float(row["ema_20_4h"]) < float(row["ema_50_4h"]) < float(row["ema_200_4h"])

        side: str | None = None
        if up_trend and e21 * 0.99 <= close <= e21 * 1.003:
            side = "LONG"
        elif dn_trend and e21 * 0.997 <= close <= e21 * 1.01:
            side = "SHORT"

        if side is not None:
            open_side = side
            open_entry = float(nb["open"])
            open_entry_time = nts
            open_idx = i + 1
            open_ef = apply_taker_slippage(
                open_entry,
                side=side,  # type: ignore[arg-type]
                is_entry=True,
                slippage_bps=cost_model.effective_entry_slippage_bps,
            )
            open_r = atr * sl_atr_mult
            if side == "LONG":
                open_sl = open_entry - open_r
                open_tp = open_entry + open_r * tp_r_multiple
                open_be = open_entry + open_r * breakeven_trigger_r
            else:
                open_sl = open_entry + open_r
                open_tp = open_entry - open_r * tp_r_multiple
                open_be = open_entry - open_r * breakeven_trigger_r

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

    trades, diag = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cost_model,
        sl_atr_mult=mtf_cfg.sl_atr_mult,
        tp_r_multiple=mtf_cfg.tp_r_multiple,
        max_hold_bars_1h=mtf_cfg.max_hold_bars_1h,
        breakeven_trigger_r=mtf_cfg.breakeven_trigger_r,
        rsi_min=mtf_cfg.rsi_min,
        rsi_max=mtf_cfg.rsi_max,
        loss_cooldown_bars=mtf_cfg.loss_cooldown_bars,
    )
    sample = evaluate_sample_adequacy(trades)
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
            "split": "mtf_4h_compass_1h_pullback_research_80pct",
            "holdout_access_count": 0,
            "note": (
                f"4H regime + 1H pullback (CD={mtf_cfg.loss_cooldown_bars}h, "
                f"tp_slip={cost_model.effective_tp_slippage_bps}bps)"
            ),
            "params": {
                "cost_model": asdict(cost_model),
                "mtf_strategy": asdict(mtf_cfg),
            },
            "diagnostics": diag.__dict__,
            "todo_6_1": sample.__dict__,
            "todo_6_2": wf,
            "todo_6_3": mc,
        }
    )

    print(f"Trial ID: {tid}")
    print(format_diagnostic_report(diag))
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
