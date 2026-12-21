"""Compounded equity simulation with HWM Ratchet and Drawdown Throttle (todo-optimasi 1.2)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from algo_trade_btc.risk.compounding import (
    DEFAULT_RESERVE_RATIO,
    HwmRatchetState,
    step_hwm_ratchet_trade,
)
from algo_trade_btc.risk.sizing import HARD_MAX_RISK_FRACTION
from algo_trade_btc.risk.throttle import (
    DrawdownThrottleConfig,
    compute_drawdown_pct,
    drawdown_risk_multiplier,
)


@dataclass(frozen=True)
class CompoundedEquityReport:
    """Summary of compounded equity path under HWM Ratchet and Drawdown Throttle."""

    initial_capital: float
    final_working_capital: float
    final_reserve_capital: float
    final_total_equity: float
    net_profit_usdc: float
    net_return_pct: float
    cagr_pct: float
    max_drawdown_pct: float
    hwm_equity: float
    executed_trades: int
    total_input_trades: int
    stopped_by_throttle: bool
    risk_per_trade_pct: float
    reserve_ratio: float


def simulate_compounded_equity(
    net_rs: Sequence[float],
    *,
    initial_capital: float = 100.0,
    risk_per_trade_pct: float = 0.03,
    years: float = 1.0,
    reserve_ratio: float = DEFAULT_RESERVE_RATIO,
    throttle_config: DrawdownThrottleConfig | None = None,
) -> CompoundedEquityReport:
    """Simulate chronological compounded equity using HWM Ratchet and Drawdown Throttle."""
    if initial_capital <= 0:
        raise ValueError(f"initial_capital must be > 0, got {initial_capital}")
    if not (0.0 < risk_per_trade_pct <= HARD_MAX_RISK_FRACTION):
        raise ValueError(
            f"risk_per_trade_pct must be in (0, {HARD_MAX_RISK_FRACTION}], "
            f"got {risk_per_trade_pct}"
        )
    if years <= 0:
        raise ValueError(f"years must be > 0, got {years}")

    cfg = throttle_config if throttle_config is not None else DrawdownThrottleConfig()
    state = HwmRatchetState(
        hwm_equity=float(initial_capital),
        working_capital=float(initial_capital),
        reserve_capital=0.0,
    )
    max_dd_pct = 0.0
    executed = 0
    stopped = False

    for r in net_rs:
        total_equity = state.working_capital + state.reserve_capital
        dd = compute_drawdown_pct(total_equity, state.hwm_equity)
        mult = drawdown_risk_multiplier(dd, config=cfg)
        if mult <= 0.0:
            stopped = True
            break

        # Position risk scales off active working_capital, keeping reserve_capital ring-fenced.
        pnl_usd = state.working_capital * risk_per_trade_pct * mult * float(r)
        state = step_hwm_ratchet_trade(state, pnl_usd, reserve_ratio=reserve_ratio)
        executed += 1

        new_total = state.working_capital + state.reserve_capital
        dd_after_pct = compute_drawdown_pct(new_total, state.hwm_equity) * 100.0
        if dd_after_pct > max_dd_pct:
            max_dd_pct = dd_after_pct

    final_total = state.working_capital + state.reserve_capital
    net_profit = final_total - initial_capital
    net_return_pct = (net_profit / initial_capital) * 100.0
    cagr_pct = (
        (((final_total / initial_capital) ** (1.0 / years)) - 1.0) * 100.0
        if final_total > 0.0
        else -100.0
    )

    return CompoundedEquityReport(
        initial_capital=round(initial_capital, 4),
        final_working_capital=round(state.working_capital, 4),
        final_reserve_capital=round(state.reserve_capital, 4),
        final_total_equity=round(final_total, 4),
        net_profit_usdc=round(net_profit, 4),
        net_return_pct=round(net_return_pct, 4),
        cagr_pct=round(cagr_pct, 4),
        max_drawdown_pct=round(max_dd_pct, 4),
        hwm_equity=round(state.hwm_equity, 4),
        executed_trades=executed,
        total_input_trades=len(net_rs),
        stopped_by_throttle=stopped,
        risk_per_trade_pct=round(risk_per_trade_pct * 100.0, 4),
        reserve_ratio=round(reserve_ratio, 4),
    )


def format_compounded_report(report: CompoundedEquityReport) -> str:
    """Format compounded equity summary cleanly for console/log output."""
    return "\n".join(
        [
            "=== COMPOUNDED EQUITY REPORT (HWM RATCHET + THROTTLE) ===",
            f"Initial Capital   : {report.initial_capital:.2f} USDC "
            f"(1R={report.risk_per_trade_pct:.2f}%, reserve={report.reserve_ratio:.0%})",
            f"Final Total Equity: {report.final_total_equity:.2f} USDC "
            f"(Working={report.final_working_capital:.2f}, "
            f"Reserve={report.final_reserve_capital:.2f})",
            f"Net Profit / CAGR : {report.net_profit_usdc:+.2f} USDC "
            f"({report.net_return_pct:+.2f}%, CAGR={report.cagr_pct:.2f}%/yr)",
            f"Max Drawdown      : {report.max_drawdown_pct:.2f}% "
            f"(Trades={report.executed_trades}/{report.total_input_trades}, "
            f"Stopped={report.stopped_by_throttle})",
        ]
    )
