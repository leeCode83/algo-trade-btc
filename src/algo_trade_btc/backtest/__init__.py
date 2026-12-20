"""Honest, anti-illusion backtest simulator components (Group 3)."""

from algo_trade_btc.backtest.costs import (
    BacktestCostModel,
    apply_taker_slippage,
    collect_position_funding_rates,
    compute_execution_timestamp,
    compute_funding_payment,
    load_cost_model,
)
from algo_trade_btc.backtest.execution_t1 import align_signals_t_plus_1, verify_no_lookahead
from algo_trade_btc.backtest.intrabar import resolve_intrabar_exit
from algo_trade_btc.backtest.metrics import (
    DiagnosticReport,
    TradeRecord,
    build_diagnostic_report,
    format_diagnostic_report,
)

__all__ = [
    "BacktestCostModel",
    "DiagnosticReport",
    "TradeRecord",
    "align_signals_t_plus_1",
    "apply_taker_slippage",
    "build_diagnostic_report",
    "collect_position_funding_rates",
    "compute_execution_timestamp",
    "compute_funding_payment",
    "format_diagnostic_report",
    "load_cost_model",
    "resolve_intrabar_exit",
    "verify_no_lookahead",
]
