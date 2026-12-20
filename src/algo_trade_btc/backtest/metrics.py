"""Separated 8-metric diagnostic reporting for backtest simulations (todo 3.4)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import pandas as pd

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
    if not (0.0 < risk_per_trade_pct <= 0.01):
        raise ValueError(
            f"risk_per_trade_pct must be in (0, 0.01], got {risk_per_trade_pct}"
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
