"""Offline unit tests for todo 6.6 experiment log trial-count audit."""

import json
from pathlib import Path

from algo_trade_btc.backtest.trial_audit import audit_experiment_log


def _write_log(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def test_audit_experiment_log_passes_clean_sequential_log(tmp_path: Path) -> None:
    log_file = tmp_path / "log.jsonl"
    rows = [
        {
            "trial_id": f"trial-{i:03d}",
            "timestamp_utc": "2026-12-20T00:00:00+00:00",
            "split": "research",
            "holdout_access_count": 0,
        }
        for i in range(1, 4)
    ]
    _write_log(log_file, rows)
    res = audit_experiment_log(log_file, max_trials=50)
    assert res["trial_count_N"] == 3
    assert res["passed"] is True


def test_audit_experiment_log_fails_on_gap_holdout_or_over_budget(tmp_path: Path) -> None:
    log_file = tmp_path / "log.jsonl"
    # Gap in trial IDs
    _write_log(
        log_file,
        [
            {"trial_id": "trial-001", "timestamp_utc": "t", "holdout_access_count": 0},
            {"trial_id": "trial-003", "timestamp_utc": "t", "holdout_access_count": 0},
        ],
    )
    assert audit_experiment_log(log_file)["passed"] is False

    # Non-zero holdout access
    _write_log(
        log_file,
        [{"trial_id": "trial-001", "timestamp_utc": "t", "holdout_access_count": 1}],
    )
    assert audit_experiment_log(log_file)["passed"] is False

    # Exceeds max_trials budget
    _write_log(
        log_file,
        [
            {"trial_id": f"trial-{i:03d}", "timestamp_utc": "t", "holdout_access_count": 0}
            for i in range(1, 52)
        ],
    )
    assert audit_experiment_log(log_file, max_trials=50)["passed"] is False
