"""Head-to-head evaluation of todo 3.1 1H Pullback variants on 80% Research (0 Holdout)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pandas as pd

from algo_trade_btc.backtest.compounded import simulate_compounded_equity
from algo_trade_btc.backtest.costs import BacktestCostModel, load_cost_model
from algo_trade_btc.backtest.metrics import compute_consistency_metrics
from algo_trade_btc.backtest.mtf_runner import (
    MtfStrategyConfig,
    evaluate_mtf_walk_forward,
    load_mtf_strategy_config,
    load_research_1h_dataset,
    run_mtf_simulation,
)
from algo_trade_btc.backtest.sample_check import load_research_4h_dataset
from algo_trade_btc.backtest.walk_forward import compute_trade_metrics
from algo_trade_btc.data.splits import load_split_config
from algo_trade_btc.risk import (
    DrawdownThrottleConfig,
    load_drawdown_throttle_config,
    load_hwm_reserve_ratio,
)


def _run_cfg(
    cfg: MtfStrategyConfig,
    *,
    df_1h: pd.DataFrame,
    funding_1h: pd.Series,
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    warmup_end: pd.Timestamp,
    cost_model: BacktestCostModel,
    research_years: float,
    split_cfg: dict[str, Any],
    reserve_ratio: float,
    throttle_cfg: DrawdownThrottleConfig,
) -> dict[str, Any]:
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
        breakeven_offset_r=cfg.breakeven_offset_r,
        partial_tp_enabled=cfg.partial_tp_enabled,
        partial_tp_r=cfg.partial_tp_r,
        partial_tp_fraction=cfg.partial_tp_fraction,
        macro_ema200_filter=cfg.macro_ema200_filter,
        allow_short=cfg.allow_short,
        rsi_min=cfg.rsi_min,
        rsi_max=cfg.rsi_max,
        loss_cooldown_bars=cfg.loss_cooldown_bars,
        unblock_funding_when_disabled=cfg.unblock_funding_when_disabled,
        pullback_1h_enabled=cfg.pullback_1h_enabled,
        ema200_slope_bars_4h=cfg.ema200_slope_bars_4h,
        ema21_pullback_low_mult=cfg.ema21_pullback_low_mult,
        ema21_pullback_high_mult=cfg.ema21_pullback_high_mult,
        breakout_4h=cfg.breakout_4h,
        mean_rev_1h=cfg.mean_rev_1h,
        funding_squeeze_1h=cfg.funding_squeeze_1h,
    )
    tm = compute_trade_metrics(
        trades,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        years=max(1.0 / 365.0, research_years),
    )
    cons = compute_consistency_metrics(trades)
    comp = simulate_compounded_equity(
        [t.net_r for t in trades],
        initial_capital=cost_model.initial_capital,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        years=max(1.0 / 365.0, research_years),
        reserve_ratio=reserve_ratio,
        throttle_config=throttle_cfg,
    )
    wf = evaluate_mtf_walk_forward(
        trades, split_cfg, risk_per_trade_pct=cost_model.risk_per_trade_pct
    )
    return {
        "trades": cons.trades,
        "wr": cons.win_rate_pct,
        "net_r": round(diag.net_r, 2),
        "exp": round(tm["expectancy_r"], 4),
        "pf": round(tm["profit_factor"], 3),
        "sharpe": round(tm["sharpe_ratio"], 2),
        "yrs": f"{cons.years_positive}/{cons.total_years}",
        "final_usdc": round(comp.final_total_equity, 2),
        "cagr": round(comp.cagr_pct, 2),
        "max_dd": round(comp.max_drawdown_pct, 2),
        "wf_val_pf": wf["val_aggregate"]["profit_factor"],
        "wf_val_sh": wf["val_aggregate"]["sharpe_ratio"],
        "wf_folds": f"{wf['positive_folds']}/{wf['fold_count']}",
    }


def main() -> None:
    """Run Baseline (trial-033) vs 3 variants of todo 3.1 on 80% Research split."""
    df_4h, funding_4h, _ = load_research_4h_dataset()
    df_1h, funding_1h, warmup_end = load_research_1h_dataset()
    split_cfg = load_split_config()
    cost_model = load_cost_model()
    base = load_mtf_strategy_config()
    reserve_ratio = load_hwm_reserve_ratio()
    throttle_cfg = load_drawdown_throttle_config()
    research_years = (
        pd.Timestamp(split_cfg["outer"]["research_end"]) - warmup_end
    ).total_seconds() / (365.25 * 86400.0)

    variants: list[tuple[str, MtfStrategyConfig]] = [
        ("Baseline (trial-033)", base),
        ("Varian A (EMA200_4H Slope 6bar/24h)", replace(base, ema200_slope_bars_4h=6)),
        (
            "Varian B (EMA21 [0.994,1.002] + RSI [45,58])",
            replace(
                base,
                ema21_pullback_low_mult=0.994,
                ema21_pullback_high_mult=1.002,
                rsi_min=45.0,
                rsi_max=58.0,
            ),
        ),
        ("Varian C (4H Breakout Only / Pullback OFF)", replace(base, pullback_1h_enabled=False)),
    ]

    print("=== TODO 3.1 HEAD-TO-HEAD (80% Research, 1R=3%, 0 Holdout) ===")
    for name, cfg in variants:
        comb = _run_cfg(
            cfg,
            df_1h=df_1h,
            funding_1h=funding_1h,
            df_4h=df_4h,
            funding_4h=funding_4h,
            warmup_end=warmup_end,
            cost_model=cost_model,
            research_years=research_years,
            split_cfg=split_cfg,
            reserve_ratio=reserve_ratio,
            throttle_cfg=throttle_cfg,
        )
        pb_pf = "N/A"
        pb_n = 0
        pb_net = 0.0
        if cfg.pullback_1h_enabled:
            pb_only = _run_cfg(
                replace(cfg, breakout_4h=replace(cfg.breakout_4h, enabled=False)),
                df_1h=df_1h,
                funding_1h=funding_1h,
                df_4h=df_4h,
                funding_4h=funding_4h,
                warmup_end=warmup_end,
                cost_model=cost_model,
                research_years=research_years,
                split_cfg=split_cfg,
                reserve_ratio=reserve_ratio,
                throttle_cfg=throttle_cfg,
            )
            pb_pf = str(pb_only["pf"])
            pb_n = pb_only["trades"]
            pb_net = pb_only["net_r"]
        print(
            f"{name}: Comb[n={comb['trades']} WR={comb['wr']}% Net={comb['net_r']:+.2f}R "
            f"Exp={comb['exp']:+.4f}R PF={comb['pf']} Sh={comb['sharpe']} Yrs={comb['yrs']} "
            f"USDC={comb['final_usdc']} DD={comb['max_dd']}% "
            f"WF_PF={comb['wf_val_pf']} WF_Sh={comb['wf_val_sh']} Folds={comb['wf_folds']}] | "
            f"PB_Only[n={pb_n} Net={pb_net:+.2f}R PF={pb_pf}]",
            flush=True,
        )


if __name__ == "__main__":
    main()
