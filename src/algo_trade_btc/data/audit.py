"""Automated data quality audit for processed BTC perpetual Parquet datasets."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

DEFAULT_PROCESSED_DIR = Path("data/processed")
DEFAULT_REPORT_PATH = DEFAULT_PROCESSED_DIR / "audit_report.json"
MAX_GAP_PCT = 0.1

DATASET_SPECS: tuple[tuple[str, str, bool], ...] = (
    ("btcusdt_perp_15m.parquet", "15min", True),
    ("btcusdt_perp_1h.parquet", "1h", True),
    ("btcusdt_perp_4h.parquet", "4h", True),
    ("btcusdt_perp_funding_1h.parquet", "1h", False),
    ("btcusdt_perp_open_interest_5m.parquet", "5min", False),
    ("btcusdt_perp_open_interest_1h.parquet", "1h", False),
)


@dataclass(frozen=True)
class AuditResult:
    """Quantitative quality audit metrics for a single dataset."""

    file_name: str
    rows: int
    duplicate_timestamps: int
    nan_or_inf_rows: int
    invalid_hl_bars: int
    is_utc: bool
    expected_bars: int
    missing_bars: int
    missing_pct: float
    gaps: list[dict[str, Any]]
    passed: bool


def _is_utc_series(series: pd.Series) -> bool:
    tz = getattr(series.dt, "tz", None)
    return tz is not None and str(tz) == "UTC"


def find_missing_gaps(
    timestamps: pd.Series,
    expected_freq: str,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Find and mark every contiguous missing-bar gap along a UTC grid."""
    if timestamps.empty or not _is_utc_series(timestamps):
        return (0, 0, [])

    unique_ts = pd.DatetimeIndex(timestamps.drop_duplicates().sort_values())
    expected_index = pd.date_range(
        start=unique_ts[0],
        end=unique_ts[-1],
        freq=expected_freq,
        tz="UTC",
    )
    missing = expected_index.difference(unique_ts)
    if missing.empty:
        return (len(expected_index), 0, [])

    step = pd.Timedelta(expected_freq)
    gaps: list[dict[str, Any]] = []
    gap_start = missing[0]
    gap_end = missing[0]
    gap_count = 1

    for ts in missing[1:]:
        if ts - gap_end == step:
            gap_end = ts
            gap_count += 1
        else:
            gaps.append(
                {
                    "start": gap_start.isoformat(),
                    "end": gap_end.isoformat(),
                    "missing_count": gap_count,
                }
            )
            gap_start = ts
            gap_end = ts
            gap_count = 1

    gaps.append(
        {
            "start": gap_start.isoformat(),
            "end": gap_end.isoformat(),
            "missing_count": gap_count,
        }
    )
    return (len(expected_index), len(missing), gaps)


def audit_dataframe(
    df: pd.DataFrame,
    *,
    name: str,
    expected_freq: str,
    is_ohlc: bool,
    max_gap_pct: float = MAX_GAP_PCT,
) -> AuditResult:
    """Validate one dataset against all quantitative criteria for todo 2.2."""
    if "timestamp" not in df.columns:
        raise ValueError(f"Dataset {name!r} is missing required 'timestamp' column")

    timestamps = df["timestamp"]
    is_utc = _is_utc_series(timestamps)
    duplicate_timestamps = int(timestamps.duplicated().sum())

    numeric_df = df.select_dtypes(include=[np.number])
    if numeric_df.empty:
        nan_or_inf_rows = int(df.isna().any(axis=1).sum())
    else:
        values = numeric_df.to_numpy(dtype="float64", na_value=np.nan)
        bad_numeric_mask = ~np.isfinite(values).all(axis=1)
        bad_other_mask = df.isna().any(axis=1).to_numpy()
        nan_or_inf_rows = int((bad_numeric_mask | bad_other_mask).sum())

    if is_ohlc:
        invalid_hl_bars = int((df["high"] < df["low"]).sum())
    else:
        invalid_hl_bars = 0

    expected_bars, missing_bars, gaps = find_missing_gaps(timestamps, expected_freq)
    missing_pct = (missing_bars / expected_bars * 100.0) if expected_bars > 0 else 0.0

    passed = (
        not df.empty
        and duplicate_timestamps == 0
        and nan_or_inf_rows == 0
        and invalid_hl_bars == 0
        and is_utc
        and missing_pct < max_gap_pct
    )

    return AuditResult(
        file_name=name,
        rows=len(df),
        duplicate_timestamps=duplicate_timestamps,
        nan_or_inf_rows=nan_or_inf_rows,
        invalid_hl_bars=invalid_hl_bars,
        is_utc=is_utc,
        expected_bars=expected_bars,
        missing_bars=missing_bars,
        missing_pct=round(missing_pct, 5),
        gaps=gaps,
        passed=passed,
    )


def audit_all_datasets(
    processed_dir: Path = DEFAULT_PROCESSED_DIR,
    report_path: Path = DEFAULT_REPORT_PATH,
    *,
    max_gap_pct: float = MAX_GAP_PCT,
) -> list[AuditResult]:
    """Audit all processed BTC perpetual Parquet datasets and write JSON report."""
    results: list[AuditResult] = []
    for file_name, freq, is_ohlc in DATASET_SPECS:
        path = processed_dir / file_name
        if not path.exists():
            raise FileNotFoundError(f"Expected dataset file not found: {path}")
        df = pd.read_parquet(path)
        results.append(
            audit_dataframe(
                df,
                name=file_name,
                expected_freq=freq,
                is_ohlc=is_ohlc,
                max_gap_pct=max_gap_pct,
            )
        )

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_payload = {
        "max_gap_pct": max_gap_pct,
        "all_passed": all(r.passed for r in results),
        "datasets": [asdict(r) for r in results],
    }
    report_path.write_text(json.dumps(report_payload, indent=2), encoding="utf-8")
    return results


def main() -> None:
    """Run automated data audit CLI and exit non-zero if any check fails."""
    results = audit_all_datasets()
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        print(
            f"[{status}] {r.file_name}: rows={r.rows} dup={r.duplicate_timestamps} "
            f"nan_inf={r.nan_or_inf_rows} hl_bad={r.invalid_hl_bars} utc={r.is_utc} "
            f"missing={r.missing_bars}/{r.expected_bars} ({r.missing_pct:.5f}%) "
            f"gaps_marked={len(r.gaps)}"
        )
    print(f"Report written to: {DEFAULT_REPORT_PATH}")
    if not all(r.passed for r in results):
        sys.exit(1)


if __name__ == "__main__":
    main()
