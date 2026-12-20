"""Sample adequacy, direction balance check, and persistent experiment logging (todo 6.1)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.metrics import TradeRecord, format_diagnostic_report
from algo_trade_btc.backtest.runner import run_deterministic_simulation
from algo_trade_btc.data.splits import DEFAULT_SPLITS_PATH, load_split_config

DEFAULT_PROCESSED_DIR = Path("data/processed")
DEFAULT_EXPERIMENT_LOG = Path("experiments/log.jsonl")


@dataclass(frozen=True)
class SampleAdequacyReport:
    """Quantitative sample size and directional balance criteria for todo 6.1."""

    total_trades: int
    long_trades: int
    long_pct: float
    short_trades: int
    short_pct: float
    trades_2022: int
    passed: bool


def load_research_4h_dataset(
    processed_dir: Path = DEFAULT_PROCESSED_DIR,
    splits_path: Path = DEFAULT_SPLITS_PATH,
) -> tuple[pd.DataFrame, pd.Series, int]:
    """Load 4H OHLCV and aligned 4H funding strictly inside the 80% Research split.

    Never reads or exposes Holdout rows past ``outer.research_end``.
    """
    split_cfg = load_split_config(splits_path)
    research_end = pd.Timestamp(split_cfg["outer"]["research_end"])
    warmup_bars = int(split_cfg["warmup"]["warmup_bars_4h"])

    df_4h = pd.read_parquet(processed_dir / "btcusdt_perp_4h.parquet")
    df_4h = df_4h.loc[df_4h["timestamp"] <= research_end].sort_values("timestamp").reset_index(
        drop=True
    )

    funding_1h = pd.read_parquet(processed_dir / "btcusdt_perp_funding_1h.parquet")
    funding_1h = funding_1h.loc[funding_1h["timestamp"] <= research_end]
    funding_4h_series = (
        funding_1h.set_index("timestamp")["funding_rate_1h"]
        .resample("4h")
        .sum()
        .reindex(pd.DatetimeIndex(df_4h["timestamp"]))
        .fillna(0.0)
    )
    funding_4h = pd.Series(funding_4h_series.to_numpy(dtype="float64"), index=df_4h.index)
    return df_4h, funding_4h, warmup_bars


def evaluate_sample_adequacy(
    trades: Sequence[TradeRecord],
    *,
    min_total: int = 150,
    min_long_pct: float = 30.0,
    min_short_pct: float = 20.0,
    min_2022_trades: int = 20,
) -> SampleAdequacyReport:
    """Check sample count, Long/Short balance, and 2022 bear-market coverage."""
    total = len(trades)
    long_trades = sum(1 for t in trades if t.side == "LONG")
    short_trades = sum(1 for t in trades if t.side == "SHORT")
    trades_2022 = sum(1 for t in trades if t.entry_time.year == 2022)

    long_pct = (long_trades / total * 100.0) if total > 0 else 0.0
    short_pct = (short_trades / total * 100.0) if total > 0 else 0.0

    passed = (
        total >= min_total
        and long_pct >= min_long_pct
        and short_pct >= min_short_pct
        and trades_2022 >= min_2022_trades
    )

    return SampleAdequacyReport(
        total_trades=total,
        long_trades=long_trades,
        long_pct=round(long_pct, 2),
        short_trades=short_trades,
        short_pct=round(short_pct, 2),
        trades_2022=trades_2022,
        passed=passed,
    )


def append_experiment_log(
    entry: dict[str, Any],
    log_path: Path = DEFAULT_EXPERIMENT_LOG,
) -> None:
    """Append one auditable trial JSON record to ``experiments/log.jsonl``."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def _next_trial_id(log_path: Path) -> str:
    if not log_path.exists():
        return "trial-001"
    lines = [line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return f"trial-{len(lines) + 1:03d}"


def main() -> None:
    """Run baseline simulation on the locked 80% Research split and log metrics."""
    df_4h, funding_4h, warmup_bars = load_research_4h_dataset()
    cost_model = load_cost_model()
    trades, diag = run_deterministic_simulation(
        df_4h,
        funding_4h,
        cost_model=cost_model,
        warmup_bars=warmup_bars,
    )
    sample = evaluate_sample_adequacy(trades)

    trial_id = _next_trial_id(DEFAULT_EXPERIMENT_LOG)
    log_entry = {
        "trial_id": trial_id,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "split": "outer_research_80pct",
        "research_end": df_4h["timestamp"].max().isoformat(),
        "holdout_access_count": 0,
        "params": asdict(cost_model),
        "diagnostics": asdict(diag),
        "sample_adequacy": asdict(sample),
    }
    append_experiment_log(log_entry)

    print(f"Trial ID: {trial_id}")
    print(
        f"Data range: {df_4h['timestamp'].min().isoformat()} -> "
        f"{df_4h['timestamp'].max().isoformat()} (rows={len(df_4h)}, warmup={warmup_bars})"
    )
    print(format_diagnostic_report(diag))
    print("=== SAMPLE ADEQUACY (TODO 6.1) ===")
    print(
        f"status={'PASS' if sample.passed else 'FAIL'} total={sample.total_trades} "
        f"LONG={sample.long_trades} ({sample.long_pct:.2f}%) "
        f"SHORT={sample.short_trades} ({sample.short_pct:.2f}%) "
        f"trades_2022={sample.trades_2022}"
    )
    print(f"Logged to: {DEFAULT_EXPERIMENT_LOG}")


if __name__ == "__main__":
    main()
