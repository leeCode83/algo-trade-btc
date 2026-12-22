"""Parameter sensitivity analysis (-20%, -10%, +10%, +20%) for todo 6.4."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.mtf_runner import (
    MtfStrategyConfig,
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

SHIFTS: tuple[float, ...] = (-0.20, -0.10, 0.10, 0.20)


@dataclass(frozen=True)
class SensitivityVariant:
    """Single one-at-a-time perturbed configuration for todo 6.4."""

    param_name: str
    shift_pct: float
    base_value: float
    perturbed_value: float
    config: MtfStrategyConfig


def _shift_int(base: int, shift: float, minimum: int) -> int:
    return max(minimum, int(round(base * (1.0 + shift))))


def _shift_float(base: float, shift: float) -> float:
    return round(base * (1.0 + shift), 4)


def build_sensitivity_variants(
    base_cfg: MtfStrategyConfig,
    *,
    shifts: tuple[float, ...] = SHIFTS,
) -> list[SensitivityVariant]:
    """Generate 32 one-at-a-time parameter shifts (-20%, -10%, +10%, +20%) in memory."""
    variants: list[SensitivityVariant] = []
    specs: list[tuple[str, float | int, bool, int]] = [
        ("sl_atr_4h_mult", base_cfg.sl_atr_4h_mult, False, 0),
        ("tp_r_multiple", base_cfg.tp_r_multiple, False, 0),
        ("max_hold_bars_1h", base_cfg.max_hold_bars_1h, True, 1),
        ("loss_cooldown_bars", base_cfg.loss_cooldown_bars, True, 0),
        ("breakout_4h.lookback_bars_4h", base_cfg.breakout_4h.lookback_bars_4h, True, 2),
        ("breakout_4h.sl_atr_4h_mult", base_cfg.breakout_4h.sl_atr_4h_mult, False, 0),
        ("breakout_4h.tp_r_multiple", base_cfg.breakout_4h.tp_r_multiple, False, 0),
        ("breakout_4h.max_hold_bars_1h", base_cfg.breakout_4h.max_hold_bars_1h, True, 1),
    ]

    for name, base_val, is_int, min_val in specs:
        for shift in shifts:
            new_val: float | int = (
                _shift_int(int(base_val), shift, min_val)
                if is_int
                else _shift_float(float(base_val), shift)
            )
            if name.startswith("breakout_4h."):
                field_name = name.split(".", maxsplit=1)[1]
                new_bo = replace(base_cfg.breakout_4h, **{field_name: new_val})
                cfg = replace(base_cfg, breakout_4h=new_bo)
            else:
                cfg = replace(base_cfg, **{name: new_val})
            variants.append(
                SensitivityVariant(
                    param_name=name,
                    shift_pct=round(shift * 100.0, 1),
                    base_value=float(base_val),
                    perturbed_value=float(new_val),
                    config=cfg,
                )
            )
    return variants


def evaluate_sensitivity_summary(
    results: list[dict[str, Any]],
    *,
    min_pass_pct: float = 75.0,
) -> dict[str, Any]:
    """Aggregate per-variant results and evaluate the >= 75% robustness gate."""
    total = len(results)
    passed_count = sum(1 for r in results if r["passed"])
    pass_rate_pct = (passed_count / total * 100.0) if total > 0 else 0.0
    return {
        "total_variants": total,
        "passed_variants": passed_count,
        "pass_rate_pct": round(pass_rate_pct, 2),
        "min_pass_pct": min_pass_pct,
        "passed": total > 0 and pass_rate_pct >= min_pass_pct,
    }


def main() -> None:
    """Run todo 6.4 parameter sensitivity strictly on the 80% Research split."""
    df_4h, funding_4h, _ = load_research_4h_dataset()
    df_1h, funding_1h, warmup_end = load_research_1h_dataset()
    split_cfg = load_split_config()
    cost_model = load_cost_model()
    base_cfg = load_mtf_strategy_config()

    variants = build_sensitivity_variants(base_cfg)
    results: list[dict[str, Any]] = []

    print(f"Running todo 6.4 parameter sensitivity ({len(variants)} variants, 0 Holdout access)...")
    for v in variants:
        trades, _ = run_mtf_simulation(
            df_1h,
            funding_1h,
            df_4h,
            funding_4h,
            warmup_end=warmup_end,
            cost_model=cost_model,
            sl_atr_mult=v.config.sl_atr_mult,
            sl_timeframe=v.config.sl_timeframe,
            sl_atr_4h_mult=v.config.sl_atr_4h_mult,
            tp_r_multiple=v.config.tp_r_multiple,
            max_hold_bars_1h=v.config.max_hold_bars_1h,
            breakeven_trigger_r=v.config.breakeven_trigger_r,
            breakeven_offset_r=v.config.breakeven_offset_r,
            partial_tp_enabled=v.config.partial_tp_enabled,
            partial_tp_r=v.config.partial_tp_r,
            partial_tp_fraction=v.config.partial_tp_fraction,
            macro_ema200_filter=v.config.macro_ema200_filter,
            allow_short=v.config.allow_short,
            rsi_min=v.config.rsi_min,
            rsi_max=v.config.rsi_max,
            loss_cooldown_bars=v.config.loss_cooldown_bars,
            unblock_funding_when_disabled=v.config.unblock_funding_when_disabled,
            pullback_1h_enabled=v.config.pullback_1h_enabled,
            ema200_slope_bars_4h=v.config.ema200_slope_bars_4h,
            ema21_pullback_low_mult=v.config.ema21_pullback_low_mult,
            ema21_pullback_high_mult=v.config.ema21_pullback_high_mult,
            breakout_4h=v.config.breakout_4h,
            mean_rev_1h=v.config.mean_rev_1h,
            funding_squeeze_1h=v.config.funding_squeeze_1h,
        )
        wf = evaluate_mtf_walk_forward(
            trades, split_cfg, risk_per_trade_pct=cost_model.risk_per_trade_pct
        )
        vm = wf["val_aggregate"]
        exp_r = float(vm["expectancy_r"])
        pf = float(vm["profit_factor"])
        ok = exp_r > 0.0 and pf >= 1.10
        row = {
            "param": v.param_name,
            "shift_pct": v.shift_pct,
            "base": v.base_value,
            "value": v.perturbed_value,
            "val_trades": int(vm["trades"]),
            "val_expectancy_r": exp_r,
            "val_profit_factor": pf,
            "val_sharpe": float(vm["sharpe_ratio"]),
            "passed": ok,
        }
        results.append(row)
        print(
            f"  {v.param_name:30s} {v.shift_pct:+5.0f}% "
            f"({v.base_value:g} -> {v.perturbed_value:g}) "
            f"| n={row['val_trades']:3d} Exp={exp_r:+6.4f}R "
            f"PF={pf:5.2f} Sh={row['val_sharpe']:5.2f} "
            f"| {'PASS' if ok else 'FAIL'}"
        )

    summary = evaluate_sensitivity_summary(results)
    tid = _next_trial_id(DEFAULT_EXPERIMENT_LOG)
    append_experiment_log(
        {
            "trial_id": tid,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "split": "todo_6_4_sensitivity_research_80pct",
            "holdout_access_count": 0,
            "summary": summary,
            "variants": results,
        }
    )

    print("\n=== TODO 6.4 SENSITIVITY SUMMARY ===")
    print(
        f"Status : {'PASS' if summary['passed'] else 'FAIL'} | "
        f"{summary['passed_variants']}/{summary['total_variants']} "
        f"({summary['pass_rate_pct']:.2f}% >= {summary['min_pass_pct']:.0f}%)"
    )
    print(f"Logged : {DEFAULT_EXPERIMENT_LOG} ({tid})")


if __name__ == "__main__":
    main()
