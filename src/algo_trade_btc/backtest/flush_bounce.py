"""Causal 15m/1H Flush Bounce simulator for todo 3.2 (0% maker fee, 0 Holdout access)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from algo_trade_btc.backtest.compounded import simulate_compounded_equity
from algo_trade_btc.backtest.costs import (
    BacktestCostModel,
    apply_taker_slippage,
    is_entry_limit_filled,
    load_cost_model,
)
from algo_trade_btc.backtest.intrabar import resolve_intrabar_exit
from algo_trade_btc.backtest.metrics import TradeRecord, compute_consistency_metrics
from algo_trade_btc.backtest.monte_carlo import run_compounded_monte_carlo
from algo_trade_btc.backtest.mtf_runner import (
    _compute_atr,
    align_closed_4h_to_1h,
    load_mtf_strategy_config,
    load_research_1h_dataset,
    run_mtf_simulation,
)
from algo_trade_btc.backtest.sample_check import DEFAULT_PROCESSED_DIR, load_research_4h_dataset
from algo_trade_btc.backtest.walk_forward import compute_trade_metrics
from algo_trade_btc.data.splits import DEFAULT_SPLITS_PATH, load_split_config
from algo_trade_btc.risk import load_drawdown_throttle_config, load_hwm_reserve_ratio
from algo_trade_btc.router import compute_regime_sensors


@dataclass(frozen=True)
class FlushBounceConfig:
    """Configuration for one Flush Bounce candidate."""

    name: str
    timeframe: Literal["15m", "1h"]
    drop_sigma: float
    sigma_window: int
    sl_atr_mult: float
    tp_r_multiple: float
    max_hold_bars: int
    macro_ema200_filter: bool = True
    breakeven_trigger_r: float = 0.75
    breakeven_offset_r: float = 0.15


def load_research_15m_dataset(
    processed_dir: Path = DEFAULT_PROCESSED_DIR,
    splits_path: Path = DEFAULT_SPLITS_PATH,
) -> tuple[pd.DataFrame, pd.Timestamp]:
    """Load 15m OHLCV strictly inside the 80% Research split."""
    split_cfg = load_split_config(splits_path)
    research_end = pd.Timestamp(split_cfg["outer"]["research_end"])
    warmup_bars_4h = int(split_cfg["warmup"]["warmup_bars_4h"])

    df_15m = pd.read_parquet(processed_dir / "btcusdt_perp_15m.parquet")
    df_15m = (
        df_15m.loc[df_15m["timestamp"] <= research_end]
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    df_4h = pd.read_parquet(processed_dir / "btcusdt_perp_4h.parquet")
    df_4h = (
        df_4h.loc[df_4h["timestamp"] <= research_end]
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    warmup_end = pd.Timestamp(df_4h["timestamp"].iloc[warmup_bars_4h])
    return df_15m, warmup_end


def run_flush_bounce_simulation(
    df_tf: pd.DataFrame,
    funding_1h: pd.DataFrame,
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    *,
    warmup_end: pd.Timestamp,
    cost_model: BacktestCostModel,
    cfg: FlushBounceConfig,
) -> list[TradeRecord]:
    """Run causal T+1 Flush Bounce simulation on 15m or 1H bars."""
    sensors_4h = compute_regime_sensors(df_4h, funding_4h)
    ctx_4h = pd.DataFrame(
        {
            "timestamp": df_4h["timestamp"].to_numpy(),
            "ema_200_4h": sensors_4h["ema_200"].to_numpy(),
            "close_4h": df_4h["close"].to_numpy(),
        }
    )
    merged = align_closed_4h_to_1h(df_tf, ctx_4h)
    ret = merged["close"].pct_change()
    # Shift rolling std by 1 bar so current candle never biases its own volatility baseline.
    sigma = ret.shift(1).rolling(cfg.sigma_window, min_periods=cfg.sigma_window).std()
    atr = _compute_atr(merged, 14)

    f1h = funding_1h.set_index("timestamp")["funding_rate_1h"].sort_index()
    f_index = pd.DatetimeIndex(f1h.index)
    f_vals = f1h.to_numpy(dtype="float64")

    trades: list[TradeRecord] = []
    open_entry_time: pd.Timestamp | None = None
    open_entry = open_ef = open_sl = open_tp = open_be = open_r = 0.0
    open_idx = 0

    mask_after = merged["timestamp"] >= warmup_end
    if not bool(mask_after.any()):
        return []
    start_idx = max(2, int(mask_after.idxmax()))

    for i in range(start_idx, len(merged) - 1):
        nb = merged.iloc[i + 1]
        nts = pd.Timestamp(nb["timestamp"])

        if open_entry_time is not None:
            reason, raw_exit = resolve_intrabar_exit(
                side="LONG",
                bar_open=float(nb["open"]),
                bar_high=float(nb["high"]),
                bar_low=float(nb["low"]),
                stop_loss=open_sl,
                take_profit=open_tp,
            )
            time_stopped = False
            if reason is None and (i + 1 - open_idx) >= cfg.max_hold_bars:
                reason, raw_exit = "SL", float(nb["close"])
                time_stopped = True

            if reason is not None and raw_exit is not None:
                exit_slip_bps = (
                    cost_model.effective_tp_slippage_bps
                    if (reason == "TP" and not time_stopped)
                    else cost_model.effective_exit_slippage_bps
                )
                ef = apply_taker_slippage(
                    raw_exit,
                    side="LONG",
                    is_entry=False,
                    slippage_bps=exit_slip_bps,
                )
                gross_r = (raw_exit - open_entry) / open_r
                slip_r = -(abs(open_ef - open_entry) + abs(ef - raw_exit)) / open_r
                lo_f = int(f_index.searchsorted(open_entry_time, side="right"))
                hi_f = int(f_index.searchsorted(nts, side="right"))
                fund_sum = float(f_vals[lo_f:hi_f].sum()) if hi_f > lo_f else 0.0
                fund_r = -fund_sum * (open_entry / open_r)
                net_r = gross_r + fund_r + slip_r
                trades.append(
                    TradeRecord(
                        side="LONG",
                        entry_time=open_entry_time,
                        exit_time=nts,
                        gross_r=gross_r,
                        funding_r=fund_r,
                        slippage_r=slip_r,
                        net_r=net_r,
                        entry_price=open_entry,
                        sl_distance_pct=open_r / open_entry if open_entry > 0 else None,
                    )
                )
                open_entry_time = None
            else:
                if float(nb["high"]) >= open_be:
                    open_sl = max(open_sl, open_entry + open_r * cfg.breakeven_offset_r)
            continue

        sig_prev = float(sigma.iloc[i - 1])
        ret_prev = float(ret.iloc[i - 1])
        atr_now = float(atr.iloc[i])
        if not np.isfinite(sig_prev) or sig_prev <= 0 or not np.isfinite(atr_now) or atr_now <= 0:
            continue

        # Flush on bar i-1 followed by bullish bounce confirmation close on bar i.
        flush_ok = ret_prev <= -cfg.drop_sigma * sig_prev
        bounce_ok = float(merged["close"].iloc[i]) > float(merged["open"].iloc[i])
        macro_ok = (not cfg.macro_ema200_filter) or (
            float(merged["close_4h"].iloc[i]) > float(merged["ema_200_4h"].iloc[i])
        )
        if not (flush_ok and bounce_ok and macro_ok):
            continue

        limit_price = float(nb["open"])
        if not is_entry_limit_filled(
            side="LONG",
            limit_price=limit_price,
            bar_high=float(nb["high"]),
            bar_low=float(nb["low"]),
            entry_fill_mode=cost_model.entry_fill_mode,
            touch_buffer_bps=cost_model.touch_buffer_bps,
        ):
            continue

        open_entry_time = nts
        open_entry = limit_price
        open_idx = i + 1
        open_ef = apply_taker_slippage(
            open_entry,
            side="LONG",
            is_entry=True,
            slippage_bps=cost_model.effective_entry_slippage_bps,
        )
        open_r = atr_now * cfg.sl_atr_mult
        open_sl = open_entry - open_r
        open_tp = open_entry + open_r * cfg.tp_r_multiple
        open_be = open_entry + open_r * cfg.breakeven_trigger_r

    return trades


def _merge_non_overlapping(
    base_trades: list[TradeRecord],
    extra_trades: list[TradeRecord],
) -> list[TradeRecord]:
    """Add ``extra_trades`` that do not overlap any active ``base_trades`` window."""
    accepted: list[TradeRecord] = []
    for cand in extra_trades:
        overlaps = any(
            not (cand.exit_time <= b.entry_time or cand.entry_time >= b.exit_time)
            for b in base_trades
        )
        if not overlaps:
            accepted.append(cand)
    return sorted(base_trades + accepted, key=lambda t: t.entry_time)


def main() -> None:
    """Evaluate 3 Flush Bounce variants standalone and merged with Baseline trial-033."""
    df_4h, funding_4h, _ = load_research_4h_dataset()
    df_1h, funding_1h_s, warmup_end = load_research_1h_dataset()
    df_15m, _ = load_research_15m_dataset()
    split_cfg = load_split_config()
    research_end = pd.Timestamp(split_cfg["outer"]["research_end"])
    funding_1h_df = pd.read_parquet(DEFAULT_PROCESSED_DIR / "btcusdt_perp_funding_1h.parquet")
    funding_1h_df = funding_1h_df.loc[funding_1h_df["timestamp"] <= research_end].copy()

    cost_model = load_cost_model()
    mtf_cfg = load_mtf_strategy_config()
    reserve_ratio = load_hwm_reserve_ratio()
    throttle_cfg = load_drawdown_throttle_config()
    research_years = (research_end - warmup_end).total_seconds() / (365.25 * 86400.0)

    base_trades, base_diag = run_mtf_simulation(
        df_1h,
        funding_1h_s,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cost_model,
        sl_atr_mult=mtf_cfg.sl_atr_mult,
        sl_timeframe=mtf_cfg.sl_timeframe,
        sl_atr_4h_mult=mtf_cfg.sl_atr_4h_mult,
        tp_r_multiple=mtf_cfg.tp_r_multiple,
        max_hold_bars_1h=mtf_cfg.max_hold_bars_1h,
        breakeven_trigger_r=mtf_cfg.breakeven_trigger_r,
        breakeven_offset_r=mtf_cfg.breakeven_offset_r,
        macro_ema200_filter=mtf_cfg.macro_ema200_filter,
        allow_short=mtf_cfg.allow_short,
        rsi_min=mtf_cfg.rsi_min,
        rsi_max=mtf_cfg.rsi_max,
        loss_cooldown_bars=mtf_cfg.loss_cooldown_bars,
        breakout_4h=mtf_cfg.breakout_4h,
    )
    base_tm = compute_trade_metrics(
        base_trades, risk_per_trade_pct=cost_model.risk_per_trade_pct, years=research_years
    )
    base_cmc = run_compounded_monte_carlo(
        [t.net_r for t in base_trades],
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
        initial_capital=cost_model.initial_capital,
        reserve_ratio=reserve_ratio,
        throttle_config=throttle_cfg,
        iterations=2000,
        seed=42,
    )
    print(
        f"BASE (trial-033): n={len(base_trades)} Net={base_diag.net_r:+.2f}R "
        f"PF={base_tm['profit_factor']:.3f} Sh={base_tm['sharpe_ratio']:.2f} "
        f"MC_dd95={base_cmc['dd95_pct']:.2f}%",
        flush=True,
    )

    candidates = [
        FlushBounceConfig("FB-1 (15m 3.5s EMA200)", "15m", 3.5, 96, 1.5, 1.2, 16, True),
        FlushBounceConfig("FB-2 (15m 4.0s NoMacro)", "15m", 4.0, 96, 1.5, 1.2, 16, False),
        FlushBounceConfig("FB-3 (1H 3.0s EMA200)", "1h", 3.0, 48, 1.5, 1.2, 12, True),
    ]

    for c in candidates:
        df_tf = df_15m if c.timeframe == "15m" else df_1h
        fb_trades = run_flush_bounce_simulation(
            df_tf,
            funding_1h_df,
            df_4h,
            funding_4h,
            warmup_end=warmup_end,
            cost_model=cost_model,
            cfg=c,
        )
        fb_tm = compute_trade_metrics(
            fb_trades, risk_per_trade_pct=cost_model.risk_per_trade_pct, years=research_years
        )
        fb_cons = compute_consistency_metrics(fb_trades)

        merged_trades = _merge_non_overlapping(base_trades, fb_trades)
        m_tm = compute_trade_metrics(
            merged_trades, risk_per_trade_pct=cost_model.risk_per_trade_pct, years=research_years
        )
        m_cons = compute_consistency_metrics(merged_trades)
        m_comp = simulate_compounded_equity(
            [t.net_r for t in merged_trades],
            initial_capital=cost_model.initial_capital,
            risk_per_trade_pct=cost_model.risk_per_trade_pct,
            years=research_years,
            reserve_ratio=reserve_ratio,
            throttle_config=throttle_cfg,
        )
        m_cmc = run_compounded_monte_carlo(
            [t.net_r for t in merged_trades],
            risk_per_trade_pct=cost_model.risk_per_trade_pct,
            initial_capital=cost_model.initial_capital,
            reserve_ratio=reserve_ratio,
            throttle_config=throttle_cfg,
            iterations=2000,
            seed=42,
        )
        print(
            f"{c.name} | Standalone: n={fb_cons.trades} WR={fb_cons.win_rate_pct}% "
            f"Net={fb_tm['total_net_r']:+.2f}R Exp={fb_tm['expectancy_r']:+.4f}R "
            f"PF={fb_tm['profit_factor']:.3f} Yrs={fb_cons.years_positive}/{fb_cons.total_years} | "
            f"Merged: n={m_cons.trades} WR={m_cons.win_rate_pct}% "
            f"Net={m_tm['total_net_r']:+.2f}R PF={m_tm['profit_factor']:.3f} "
            f"Sh={m_tm['sharpe_ratio']:.2f} "
            f"(dSh={m_tm['sharpe_ratio'] - base_tm['sharpe_ratio']:+.2f}) "
            f"USDC={m_comp.final_total_equity:.2f} MC_dd95={m_cmc['dd95_pct']:.2f}%",
            flush=True,
        )


if __name__ == "__main__":
    main()
