"""Purged rolling walk-forward validation over the locked 80% Research split (todo 6.2)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd

from algo_trade_btc.backtest.costs import BacktestCostModel
from algo_trade_btc.backtest.metrics import TradeRecord
from algo_trade_btc.backtest.runner import run_deterministic_simulation


def compute_trade_metrics(
    trades: Sequence[TradeRecord],
    *,
    risk_per_trade_pct: float,
    years: float,
) -> dict[str, float]:
    """Compute expectancy, profit factor, Sharpe, max drawdown, and Calmar from trades."""
    if not trades:
        return {
            "trades": 0.0,
            "total_net_r": 0.0,
            "expectancy_r": 0.0,
            "profit_factor": 0.0,
            "sharpe_ratio": 0.0,
            "max_drawdown_pct": 0.0,
            "annualized_return_pct": 0.0,
            "calmar_ratio": 0.0,
        }

    net_rs = np.array([t.net_r for t in trades], dtype="float64")
    wins = float(net_rs[net_rs > 0].sum())
    losses = float(np.abs(net_rs[net_rs < 0].sum()))
    total_net_r = float(net_rs.sum())
    expectancy_r = float(net_rs.mean())
    profit_factor = (wins / losses) if losses > 0 else (math.inf if wins > 0 else 0.0)

    safe_years = max(years, 1.0 / 365.0)
    trades_per_year = len(net_rs) / safe_years
    std_r = float(net_rs.std(ddof=1)) if len(net_rs) > 1 else 0.0
    sharpe = (expectancy_r / std_r * math.sqrt(trades_per_year)) if std_r > 0 else 0.0

    # Equity curve in fractional units starting at 1.0 with fixed 1R risk per trade.
    equity_curve = 1.0 + np.cumsum(net_rs * risk_per_trade_pct)
    equity_with_start = np.concatenate(([1.0], equity_curve))
    running_peak = np.maximum.accumulate(equity_with_start)
    drawdowns = (running_peak - equity_with_start) / np.where(running_peak > 0, running_peak, 1.0)
    max_dd_pct = float(drawdowns.max() * 100.0)

    total_return_pct = total_net_r * risk_per_trade_pct * 100.0
    ann_return_pct = total_return_pct / safe_years
    calmar = (ann_return_pct / max_dd_pct) if max_dd_pct > 0 else 0.0

    return {
        "trades": float(len(net_rs)),
        "total_net_r": round(total_net_r, 4),
        "expectancy_r": round(expectancy_r, 4),
        "profit_factor": round(profit_factor, 4) if math.isfinite(profit_factor) else 999.0,
        "sharpe_ratio": round(sharpe, 4),
        "max_drawdown_pct": round(max_dd_pct, 4),
        "annualized_return_pct": round(ann_return_pct, 4),
        "calmar_ratio": round(calmar, 4),
    }


def _filter_window_trades(
    trades: Sequence[TradeRecord],
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> list[TradeRecord]:
    return [t for t in trades if start <= t.entry_time <= end and t.exit_time <= end]


def run_purged_walk_forward(
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    split_cfg: dict[str, Any],
    *,
    cost_model: BacktestCostModel,
    warmup_bars: int = 150,
) -> dict[str, Any]:
    """Run all purged rolling walk-forward folds strictly inside Research split.

    Runs causal simulation once on the full Research series so indicators are properly
    warmed, then slices non-overlapping trades strictly inside each fold's ``train``
    and ``val`` windows (respecting the 24h purge gap).
    """
    folds = split_cfg["inner_walk_forward"]["folds"]
    all_trades, _ = run_deterministic_simulation(
        df_4h,
        funding_4h,
        cost_model=cost_model,
        warmup_bars=warmup_bars,
    )

    fold_summaries: list[dict[str, Any]] = []
    combined_train_trades: list[TradeRecord] = []
    combined_val_trades: list[TradeRecord] = []
    total_val_years = 0.0
    total_train_years = 0.0

    for fold in folds:
        t_start = pd.Timestamp(fold["train_start"])
        t_end = pd.Timestamp(fold["train_end"])
        v_start = pd.Timestamp(fold["val_start"])
        v_end = pd.Timestamp(fold["val_end"])

        train_trades = _filter_window_trades(all_trades, t_start, t_end)
        val_trades = _filter_window_trades(all_trades, v_start, v_end)

        t_years = (t_end - t_start).total_seconds() / (365.25 * 86400.0)
        v_years = (v_end - v_start).total_seconds() / (365.25 * 86400.0)
        total_train_years += t_years
        total_val_years += v_years

        t_metrics = compute_trade_metrics(
            train_trades, risk_per_trade_pct=cost_model.risk_per_trade_pct, years=t_years
        )
        v_metrics = compute_trade_metrics(
            val_trades, risk_per_trade_pct=cost_model.risk_per_trade_pct, years=v_years
        )

        combined_train_trades.extend(train_trades)
        combined_val_trades.extend(val_trades)
        fold_summaries.append(
            {
                "fold_id": int(fold["fold_id"]),
                "train_start": fold["train_start"],
                "train_end": fold["train_end"],
                "val_start": fold["val_start"],
                "val_end": fold["val_end"],
                "train_trades": len(train_trades),
                "train_net_r": t_metrics["total_net_r"],
                "train_sharpe": t_metrics["sharpe_ratio"],
                "val_trades": len(val_trades),
                "val_net_r": v_metrics["total_net_r"],
                "val_sharpe": v_metrics["sharpe_ratio"],
            }
        )

    agg_train = compute_trade_metrics(
        combined_train_trades,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        years=total_train_years,
    )
    agg_val = compute_trade_metrics(
        combined_val_trades,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        years=total_val_years,
    )

    pos_folds = sum(1 for f in fold_summaries if f["val_net_r"] > 0)
    positive_fold_pct = (pos_folds / len(fold_summaries) * 100.0) if fold_summaries else 0.0

    train_sh = agg_train["sharpe_ratio"]
    val_sh = agg_val["sharpe_ratio"]
    if train_sh > 0:
        sharpe_drop_pct = ((train_sh - val_sh) / train_sh) * 100.0
    else:
        sharpe_drop_pct = 100.0 if val_sh <= 0 else 0.0

    targets = {
        "expectancy_gt_0": agg_val["expectancy_r"] > 0.0,
        "profit_factor_ge_1_30": agg_val["profit_factor"] >= 1.30,
        "sharpe_ge_1_0": agg_val["sharpe_ratio"] >= 1.0,
        "calmar_ge_0_8": agg_val["calmar_ratio"] >= 0.8,
        "max_dd_le_25": agg_val["max_drawdown_pct"] <= 25.0,
        "positive_folds_ge_60": positive_fold_pct >= 60.0,
        "sharpe_drop_le_40": sharpe_drop_pct <= 40.0,
    }

    return {
        "fold_count": len(fold_summaries),
        "positive_folds": pos_folds,
        "positive_fold_pct": round(positive_fold_pct, 2),
        "sharpe_drop_pct": round(sharpe_drop_pct, 2),
        "train_aggregate": agg_train,
        "val_aggregate": agg_val,
        "targets": targets,
        "passed": all(targets.values()),
        "folds": fold_summaries,
        "oos_net_rs": [t.net_r for t in combined_val_trades],
    }
