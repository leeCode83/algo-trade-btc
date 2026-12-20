"""Deterministic end-to-end simulation runner combining router, strategies, and costs (5.5)."""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from algo_trade_btc.backtest.costs import BacktestCostModel, apply_taker_slippage
from algo_trade_btc.backtest.intrabar import resolve_intrabar_exit
from algo_trade_btc.backtest.metrics import (
    DiagnosticReport,
    TradeRecord,
    build_diagnostic_report,
)
from algo_trade_btc.router import (
    Regime,
    apply_regime_hysteresis,
    classify_regime_series,
    compute_regime_sensors,
)
from algo_trade_btc.strategies import (
    StrategySignal,
    StrategySpec,
    build_default_strategies,
    evaluate_strategy_signal,
)


def run_deterministic_simulation(
    df_4h: pd.DataFrame,
    funding_4h: pd.Series,
    *,
    cost_model: BacktestCostModel,
    strategies: Sequence[StrategySpec] | None = None,
    warmup_bars: int = 150,
) -> tuple[list[TradeRecord], DiagnosticReport]:
    """Run one strictly causal, deterministic 4H simulation and return trades + 8-metric report."""
    active_strategies = tuple(strategies) if strategies is not None else build_default_strategies()
    sensors = compute_regime_sensors(df_4h, funding_4h)
    candidates = classify_regime_series(sensors)
    active_regimes = apply_regime_hysteresis(candidates)

    trades: list[TradeRecord] = []
    open_signal: StrategySignal | None = None
    open_spec: StrategySpec | None = None
    open_sl = 0.0
    open_entry_idx = 0
    open_entry_time: pd.Timestamp | None = None
    open_entry_fill = 0.0
    open_risk_dist = 0.0

    # Iterate strictly forward: closed bar i schedules entries on bar i + 1 open (T+1).
    for i in range(warmup_bars, len(df_4h) - 1):
        next_bar = df_4h.iloc[i + 1]
        next_ts = pd.Timestamp(next_bar["timestamp"])

        if open_signal is not None and open_spec is not None and open_entry_time is not None:
            exit_reason, raw_exit = resolve_intrabar_exit(
                side=open_signal.side,
                bar_open=float(next_bar["open"]),
                bar_high=float(next_bar["high"]),
                bar_low=float(next_bar["low"]),
                stop_loss=open_sl,
                take_profit=open_signal.take_profit,
            )

            bars_held = (i + 1) - open_entry_idx
            max_bars = (
                open_spec.time_stop_bars
                if open_spec.time_stop_bars is not None
                else max(1, (open_spec.time_stop_hours or 24) // 4)
            )
            if exit_reason is None and bars_held >= max_bars:
                exit_reason = "SL"
                raw_exit = float(next_bar["close"])

            if exit_reason is not None and raw_exit is not None:
                exit_fill = apply_taker_slippage(
                    raw_exit,
                    side=open_signal.side,
                    is_entry=False,
                    slippage_bps=cost_model.effective_exit_slippage_bps,
                )
                direction = 1.0 if open_signal.side == "LONG" else -1.0
                gross_r = direction * (raw_exit - open_signal.entry_price) / open_risk_dist
                slip_entry_cost = abs(open_entry_fill - open_signal.entry_price) / open_risk_dist
                slip_exit_cost = abs(exit_fill - raw_exit) / open_risk_dist
                slippage_r = -(slip_entry_cost + slip_exit_cost)

                funding_slice = funding_4h.iloc[open_entry_idx + 1 : i + 2]
                notional_per_r = open_signal.entry_price / open_risk_dist
                funding_r = -direction * float(funding_slice.sum()) * notional_per_r
                net_r = gross_r + funding_r + slippage_r

                trades.append(
                    TradeRecord(
                        side=open_signal.side,
                        entry_time=open_entry_time,
                        exit_time=next_ts,
                        gross_r=gross_r,
                        funding_r=funding_r,
                        slippage_r=slippage_r,
                        net_r=net_r,
                    )
                )
                open_signal = None
                open_spec = None
                open_entry_time = None
            else:
                # Move SL to break-even once +1.0R is reached (zero hysteresis on exits).
                be = open_signal.breakeven_trigger_price
                if open_signal.side == "LONG" and float(next_bar["high"]) >= be:
                    open_sl = max(open_sl, open_signal.entry_price)
                elif open_signal.side == "SHORT" and float(next_bar["low"]) <= be:
                    open_sl = min(open_sl, open_signal.entry_price)
            continue

        regime = Regime(str(active_regimes.iloc[i]))
        if regime == Regime.HIGH_VOL_CHAOS:
            continue

        sensor_row = sensors.iloc[i]
        entry_price = float(next_bar["open"])
        for spec in active_strategies:
            sig = evaluate_strategy_signal(spec, sensor_row, regime, entry_price)
            if sig is not None:
                open_signal = sig
                open_spec = spec
                open_sl = sig.stop_loss
                open_entry_idx = i + 1
                open_entry_time = next_ts
                open_entry_fill = apply_taker_slippage(
                    entry_price,
                    side=sig.side,
                    is_entry=True,
                    slippage_bps=cost_model.effective_entry_slippage_bps,
                )
                open_risk_dist = abs(sig.entry_price - sig.stop_loss)
                break

    total_hours = max(4.0, float((len(df_4h) - warmup_bars) * 4))
    report = build_diagnostic_report(
        trades,
        total_hours=total_hours,
        risk_per_trade_pct=cost_model.risk_per_trade_pct,
    )
    return trades, report
