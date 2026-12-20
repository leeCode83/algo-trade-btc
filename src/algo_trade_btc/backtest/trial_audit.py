"""Experiment log trial-count (N) and holdout-isolation audit for todo 6.6."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from algo_trade_btc.backtest.sample_check import DEFAULT_EXPERIMENT_LOG


def audit_experiment_log(
    log_path: Path = DEFAULT_EXPERIMENT_LOG,
    *,
    max_trials: int = 50,
) -> dict[str, Any]:
    """Audit ``experiments/log.jsonl`` for explicit trial count N <= max_trials and 0 Holdout."""
    if not log_path.exists():
        raise FileNotFoundError(f"Experiment log not found: {log_path}")

    lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    entries: list[dict[str, Any]] = []
    for idx, line in enumerate(lines, start=1):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON at line {idx} of {log_path}: {exc}") from exc
        entries.append(obj)

    trial_count = len(entries)
    expected_ids = [f"trial-{i:03d}" for i in range(1, trial_count + 1)]
    actual_ids = [str(e.get("trial_id", "")) for e in entries]

    sequential_ids_ok = trial_count > 0 and actual_ids == expected_ids
    timestamps_ok = all(bool(e.get("timestamp_utc")) for e in entries)
    holdout_zero_ok = all(e.get("holdout_access_count") == 0 for e in entries)
    within_budget_ok = 0 < trial_count <= max_trials

    return {
        "log_path": str(log_path),
        "trial_count_N": trial_count,
        "max_trials": max_trials,
        "sequential_ids_ok": sequential_ids_ok,
        "timestamps_ok": timestamps_ok,
        "holdout_zero_ok": holdout_zero_ok,
        "within_budget_ok": within_budget_ok,
        "passed": sequential_ids_ok and timestamps_ok and holdout_zero_ok and within_budget_ok,
        "trials": [
            {
                "trial_id": str(e.get("trial_id", "")),
                "split": str(e.get("split", "")),
                "holdout_access_count": e.get("holdout_access_count"),
            }
            for e in entries
        ],
    }


def main() -> None:
    """Run todo 6.6 audit on experiments/log.jsonl and print explicit trial count N."""
    report = audit_experiment_log()
    print("=== TODO 6.6: TRIAL COUNT AUDIT ===")
    print(f"Status          : {'PASS' if report['passed'] else 'FAIL'}")
    print(f"Explicit N      : {report['trial_count_N']} (limit <= {report['max_trials']})")
    print(f"Sequential IDs  : {report['sequential_ids_ok']}")
    print(f"Timestamps OK   : {report['timestamps_ok']}")
    print(f"Holdout == 0    : {report['holdout_zero_ok']}")
    print("--- Logged Trials ---")
    for t in report["trials"]:
        print(
            f"  {t['trial_id']:9s} | holdout={t['holdout_access_count']} | split={t['split']}"
        )


if __name__ == "__main__":
    main()
