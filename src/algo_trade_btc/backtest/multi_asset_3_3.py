"""Multi-asset 4H Long-Only evaluation (BTC + ETH + SOL) for todo 3.3 (0 Holdout access)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from algo_trade_btc.backtest.compounded import simulate_compounded_equity
from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.metrics import TradeRecord, compute_consistency_metrics
from algo_trade_btc.backtest.monte_carlo import run_compounded_monte_carlo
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
from algo_trade_btc.risk import (
    DrawdownThrottleConfig,
    load_drawdown_throttle_config,
    load_hwm_reserve_ratio,
)

MULTI_ASSET_PORTFOLIO: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
MAX_COMBINED_MARGIN_SHARE = 0.80


def load_asset_research_datasets(
    symbol: str,
    *,
    processed_dir: Path = DEFAULT_PROCESSED_DIR,
    splits_path: Path = DEFAULT_SPLITS_PATH,
) -> tuple[pd.DataFrame, pd.Series, pd.DataFrame, pd.Series, pd.Timestamp, pd.Timestamp]:
    """Load 1H/4H OHLCV and funding for ``symbol`` strictly inside the 80% Research split."""
    split_cfg = load_split_config(splits_path)
    research_end = pd.Timestamp(split_cfg["outer"]["research_end"])
    warmup_bars = int(split_cfg["warmup"]["warmup_bars_4h"])
    sym = symbol.lower()

    df_4h = pd.read_parquet(processed_dir / f"{sym}_perp_4h.parquet")
    df_4h = (
        df_4h.loc[df_4h["timestamp"] <= research_end]
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    df_1h = pd.read_parquet(processed_dir / f"{sym}_perp_1h.parquet")
    df_1h = (
        df_1h.loc[df_1h["timestamp"] <= research_end]
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    f_raw = pd.read_parquet(processed_dir / f"{sym}_perp_funding_1h.parquet")
    f_raw = f_raw.loc[f_raw["timestamp"] <= research_end]
    f_map = f_raw.set_index("timestamp")["funding_rate_1h"]

    f_1h = pd.Series(
        f_map.reindex(pd.DatetimeIndex(df_1h["timestamp"])).fillna(0.0).to_numpy(dtype="float64"),
        index=df_1h.index,
    )
    f_4h_s = (
        f_map.resample("4h")
        .sum()
        .reindex(pd.DatetimeIndex(df_4h["timestamp"]))
        .fillna(0.0)
    )
    f_4h = pd.Series(f_4h_s.to_numpy(dtype="float64"), index=df_4h.index)
    warmup_end = pd.Timestamp(df_4h["timestamp"].iloc[warmup_bars])
    return df_1h, f_1h, df_4h, f_4h, warmup_end, research_end


def filter_trades_by_margin_cap(
    trades: list[TradeRecord],
    *,
    risk_per_trade_pct: float,
    leverage: float = 5.0,
    max_margin_share: float = MAX_COMBINED_MARGIN_SHARE,
) -> tuple[list[TradeRecord], float, int]:
    """Filter chronological trades so concurrent initial margin stays <= ``max_margin_share``."""
    ordered = sorted(trades, key=lambda t: (t.entry_time, t.exit_time))
    active: list[tuple[pd.Timestamp, float]] = []
    accepted: list[TradeRecord] = []
    peak_margin = 0.0
    skipped = 0

    for tr in ordered:
        active = [(ex, m) for ex, m in active if ex > tr.entry_time]
        sl_pct = tr.sl_distance_pct if tr.sl_distance_pct and tr.sl_distance_pct > 0 else 0.03
        # Initial margin fraction = (1R_risk / SL_pct) / leverage.
        margin_share = (risk_per_trade_pct / sl_pct) / leverage
        cur_margin = sum(m for _, m in active)
        if cur_margin + margin_share > max_margin_share:
            skipped += 1
            continue
        active.append((tr.exit_time, margin_share))
        peak_margin = max(peak_margin, cur_margin + margin_share)
        accepted.append(tr)

    return accepted, round(peak_margin * 100.0, 2), skipped


def evaluate_portfolio_allocation(
    all_trades: list[TradeRecord],
    *,
    risk_pct: float,
    initial_capital: float,
    research_years: float,
    reserve_ratio: float,
    throttle_cfg: DrawdownThrottleConfig,
) -> dict[str, Any]:
    """Evaluate combined multi-asset trades at one per-trade risk allocation."""
    filtered, peak_margin_pct, skipped = filter_trades_by_margin_cap(
        all_trades, risk_per_trade_pct=risk_pct
    )
    tm = compute_trade_metrics(
        filtered, risk_per_trade_pct=risk_pct, years=max(1.0 / 365.0, research_years)
    )
    cons = compute_consistency_metrics(filtered)
    comp = simulate_compounded_equity(
        [t.net_r for t in filtered],
        initial_capital=initial_capital,
        risk_per_trade_pct=risk_pct,
        years=max(1.0 / 365.0, research_years),
        reserve_ratio=reserve_ratio,
        throttle_config=throttle_cfg,
    )
    cmc = run_compounded_monte_carlo(
        [t.net_r for t in filtered],
        risk_per_trade_pct=risk_pct,
        initial_capital=initial_capital,
        reserve_ratio=reserve_ratio,
        throttle_config=throttle_cfg,
        iterations=2000,
        seed=42,
    )
    return {
        "risk_pct": round(risk_pct * 100.0, 2),
        "trades": cons.trades,
        "skipped_for_margin": skipped,
        "peak_margin_pct": peak_margin_pct,
        "win_rate_pct": cons.win_rate_pct,
        "total_net_r": round(tm["total_net_r"], 2),
        "expectancy_r": round(tm["expectancy_r"], 4),
        "profit_factor": round(tm["profit_factor"], 3),
        "sharpe_ratio": round(tm["sharpe_ratio"], 2),
        "years_positive": f"{cons.years_positive}/{cons.total_years}",
        "final_equity": round(comp.final_total_equity, 2),
        "cagr_pct": round(comp.cagr_pct, 2),
        "max_dd_pct": round(comp.max_drawdown_pct, 2),
        "mc_dd95_pct": round(cmc["dd95_pct"], 2),
    }


def main() -> None:
    """Run todo 3.3 multi-asset test on BTC, ETH, SOL (0 Holdout, 0 per-coin tuning)."""
    cost_model = load_cost_model()
    mtf_cfg = load_mtf_strategy_config()
    reserve_ratio = load_hwm_reserve_ratio()
    throttle_cfg = load_drawdown_throttle_config()

    per_asset: dict[str, dict[str, Any]] = {}
    all_trades: list[TradeRecord] = []
    min_warmup = None
    research_end_ts = None

    for sym in MULTI_ASSET_PORTFOLIO:
        df_1h, f_1h, df_4h, f_4h, warmup_end, research_end = load_asset_research_datasets(sym)
        if min_warmup is None or warmup_end < min_warmup:
            min_warmup = warmup_end
        research_end_ts = research_end
        years = max(1.0 / 365.0, (research_end - warmup_end).total_seconds() / (365.25 * 86400.0))
        trades, diag = run_mtf_simulation(
            df_1h,
            f_1h,
            df_4h,
            f_4h,
            warmup_end=warmup_end,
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
        tm = compute_trade_metrics(
            trades, risk_per_trade_pct=cost_model.risk_per_trade_pct, years=years
        )
        cons = compute_consistency_metrics(trades)
        asset_pass = tm["profit_factor"] >= 1.25 and tm["expectancy_r"] >= 0.08
        per_asset[sym] = {
            "trades": cons.trades,
            "win_rate_pct": cons.win_rate_pct,
            "total_net_r": round(diag.net_r, 2),
            "expectancy_r": round(tm["expectancy_r"], 4),
            "profit_factor": round(tm["profit_factor"], 3),
            "sharpe_ratio": round(tm["sharpe_ratio"], 2),
            "years_positive": f"{cons.years_positive}/{cons.total_years}",
            "passed_3_3_asset": asset_pass,
        }
        all_trades.extend(trades)

    assert min_warmup is not None and research_end_ts is not None
    comb_years = (research_end_ts - min_warmup).total_seconds() / (365.25 * 86400.0)
    alloc_15 = evaluate_portfolio_allocation(
        all_trades,
        risk_pct=0.015,
        initial_capital=cost_model.initial_capital,
        research_years=comb_years,
        reserve_ratio=reserve_ratio,
        throttle_cfg=throttle_cfg,
    )
    alloc_20 = evaluate_portfolio_allocation(
        all_trades,
        risk_pct=0.020,
        initial_capital=cost_model.initial_capital,
        research_years=comb_years,
        reserve_ratio=reserve_ratio,
        throttle_cfg=throttle_cfg,
    )

    assets_passed = sum(1 for v in per_asset.values() if v["passed_3_3_asset"])
    gate = {
        "assets_passed_ge_2_of_3": assets_passed >= 2,
        "trades_ge_800": alloc_15["trades"] >= 800,
        "max_dd_le_25_at_15pct": alloc_15["max_dd_pct"] <= 25.0,
        "max_dd_le_25_at_20pct": alloc_20["max_dd_pct"] <= 25.0,
    }
    tid = _next_trial_id(DEFAULT_EXPERIMENT_LOG)
    append_experiment_log(
        {
            "trial_id": tid,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "split": "multi_asset_btc_eth_sol_research_80pct",
            "holdout_access_count": 0,
            "note": "todo-optimasi 3.3 multi-asset BTC+ETH+SOL (0 per-coin tuning)",
            "params": {"mtf_strategy": asdict(mtf_cfg), "symbols": list(MULTI_ASSET_PORTFOLIO)},
            "per_asset": per_asset,
            "portfolio_1_5pct": alloc_15,
            "portfolio_2_0pct": alloc_20,
            "gate_3_3": gate,
        }
    )

    print(f"=== TODO 3.3 MULTI-ASSET REPORT ({tid}, 0 Holdout) ===")
    for sym, m in per_asset.items():
        print(f"  {sym}: {m}")
    print(f"  PORTFOLIO 1.5%: {alloc_15}")
    print(f"  PORTFOLIO 2.0%: {alloc_20}")
    print(f"  GATE 3.3: {gate}")


if __name__ == "__main__":
    main()
