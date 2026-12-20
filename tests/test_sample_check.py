"""Offline unit tests for sample adequacy check and experiment logging (todo 6.1)."""

import json
from pathlib import Path

import pandas as pd

from algo_trade_btc.backtest.metrics import TradeRecord
from algo_trade_btc.backtest.sample_check import (
    append_experiment_log,
    evaluate_sample_adequacy,
)


def _trade(side: str, year: int, day_offset: int) -> TradeRecord:
    entry = pd.Timestamp(f"{year}-01-01", tz="UTC") + pd.Timedelta(days=day_offset)
    exit_ts = entry + pd.Timedelta(hours=8)
    return TradeRecord(side, entry, exit_ts, 1.0, 0.0, -0.1, 0.9)  # type: ignore[arg-type]


def test_sample_adequacy_passes_balanced_sample() -> None:
    trades = [_trade("LONG", 2022, i % 300) for i in range(90)] + [
        _trade("SHORT", 2023, i % 300) for i in range(60)
    ]
    res = evaluate_sample_adequacy(trades)
    assert res.passed is True
    assert res.total_trades == 150
    assert res.long_pct == 60.0
    assert res.short_pct == 40.0
    assert res.trades_2022 == 90


def test_sample_adequacy_fails_low_total_or_imbalanced_or_missing_2022() -> None:
    too_few = [_trade("LONG", 2022, i) for i in range(30)] + [
        _trade("SHORT", 2022, i) for i in range(30)
    ]
    assert evaluate_sample_adequacy(too_few).passed is False

    no_short = [_trade("LONG", 2022, i % 300) for i in range(150)]
    assert evaluate_sample_adequacy(no_short).passed is False

    no_2022 = [_trade("LONG", 2023, i % 300) for i in range(100)] + [
        _trade("SHORT", 2024, i % 300) for i in range(50)
    ]
    assert evaluate_sample_adequacy(no_2022).passed is False


def test_append_experiment_log_preserves_prior_entries(tmp_path: Path) -> None:
    log_path = tmp_path / "log.jsonl"
    append_experiment_log({"trial_id": "trial-001", "net_r": 1.2}, log_path)
    append_experiment_log({"trial_id": "trial-002", "net_r": 2.5}, log_path)

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["trial_id"] == "trial-001"
    assert json.loads(lines[1])["trial_id"] == "trial-002"
