"""Re-benchmark trial-027 (TP 1.0R) vs trial-023 (TP 1.5R) on 1R=3% + compounding (todo 2.1)."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from algo_trade_btc.backtest.compounded import simulate_compounded_equity
from algo_trade_btc.backtest.costs import BacktestCostModel, load_cost_model
from algo_trade_btc.backtest.metrics import compute_consistency_metrics
from algo_trade_btc.backtest.monte_carlo import run_compounded_monte_carlo, run_monte_carlo_dd95
from algo_trade_btc.backtest.mtf_runner import (
    MtfStrategyConfig,
    evaluate_mtf_walk_forward,
    load_mtf_strategy_config,
    load_research_1h_dataset,
)
from algo_trade_btc.backtest.sample_check import (
    DEFAULT_EXPERIMENT_LOG,
    _next_trial_id,
    append_experiment_log,
    evaluate_sample_adequacy,
    load_research_4h_dataset,
)
from algo_trade_btc.backtest.walk_forward import compute_trade_metrics
from algo_trade_btc.data.splits import load_split_config
from algo_trade_btc.risk import (
    DrawdownThrottleConfig,
    load_drawdown_throttle_config,
    load_hwm_reserve_ratio,
)


def evaluate_baseline_variant(
    label: str,
    tp_r: float,
    *,
    df_1h: pd.DataFrame,
    funding_1h: pd.Series,
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    warmup_end: pd.Timestamp,
    split_cfg: dict[str, Any],
    cost_model: BacktestCostModel,
    base_cfg: MtfStrategyConfig,
    reserve_ratio: float,
    throttle_cfg: DrawdownThrottleConfig,
    log_path: Path | None = DEFAULT_EXPERIMENT_LOG,
) -> dict[str, Any]:
    """Run one frozen baseline variant on the locked 80% Research split and optionally log it."""
    from algo_trade_btc.backtest.mtf_runner import run_mtf_simulation

    cfg = replace(
        base_cfg,
        tp_r_multiple=tp_r,
        breakout_4h=replace(base_cfg.breakout_4h, tp_r_multiple=tp_r),
    )
    trades, diag = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cost_model,
        sl_atr_mult=cfg.sl_atr_mult,
        sl_timeframe=cfg.sl_timeframe,
        sl_atr_4h_mult=cfg.sl_atr_4h_mult,
        tp_r_multiple=cfg.tp_r_multiple,
        max_hold_bars_1h=cfg.max_hold_bars_1h,
        breakeven_trigger_r=cfg.breakeven_trigger_r,
        partial_tp_enabled=cfg.partial_tp_enabled,
        partial_tp_r=cfg.partial_tp_r,
        partial_tp_fraction=cfg.partial_tp_fraction,
        macro_ema200_filter=cfg.macro_ema200_filter,
        allow_short=cfg.allow_short,
        rsi_min=cfg.rsi_min,
        rsi_max=cfg.rsi_max,
        loss_cooldown_bars=cfg.loss_cooldown_bars,
        breakout_4h=cfg.breakout_4h,
        mean_rev_1h=cfg.mean_rev_1h,
        funding_squeeze_1h=cfg.funding_squeeze_1h,
    )
    sample = evaluate_sample_adequacy(trades)
    consistency = compute_consistency_metrics(trades)
    research_years = (
        pd.Timestamp(split_cfg["outer"]["research_end"]) - warmup_end
    ).total_seconds() / (365.25 * 86400.0)
    trade_metrics = compute_trade_metrics(
        trades,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        years=max(1.0 / 365.0, research_years),
    )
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

    tid = _next_trial_id(log_path) if log_path is not None else "dry-run"
    if log_path is not None:
        append_experiment_log(
            {
                "trial_id": tid,
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "split": "mtf_4h_compass_1h_pullback_plus_4h_breakout_research_80pct",
                "holdout_access_count": 0,
                "note": (
                    f"todo-optimasi 2.1 baseline {label} "
                    f"(1R={cost_model.risk_per_trade_pct:.2%})"
                ),
                "params": {
                    "cost_model": asdict(cost_model),
                    "mtf_strategy": asdict(cfg),
                    "hwm_reserve_ratio": reserve_ratio,
                    "drawdown_throttle": asdict(throttle_cfg),
                },
                "diagnostics": asdict(diag),
                "consistency": asdict(consistency),
                "compounded": asdict(compounded),
                "compounded_mc_2000": compounded_mc,
                "todo_6_1": asdict(sample),
                "todo_6_2": wf,
                "todo_6_3": mc,
            },
            log_path=log_path,
        )

    return {
        "trial_id": tid,
        "label": label,
        "tp_r": tp_r,
        "diag": diag,
        "trade_metrics": trade_metrics,
        "consistency": consistency,
        "compounded": compounded,
        "compounded_mc": compounded_mc,
        "wf": wf,
        "mc": mc,
    }


def main() -> None:
    """Run todo 2.1 baseline comparison for trial-027 (TP=1.0R) and trial-023 (TP=1.5R)."""
    df_4h, funding_4h, _ = load_research_4h_dataset()
    df_1h, funding_1h, warmup_end = load_research_1h_dataset()
    split_cfg = load_split_config()
    cost_model = load_cost_model()
    base_cfg = load_mtf_strategy_config()
    reserve_ratio = load_hwm_reserve_ratio()
    throttle_cfg = load_drawdown_throttle_config()

    variants = [
        ("trial-027 (TP=1.0R)", 1.0),
        ("trial-023 (TP=1.5R)", 1.5),
    ]
    results = [
        evaluate_baseline_variant(
            label,
            tp_r,
            df_1h=df_1h,
            funding_1h=funding_1h,
            df_4h=df_4h,
            funding_4h=funding_4h,
            warmup_end=warmup_end,
            split_cfg=split_cfg,
            cost_model=cost_model,
            base_cfg=base_cfg,
            reserve_ratio=reserve_ratio,
            throttle_cfg=throttle_cfg,
        )
        for label, tp_r in variants
    ]

    print("=== TODO 2.1 BASELINE COMPARISON (1R=3.0%, 100 USDC + Compounding, 0 Holdout) ===")
    for res in results:
        d = res["diag"]
        tm = res["trade_metrics"]
        c = res["compounded"]
        cmc = res["compounded_mc"]
        wf_tr = res["wf"]["train_aggregate"]
        wf_val = res["wf"]["val_aggregate"]
        cons = res["consistency"]
        print(
            f"[{res['trial_id']}] {res['label']}: "
            f"Trades={cons.trades} WR={cons.win_rate_pct:.2f}% "
            f"NetR={d.net_r:+.2f}R Exp={tm['expectancy_r']:+.4f}R PF={tm['profit_factor']:.3f} "
            f"Sh={tm['sharpe_ratio']:.2f} PosYrs={cons.years_positive}/{cons.total_years} | "
            f"NetUSDC={c.net_profit_usdc:+.2f} (Final={c.final_total_equity:.2f}) "
            f"CAGR={c.cagr_pct:.2f}% MaxDD={c.max_drawdown_pct:.2f}% "
            f"MC_dd95={cmc['dd95_pct']:.2f}% (OOS_dd95={res['mc']['dd95_pct']:.2f}%)"
        )
        print(
            f"    WF Train: Trades={int(wf_tr['trades'])} NetR={wf_tr['total_net_r']:+.2f}R "
            f"PF={wf_tr['profit_factor']} Sh={wf_tr['sharpe_ratio']} | "
            f"WF Val: Trades={int(wf_val['trades'])} NetR={wf_val['total_net_r']:+.2f}R "
            f"PF={wf_val['profit_factor']} Sh={wf_val['sharpe_ratio']} "
            f"PosFolds={res['wf']['positive_folds']}/{res['wf']['fold_count']}"
        )


if __name__ == "__main__":
    main()
