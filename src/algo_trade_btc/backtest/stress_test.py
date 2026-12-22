"""Pessimistic 2x slippage (0.10% per side) + full funding stress test for todo 6.5."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from algo_trade_btc.backtest.costs import BacktestCostModel, load_cost_model
from algo_trade_btc.backtest.metrics import format_diagnostic_report
from algo_trade_btc.backtest.mtf_runner import (
    evaluate_mtf_walk_forward,
    load_mtf_strategy_config,
    load_research_1h_dataset,
    run_mtf_simulation,
)
from algo_trade_btc.backtest.sample_check import (
    DEFAULT_EXPERIMENT_LOG,
    _next_trial_id,
    append_experiment_log,
    load_research_4h_dataset,
)
from algo_trade_btc.data.splits import load_split_config

STRESS_SLIPPAGE_BPS_PER_SIDE = 10.0  # 0.10% per side (0.20% round-trip)


def build_pessimistic_cost_model(
    base: BacktestCostModel,
    *,
    slippage_bps: float = STRESS_SLIPPAGE_BPS_PER_SIDE,
) -> BacktestCostModel:
    """Create an in-memory pessimistic cost model (0.10% per side on all entries and exits)."""
    if slippage_bps < 0:
        raise ValueError(f"slippage_bps must be >= 0, got {slippage_bps}")
    return BacktestCostModel(
        fee_rate_maker=base.fee_rate_maker,
        fee_rate_taker=base.fee_rate_taker,
        slippage_bps_per_side=slippage_bps,
        taker_latency_ms=base.taker_latency_ms,
        risk_per_trade_pct=base.risk_per_trade_pct,
        initial_capital=base.initial_capital,
        entry_slippage_bps=slippage_bps,
        exit_slippage_bps=slippage_bps,
        tp_slippage_bps=slippage_bps,
    )


def evaluate_stress_gate(
    *,
    expectancy_r: float,
    profit_factor: float,
    min_profit_factor: float = 1.05,
) -> dict[str, Any]:
    """Check todo 6.5 acceptance gate: Expectancy > 0R and Profit Factor >= 1.05."""
    exp_ok = expectancy_r > 0.0
    pf_ok = profit_factor >= min_profit_factor
    return {
        "expectancy_gt_0": exp_ok,
        "profit_factor_ge_1_05": pf_ok,
        "passed": exp_ok and pf_ok,
    }


def main() -> None:
    """Run todo 6.5 pessimistic 2x slippage test strictly on the 80% Research split."""
    df_4h, funding_4h, _ = load_research_4h_dataset()
    df_1h, funding_1h, warmup_end = load_research_1h_dataset()
    split_cfg = load_split_config()
    base_cost = load_cost_model()
    stress_cost = build_pessimistic_cost_model(base_cost)
    mtf_cfg = load_mtf_strategy_config()

    trades, diag = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=stress_cost,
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
    wf = evaluate_mtf_walk_forward(
        trades, split_cfg, risk_per_trade_pct=stress_cost.risk_per_trade_pct
    )
    wf.pop("oos_net_rs", None)
    vm = wf["val_aggregate"]
    gate = evaluate_stress_gate(
        expectancy_r=float(vm["expectancy_r"]),
        profit_factor=float(vm["profit_factor"]),
    )

    tid = _next_trial_id(DEFAULT_EXPERIMENT_LOG)
    append_experiment_log(
        {
            "trial_id": tid,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "split": "todo_6_5_pessimistic_2x_slippage_research_80pct",
            "holdout_access_count": 0,
            "note": "0.10% (10 bps) slippage per side on entry/exit/TP + full historical funding",
            "stress_cost_model": asdict(stress_cost),
            "diagnostics": diag.__dict__,
            "val_aggregate": vm,
            "todo_6_5_gate": gate,
        }
    )

    print(f"Trial ID: {tid}")
    print(format_diagnostic_report(diag))
    print("\n=== TODO 6.5: PESSIMISTIC 2x SLIPPAGE (0.10% PER SIDE) ===")
    print(f"Status        : {'PASS' if gate['passed'] else 'FAIL'}")
    print(f"Val Trades    : {int(vm['trades'])}")
    print(f"Val Expectancy: {vm['expectancy_r']:+.4f}R (> 0R: {gate['expectancy_gt_0']})")
    print(f"Val PF        : {vm['profit_factor']:.4f} (>= 1.05: {gate['profit_factor_ge_1_05']})")
    print(f"Val Sharpe    : {vm['sharpe_ratio']:.4f}")
    print(f"Val Max DD    : {vm['max_drawdown_pct']:.4f}%")
    print(f"Logged to     : {DEFAULT_EXPERIMENT_LOG}")


if __name__ == "__main__":
    main()
