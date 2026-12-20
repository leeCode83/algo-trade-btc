"""Offline unit tests for 8-metric diagnostic backtest reporting (todo 3.4)."""

import pandas as pd
import pytest

from algo_trade_btc.backtest.metrics import (
    TradeRecord,
    build_diagnostic_report,
    format_diagnostic_report,
)


def _ts(hour: int) -> pd.Timestamp:
    return pd.Timestamp("2022-01-01", tz="UTC") + pd.Timedelta(hours=hour)


def test_build_diagnostic_report_computes_all_8_metrics() -> None:
    trades = [
        TradeRecord("LONG", _ts(0), _ts(10), 2.0, -0.2, -0.1, 1.7),
        TradeRecord("SHORT", _ts(20), _ts(30), 1.0, 0.05, -0.1, 0.95),
        TradeRecord("LONG", _ts(40), _ts(50), -1.0, -0.05, -0.1, -1.15),
    ]
    report = build_diagnostic_report(trades, total_hours=100.0, risk_per_trade_pct=0.005)

    assert report.gross_r == pytest.approx(2.0)
    assert report.gross_pct == pytest.approx(1.0)
    assert report.funding_r == pytest.approx(-0.2)
    assert report.slippage_r == pytest.approx(-0.3)
    assert report.net_r == pytest.approx(1.5)
    assert report.net_pct == pytest.approx(0.75)
    assert report.long_trades == 2
    assert report.short_trades == 1
    assert report.exposure_pct == pytest.approx(30.0)
    assert report.risk_per_trade_pct == pytest.approx(0.5)


def test_build_diagnostic_report_handles_zero_trades() -> None:
    report = build_diagnostic_report([], total_hours=100.0, risk_per_trade_pct=0.01)
    assert report.gross_r == 0.0
    assert report.net_r == 0.0
    assert report.long_trades == 0
    assert report.short_trades == 0
    assert report.exposure_pct == 0.0
    assert report.risk_per_trade_pct == pytest.approx(1.0)


def test_format_diagnostic_report_contains_all_8_lines() -> None:
    trades = [TradeRecord("LONG", _ts(0), _ts(5), 2.0, -0.1, -0.1, 1.8)]
    report = build_diagnostic_report(trades, total_hours=50.0, risk_per_trade_pct=0.005)
    text = format_diagnostic_report(report)

    for label in (
        "1. Gross Result",
        "2. Funding Cost",
        "3. Slippage Cost",
        "4. Net Result",
        "5. LONG Trades",
        "6. SHORT Trades",
        "7. Exposure",
        "8. 1R Risk/Capital",
    ):
        assert label in text


def test_trade_record_rejects_inconsistent_net_r() -> None:
    with pytest.raises(ValueError, match="net_r"):
        TradeRecord("LONG", _ts(0), _ts(2), 2.0, -0.1, -0.1, 2.0)
