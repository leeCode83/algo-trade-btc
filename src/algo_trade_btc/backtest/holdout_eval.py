"""One-shot blind Holdout evaluation (todo 6.7) with frozen parameters."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.metrics import (
    compute_consistency_metrics,
    format_consistency_report,
    format_diagnostic_report,
)
from algo_trade_btc.backtest.mtf_runner import (
    load_mtf_strategy_config,
    run_mtf_simulation,
)
from algo_trade_btc.backtest.sample_check import (
    DEFAULT_EXPERIMENT_LOG,
    DEFAULT_PROCESSED_DIR,
    _next_trial_id,
    append_experiment_log,
)
from algo_trade_btc.backtest.walk_forward import compute_trade_metrics
from algo_trade_btc.data.splits import DEFAULT_SPLITS_PATH, load_split_config

DEFAULT_MAX_TOTAL_HOLDOUT_LOOKS = 4  # trial-014 baseline + M1..M3 (user override 2026-12-21)


def evaluate_holdout_gate(
    metrics: dict[str, float],
    *,
    win_rate_pct: float | None = None,
    min_win_rate_pct: float = 50.0,
) -> dict[str, Any]:
    """Evaluate mandatory todo 6.7 Holdout acceptance targets."""
    targets = {
        "sharpe_ge_0_8": float(metrics["sharpe_ratio"]) >= 0.8,
        "profit_factor_ge_1_20": float(metrics["profit_factor"]) >= 1.20,
        "expectancy_gt_0": float(metrics["expectancy_r"]) > 0.0,
        "max_dd_le_30": float(metrics["max_drawdown_pct"]) <= 30.0,
    }
    if win_rate_pct is not None:
        targets["win_rate_ge_50"] = float(win_rate_pct) >= min_win_rate_pct
    return {
        "targets": targets,
        "passed": all(targets.values()),
    }


def count_logged_holdout_accesses(log_path: Path = DEFAULT_EXPERIMENT_LOG) -> int:
    """Count how many logged trials have already accessed the blind Holdout split."""
    if not log_path.exists():
        return 0
    total = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        total += int(entry.get("holdout_access_count", 0))
    return total


def _load_full_datasets_up_to_holdout_end(
    holdout_end: pd.Timestamp,
    processed_dir: Path = DEFAULT_PROCESSED_DIR,
) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame, pd.Series]:
    """Load 4H and 1H OHLCV + funding up to holdout_end for causal indicator warmup."""
    df_4h = pd.read_parquet(processed_dir / "btcusdt_perp_4h.parquet")
    df_4h = (
        df_4h.loc[df_4h["timestamp"] <= holdout_end]
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    f_1h_df = pd.read_parquet(processed_dir / "btcusdt_perp_funding_1h.parquet")
    f_1h_df = f_1h_df.loc[f_1h_df["timestamp"] <= holdout_end]

    funding_4h_series = (
        f_1h_df.set_index("timestamp")["funding_rate_1h"]
        .resample("4h")
        .sum()
        .reindex(pd.DatetimeIndex(df_4h["timestamp"]))
        .fillna(0.0)
    )
    funding_4h = pd.Series(funding_4h_series.to_numpy(dtype="float64"), index=df_4h.index)

    df_1h = pd.read_parquet(processed_dir / "btcusdt_perp_1h.parquet")
    df_1h = (
        df_1h.loc[df_1h["timestamp"] <= holdout_end]
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    funding_1h = pd.Series(
        f_1h_df.set_index("timestamp")["funding_rate_1h"]
        .reindex(pd.DatetimeIndex(df_1h["timestamp"]))
        .fillna(0.0)
        .to_numpy(dtype="float64"),
        index=df_1h.index,
    )
    return df_1h, funding_1h, df_4h, funding_4h


def run_blind_holdout_once(
    *,
    processed_dir: Path = DEFAULT_PROCESSED_DIR,
    splits_path: Path = DEFAULT_SPLITS_PATH,
    log_path: Path = DEFAULT_EXPERIMENT_LOG,
    max_total_looks: int = DEFAULT_MAX_TOTAL_HOLDOUT_LOOKS,
) -> dict[str, Any]:
    """Run a gated Holdout check after parameters are frozen in Research."""
    prior_accesses = count_logged_holdout_accesses(log_path)
    if prior_accesses >= max_total_looks:
        raise RuntimeError(
            f"Holdout already accessed {prior_accesses} time(s) (limit={max_total_looks}); "
            "further Holdout looks are strictly forbidden (todo 6.7)."
        )

    split_cfg = load_split_config(splits_path)
    holdout_start = pd.Timestamp(split_cfg["outer"]["holdout_start"])
    holdout_end = pd.Timestamp(split_cfg["outer"]["holdout_end"])
    holdout_years = (holdout_end - holdout_start).total_seconds() / (365.25 * 86400.0)

    cost_model = load_cost_model()
    mtf_cfg = load_mtf_strategy_config()
    df_1h, funding_1h, df_4h, funding_4h = _load_full_datasets_up_to_holdout_end(
        holdout_end, processed_dir=processed_dir
    )

    # Warm up all causal indicators prior to holdout_start, allowing 0 trades before holdout_start.
    trades, diag = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=holdout_start,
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
    metrics = compute_trade_metrics(
        trades, risk_per_trade_pct=cost_model.risk_per_trade_pct, years=holdout_years
    )
    consistency = compute_consistency_metrics(trades)
    gate = evaluate_holdout_gate(metrics, win_rate_pct=consistency.win_rate_pct)

    tid = _next_trial_id(log_path)
    append_experiment_log(
        {
            "trial_id": tid,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "split": f"outer_holdout_20pct_check_{prior_accesses + 1}_of_{max_total_looks}",
            "holdout_start": holdout_start.isoformat(),
            "holdout_end": holdout_end.isoformat(),
            "holdout_access_count": 1,
            "frozen_params": {
                "cost_model": asdict(cost_model),
                "mtf_strategy": asdict(mtf_cfg),
            },
            "diagnostics": diag.__dict__,
            "consistency": asdict(consistency),
            "holdout_metrics": metrics,
            "todo_6_7_gate": gate,
        },
        log_path=log_path,
    )

    return {
        "trial_id": tid,
        "look_number": prior_accesses + 1,
        "max_total_looks": max_total_looks,
        "holdout_start": holdout_start.isoformat(),
        "holdout_end": holdout_end.isoformat(),
        "holdout_years": round(holdout_years, 4),
        "diagnostics": diag,
        "consistency": consistency,
        "metrics": metrics,
        "gate": gate,
    }


def main() -> None:
    """Execute gated Holdout check once and print complete report."""
    res = run_blind_holdout_once()
    m = res["metrics"]
    g = res["gate"]
    print(
        f"Trial ID: {res['trial_id']} "
        f"(Holdout look {res['look_number']}/{res['max_total_looks']})"
    )
    print(
        f"Holdout Window: {res['holdout_start']} -> {res['holdout_end']} "
        f"({res['holdout_years']} years)"
    )
    print(format_diagnostic_report(res["diagnostics"]))
    print(format_consistency_report(res["consistency"]))
    print("\n=== TODO 6.7: HOLDOUT GATE RESULT ===")
    print(f"Status        : {'PASS' if g['passed'] else 'FAIL'}")
    print(f"Trades        : {int(m['trades'])}")
    print(f"Total Net R   : {m['total_net_r']:+.4f}R")
    print(f"Expectancy    : {m['expectancy_r']:+.4f}R (> 0R)")
    print(f"Profit Factor : {m['profit_factor']:.4f} (>= 1.20)")
    print(f"Sharpe Ratio  : {m['sharpe_ratio']:.4f} (>= 0.80)")
    print(f"Calmar Ratio  : {m['calmar_ratio']:.4f}")
    print(f"Max Drawdown  : {m['max_drawdown_pct']:.4f}% (<= 30%)")
    print(f"Win Rate      : {res['consistency'].win_rate_pct:.2f}% (>= 50%)")
    print(f"Targets       : {g['targets']}")
    print(f"Logged to     : {DEFAULT_EXPERIMENT_LOG}")


if __name__ == "__main__":
    main()
