"""CLI runner executing todo 6.2 (Walk-Forward) and 6.3 (Monte Carlo) with logging."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.monte_carlo import run_monte_carlo_dd95
from algo_trade_btc.backtest.sample_check import (
    DEFAULT_EXPERIMENT_LOG,
    _next_trial_id,
    append_experiment_log,
    load_research_4h_dataset,
)
from algo_trade_btc.backtest.walk_forward import run_purged_walk_forward
from algo_trade_btc.data.splits import load_split_config


def main() -> None:
    """Run todo 6.2 and 6.3 strictly on the locked 80% Research split."""
    df_4h, funding_4h, warmup_bars = load_research_4h_dataset()
    split_cfg = load_split_config()
    cost_model = load_cost_model()

    wf_result = run_purged_walk_forward(
        df_4h,
        funding_4h,
        split_cfg,
        cost_model=cost_model,
        warmup_bars=warmup_bars,
    )
    oos_net_rs = wf_result.pop("oos_net_rs")

    mc_result = run_monte_carlo_dd95(
        oos_net_rs,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        iterations=1000,
        seed=42,
    )

    trial_id = _next_trial_id(DEFAULT_EXPERIMENT_LOG)
    append_experiment_log(
        {
            "trial_id": trial_id,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "split": "inner_purged_walk_forward_15_folds",
            "holdout_access_count": 0,
            "params": asdict(cost_model),
            "todo_6_2_walk_forward": {
                k: v for k, v in wf_result.items() if k != "folds"
            },
            "todo_6_3_monte_carlo": mc_result,
        },
        Path(DEFAULT_EXPERIMENT_LOG),
    )

    print(f"Trial ID: {trial_id}")
    print("=== TODO 6.2: PURGED WALK-FORWARD (15 FOLDS) ===")
    print(f"Status          : {'PASS' if wf_result['passed'] else 'FAIL'}")
    print(f"Train Aggregate : {wf_result['train_aggregate']}")
    print(f"Val Aggregate   : {wf_result['val_aggregate']}")
    print(
        f"Positive Folds  : {wf_result['positive_folds']}/{wf_result['fold_count']} "
        f"({wf_result['positive_fold_pct']:.2f}%)"
    )
    print(f"Sharpe Drop T->V: {wf_result['sharpe_drop_pct']:.2f}%")
    print(f"Targets         : {wf_result['targets']}")
    print("--- Per-Fold Val Net R ---")
    for f in wf_result["folds"]:
        print(
            f"Fold {f['fold_id']:2d}: val_trades={f['val_trades']:2d} "
            f"val_net_r={f['val_net_r']:+7.4f} val_sharpe={f['val_sharpe']:+6.2f}"
        )

    print("\n=== TODO 6.3: MONTE CARLO (1,000 SHUFFLES) ===")
    print(f"Status          : {'PASS' if mc_result['passed'] else 'FAIL'}")
    print(f"OOS Trades      : {mc_result['oos_trade_count']}")
    print(f"1R Risk/Capital : {mc_result['risk_per_trade_pct']:.4f}%")
    print(f"dd50            : {mc_result['dd50_pct']:.4f}%")
    print(f"dd95            : {mc_result['dd95_pct']:.4f}%")
    print(f"dd99            : {mc_result['dd99_pct']:.4f}%")
    print(
        f"Needs 1R Lower  : {mc_result['needs_risk_reduction']} "
        f"(recommended 1R={mc_result['calibrated_risk_pct']:.4f}%)"
    )
    print(f"Logged to       : {DEFAULT_EXPERIMENT_LOG}")


if __name__ == "__main__":
    main()
