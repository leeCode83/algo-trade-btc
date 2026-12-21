"""Separated 8-metric diagnostic reporting for backtest simulations (todo 3.4)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from algo_trade_btc.risk.sizing import HARD_MAX_RISK_FRACTION

Side = Literal["LONG", "SHORT"]


@dataclass(frozen=True)
class TradeRecord:
    """Single closed trade decomposed into gross PnL, funding, slippage, and net PnL (in R)."""

    side: Side
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    gross_r: float
    funding_r: float
    slippage_r: float
    net_r: float
    entry_price: float | None = None
    sl_distance_pct: float | None = None

    def __post_init__(self) -> None:
        if self.side not in ("LONG", "SHORT"):
            raise ValueError(f"side must be 'LONG' or 'SHORT', got {self.side!r}")
        if self.exit_time < self.entry_time:
            raise ValueError(
                f"exit_time ({self.exit_time}) must be >= entry_time ({self.entry_time})"
            )
        expected_net = self.gross_r + self.funding_r + self.slippage_r
        if not math.isclose(self.net_r, expected_net, rel_tol=1e-9, abs_tol=1e-9):
            raise ValueError(
                f"TradeRecord net_r ({self.net_r}) != gross_r + funding_r + slippage_r "
                f"({expected_net})"
            )


@dataclass(frozen=True)
class DiagnosticReport:
    """All 8 mandatory diagnostic metrics required for every simulation run."""

    gross_r: float
    gross_pct: float
    funding_r: float
    slippage_r: float
    net_r: float
    net_pct: float
    long_trades: int
    short_trades: int
    exposure_pct: float
    risk_per_trade_pct: float


def build_diagnostic_report(
    trades: Sequence[TradeRecord],
    *,
    total_hours: float,
    risk_per_trade_pct: float,
) -> DiagnosticReport:
    """Aggregate closed trades into the 8-metric diagnostic report."""
    if total_hours <= 0:
        raise ValueError(f"total_hours must be > 0, got {total_hours}")
    if not (0.0 < risk_per_trade_pct <= HARD_MAX_RISK_FRACTION):
        raise ValueError(
            f"risk_per_trade_pct must be in (0, {HARD_MAX_RISK_FRACTION}], "
            f"got {risk_per_trade_pct}"
        )

    gross_r = float(sum(t.gross_r for t in trades))
    funding_r = float(sum(t.funding_r for t in trades))
    slippage_r = float(sum(t.slippage_r for t in trades))
    net_r = float(sum(t.net_r for t in trades))

    long_trades = sum(1 for t in trades if t.side == "LONG")
    short_trades = sum(1 for t in trades if t.side == "SHORT")

    held_hours = sum(
        (t.exit_time - t.entry_time).total_seconds() / 3600.0 for t in trades
    )
    exposure_pct = min(100.0, (held_hours / total_hours) * 100.0)

    # Convert R-multiples to percent of capital using the configured 1R risk fraction.
    risk_pct_points = risk_per_trade_pct * 100.0
    return DiagnosticReport(
        gross_r=round(gross_r, 4),
        gross_pct=round(gross_r * risk_pct_points, 4),
        funding_r=round(funding_r, 4),
        slippage_r=round(slippage_r, 4),
        net_r=round(net_r, 4),
        net_pct=round(net_r * risk_pct_points, 4),
        long_trades=long_trades,
        short_trades=short_trades,
        exposure_pct=round(exposure_pct, 2),
        risk_per_trade_pct=round(risk_pct_points, 4),
    )


@dataclass(frozen=True)
class ConsistencyReport:
    """Trade consistency, profit concentration, and tail-risk metrics (R0)."""

    trades: int
    win_rate_pct: float
    avg_win_r: float
    avg_loss_r: float
    payoff_ratio: float
    top25_share_pct: float
    years_positive: int
    total_years: int
    max_single_year_share_pct: float
    year_r: dict[int, float]
    max_consec_losses: int
    worst_single_loss_r: float


def compute_consistency_metrics(trades: Sequence[TradeRecord]) -> ConsistencyReport:
    """Compute win rate, payoff, annual/top-25 concentration, and tail loss metrics."""
    if not trades:
        return ConsistencyReport(
            trades=0,
            win_rate_pct=0.0,
            avg_win_r=0.0,
            avg_loss_r=0.0,
            payoff_ratio=0.0,
            top25_share_pct=0.0,
            years_positive=0,
            total_years=0,
            max_single_year_share_pct=0.0,
            year_r={},
            max_consec_losses=0,
            worst_single_loss_r=0.0,
        )

    net_rs = [t.net_r for t in trades]
    wins = [r for r in net_rs if r > 0.0]
    losses = [r for r in net_rs if r < 0.0]

    win_rate_pct = len(wins) / len(net_rs) * 100.0
    avg_win_r = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss_r = (sum(losses) / len(losses)) if losses else 0.0
    payoff = (avg_win_r / abs(avg_loss_r)) if avg_loss_r < 0.0 else 0.0

    total_r = sum(net_rs)
    top25_sum = sum(sorted(net_rs, reverse=True)[:25])
    top25_share_pct = (top25_sum / total_r * 100.0) if total_r > 0.0 else 0.0

    by_year: dict[int, float] = {}
    for t in trades:
        yr = int(t.entry_time.year)
        by_year[yr] = by_year.get(yr, 0.0) + t.net_r
    year_r = {yr: round(val, 2) for yr, val in sorted(by_year.items())}
    years_positive = sum(1 for val in by_year.values() if val > 0.0)
    max_yr_share = (
        max(val / total_r * 100.0 for val in by_year.values())
        if total_r > 0.0 and by_year
        else 0.0
    )

    streak = max_streak = 0
    for r in net_rs:
        if r < 0.0:
            streak += 1
            if streak > max_streak:
                max_streak = streak
        else:
            streak = 0

    return ConsistencyReport(
        trades=len(net_rs),
        win_rate_pct=round(win_rate_pct, 2),
        avg_win_r=round(avg_win_r, 4),
        avg_loss_r=round(avg_loss_r, 4),
        payoff_ratio=round(payoff, 3),
        top25_share_pct=round(top25_share_pct, 2),
        years_positive=years_positive,
        total_years=len(by_year),
        max_single_year_share_pct=round(max_yr_share, 2),
        year_r=year_r,
        max_consec_losses=max_streak,
        worst_single_loss_r=round(min(net_rs), 4),
    )


def format_consistency_report(report: ConsistencyReport) -> str:
    """Format consistency and tail-risk metrics cleanly for console output."""
    return "\n".join(
        [
            "=== CONSISTENCY & TAIL REPORT (R0) ===",
            f"Win Rate          : {report.win_rate_pct:.2f}% ({report.trades} trades)",
            f"Avg Win / Loss    : {report.avg_win_r:+.4f}R / {report.avg_loss_r:+.4f}R "
            f"(payoff={report.payoff_ratio:.2f}x)",
            f"Top-25 Share      : {report.top25_share_pct:.2f}%",
            f"Years Positive    : {report.years_positive}/{report.total_years} "
            f"(max year={report.max_single_year_share_pct:.2f}%)",
            f"Year Breakdown (R): {report.year_r}",
            f"Max Consec Losses : {report.max_consec_losses}",
            f"Worst Single Loss : {report.worst_single_loss_r:+.4f}R",
        ]
    )


def format_diagnostic_report(report: DiagnosticReport) -> str:
    """Format all 8 mandatory diagnostic metrics for console/log output."""
    return "\n".join(
        [
            "=== BACKTEST DIAGNOSTIC REPORT ===",
            f"1. Gross Result   : {report.gross_r:+.4f}R ({report.gross_pct:+.4f}%)",
            f"2. Funding Cost   : {report.funding_r:+.4f}R",
            f"3. Slippage Cost  : {report.slippage_r:+.4f}R",
            f"4. Net Result     : {report.net_r:+.4f}R ({report.net_pct:+.4f}%)",
            f"5. LONG Trades    : {report.long_trades}",
            f"6. SHORT Trades   : {report.short_trades}",
            f"7. Exposure       : {report.exposure_pct:.2f}%",
            f"8. 1R Risk/Capital: {report.risk_per_trade_pct:.4f}%",
        ]
    )
