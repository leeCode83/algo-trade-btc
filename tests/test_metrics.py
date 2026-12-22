"""Offline unit tests for 8-metric diagnostic backtest reporting (todo 3.4)."""

import pandas as pd
import pytest

from algo_trade_btc.backtest.metrics import (
    TradeRecord,
    build_diagnostic_report,
    compute_consistency_metrics,
    format_consistency_report,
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
    report = build_diagnostic_report([], total_hours=100.0, risk_per_trade_pct=0.03)
    assert report.gross_r == 0.0
    assert report.net_r == 0.0
    assert report.long_trades == 0
    assert report.short_trades == 0
    assert report.exposure_pct == 0.0
    assert report.risk_per_trade_pct == pytest.approx(3.0)


def test_build_diagnostic_report_rejects_risk_above_3_pct() -> None:
    with pytest.raises(ValueError, match="risk_per_trade_pct"):
        build_diagnostic_report([], total_hours=100.0, risk_per_trade_pct=0.031)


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


def test_compute_consistency_metrics_captures_winrate_concentration_and_tail() -> None:
    t2022_a = pd.Timestamp("2022-03-01", tz="UTC")
    t2022_b = pd.Timestamp("2022-04-01", tz="UTC")
    t2023_a = pd.Timestamp("2023-02-01", tz="UTC")
    trades = [
        TradeRecord("LONG", t2022_a, t2022_a + pd.Timedelta(hours=2), 1.0, 0.0, 0.0, 1.0),
        TradeRecord("LONG", t2022_b, t2022_b + pd.Timedelta(hours=2), -1.0, 0.0, 0.0, -1.0),
        TradeRecord("SHORT", t2023_a, t2023_a + pd.Timedelta(hours=2), -1.2, 0.0, 0.0, -1.2),
        TradeRecord(
            "LONG",
            t2023_a + pd.Timedelta(days=1),
            t2023_a + pd.Timedelta(days=1, hours=2),
            3.2,
            0.0,
            0.0,
            3.2,
        ),
    ]
    c = compute_consistency_metrics(trades)
    assert c.trades == 4
    assert c.win_rate_pct == pytest.approx(50.0)
    assert c.avg_win_r == pytest.approx(2.1)
    assert c.avg_loss_r == pytest.approx(-1.1)
    assert c.years_positive == 1
    assert c.total_years == 2
    assert c.max_consec_losses == 2
    assert c.worst_single_loss_r == pytest.approx(-1.2)
    assert "Win Rate" in format_consistency_report(c)
