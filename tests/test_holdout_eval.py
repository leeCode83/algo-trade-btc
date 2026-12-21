"""Offline unit tests for todo 6.7 one-shot blind Holdout lock and gate."""

import json
from pathlib import Path

import pytest

from algo_trade_btc.backtest.holdout_eval import (
    count_logged_holdout_accesses,
    evaluate_holdout_gate,
    run_blind_holdout_once,
)


def test_evaluate_holdout_gate_enforces_all_4_targets() -> None:
    good = {
        "sharpe_ratio": 0.95,
        "profit_factor": 1.25,
        "expectancy_r": 0.10,
        "max_drawdown_pct": 12.0,
    }
    assert evaluate_holdout_gate(good, win_rate_pct=52.0)["passed"] is True

    for key, bad_val in [
        ("sharpe_ratio", 0.79),
        ("profit_factor", 1.19),
        ("expectancy_r", 0.0),
        ("max_drawdown_pct", 30.1),
    ]:
        bad = dict(good)
        bad[key] = bad_val
        assert evaluate_holdout_gate(bad, win_rate_pct=52.0)["passed"] is False

    assert evaluate_holdout_gate(good, win_rate_pct=49.9)["passed"] is False


def test_run_blind_holdout_once_refuses_when_limit_reached(tmp_path: Path) -> None:
    log_file = tmp_path / "log.jsonl"
    rows = [
        json.dumps({"trial_id": f"trial-{i:03d}", "holdout_access_count": 1})
        for i in range(1, 5)
    ]
    log_file.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert count_logged_holdout_accesses(log_file) == 4
    with pytest.raises(RuntimeError, match="strictly forbidden"):
        run_blind_holdout_once(log_path=log_file, max_total_looks=4)
