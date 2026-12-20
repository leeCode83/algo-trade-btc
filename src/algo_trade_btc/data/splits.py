"""Nested chronological data split builder and holdout guard (todo 2.4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import yaml

from algo_trade_btc.data.warmup import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_PROCESSED_DIR,
    compute_warmup_end_timestamp,
    load_warmup_bars_4h,
)

DEFAULT_SPLITS_PATH = Path("config/splits.yaml")
MIN_PURGE_GAP_HOURS = 24
MIN_WALK_FORWARD_FOLDS = 8


def compute_outer_split(
    tradable_start: pd.Timestamp,
    data_end: pd.Timestamp,
    *,
    holdout_ratio: float = 0.2,
) -> dict[str, Any]:
    """Split ``[tradable_start, data_end]`` chronologically into Research and Holdout."""
    if not (0.0 < holdout_ratio < 0.5):
        raise ValueError(f"holdout_ratio must be in (0, 0.5), got {holdout_ratio}")
    if tradable_start >= data_end:
        raise ValueError(
            f"tradable_start ({tradable_start}) must be before data_end ({data_end})"
        )

    total_span = data_end - tradable_start
    research_end = (tradable_start + total_span * (1.0 - holdout_ratio)).floor("4h")
    holdout_start = research_end + pd.Timedelta(hours=4)

    return {
        "research_ratio": round(1.0 - holdout_ratio, 4),
        "holdout_ratio": round(holdout_ratio, 4),
        "shuffle": False,
        "holdout_access_count": 0,
        "research_start": tradable_start.isoformat(),
        "research_end": research_end.isoformat(),
        "holdout_start": holdout_start.isoformat(),
        "holdout_end": data_end.isoformat(),
    }


def generate_purged_walk_forward_folds(
    research_start: pd.Timestamp,
    research_end: pd.Timestamp,
    *,
    train_months: int = 12,
    val_months: int = 3,
    step_months: int = 3,
    purge_gap_hours: int = MIN_PURGE_GAP_HOURS,
) -> list[dict[str, Any]]:
    """Generate strictly chronological rolling walk-forward folds with a purge gap."""
    if purge_gap_hours < MIN_PURGE_GAP_HOURS:
        raise ValueError(
            f"purge_gap_hours must be >= {MIN_PURGE_GAP_HOURS}, got {purge_gap_hours}"
        )
    if train_months < 1 or val_months < 1 or step_months < 1:
        raise ValueError("train_months, val_months, and step_months must be >= 1")

    purge_delta = pd.Timedelta(hours=purge_gap_hours)
    folds: list[dict[str, Any]] = []
    fold_id = 1
    train_start = research_start

    while True:
        train_end = train_start + pd.DateOffset(months=train_months)
        val_start = train_end + purge_delta
        val_end = val_start + pd.DateOffset(months=val_months)
        if val_end > research_end:
            break

        folds.append(
            {
                "fold_id": fold_id,
                "train_start": train_start.isoformat(),
                "train_end": train_end.isoformat(),
                "purge_start": train_end.isoformat(),
                "purge_end": val_start.isoformat(),
                "val_start": val_start.isoformat(),
                "val_end": val_end.isoformat(),
            }
        )
        fold_id += 1
        train_start = train_start + pd.DateOffset(months=step_months)

    if len(folds) < MIN_WALK_FORWARD_FOLDS:
        raise ValueError(
            f"Walk-forward produced only {len(folds)} folds; need >= {MIN_WALK_FORWARD_FOLDS}"
        )
    return folds


def validate_split_config(cfg: dict[str, Any]) -> None:
    """Enforce non-shuffled chronological split, locked holdout, and purge gap rules."""
    outer = cfg.get("outer") or {}
    inner = cfg.get("inner_walk_forward") or {}
    folds = inner.get("folds") or []

    if outer.get("shuffle") is not False:
        raise ValueError("outer.shuffle must be False (random/shuffled split is forbidden)")
    if outer.get("holdout_access_count") != 0:
        raise ValueError(
            f"Holdout lock violated: holdout_access_count={outer.get('holdout_access_count')} != 0"
        )

    research_end = pd.Timestamp(outer["research_end"])
    holdout_start = pd.Timestamp(outer["holdout_start"])
    if research_end >= holdout_start:
        raise ValueError(
            f"Outer split overlap: research_end ({research_end}) >= holdout_start ({holdout_start})"
        )

    if len(folds) < MIN_WALK_FORWARD_FOLDS:
        raise ValueError(f"Expected >= {MIN_WALK_FORWARD_FOLDS} folds, got {len(folds)}")

    purge_hours = int(inner.get("purge_gap_hours", 0))
    if purge_hours < MIN_PURGE_GAP_HOURS:
        raise ValueError(f"purge_gap_hours must be >= {MIN_PURGE_GAP_HOURS}, got {purge_hours}")

    min_gap = pd.Timedelta(hours=purge_hours)
    for fold in folds:
        t_start = pd.Timestamp(fold["train_start"])
        t_end = pd.Timestamp(fold["train_end"])
        v_start = pd.Timestamp(fold["val_start"])
        v_end = pd.Timestamp(fold["val_end"])
        if not (t_start < t_end < v_start < v_end):
            raise ValueError(f"Non-chronological timestamps in fold {fold['fold_id']}")
        if v_start - t_end < min_gap:
            raise ValueError(
                f"Fold {fold['fold_id']} purge gap {v_start - t_end} < required {min_gap}"
            )
        if v_end > research_end:
            raise ValueError(
                f"Fold {fold['fold_id']} val_end ({v_end}) leaks past research_end ({research_end})"
            )


def load_split_config(path: Path = DEFAULT_SPLITS_PATH) -> dict[str, Any]:
    """Load and validate a locked split configuration YAML file."""
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    validate_split_config(cfg)
    return cfg


def build_split_config(
    df_4h: pd.DataFrame,
    *,
    warmup_bars_4h: int,
    holdout_ratio: float = 0.2,
    train_months: int = 12,
    val_months: int = 3,
    step_months: int = 3,
    purge_gap_hours: int = MIN_PURGE_GAP_HOURS,
) -> dict[str, Any]:
    """Build and validate a complete nested split dict from the 4H dataset."""
    warmup_end = compute_warmup_end_timestamp(df_4h, warmup_bars_4h)
    data_end = pd.Timestamp(df_4h["timestamp"].max())

    outer = compute_outer_split(warmup_end, data_end, holdout_ratio=holdout_ratio)
    folds = generate_purged_walk_forward_folds(
        pd.Timestamp(outer["research_start"]),
        pd.Timestamp(outer["research_end"]),
        train_months=train_months,
        val_months=val_months,
        step_months=step_months,
        purge_gap_hours=purge_gap_hours,
    )

    cfg = {
        "warmup": {
            "warmup_bars_4h": warmup_bars_4h,
            "data_start": pd.Timestamp(df_4h["timestamp"].min()).isoformat(),
            "warmup_end": warmup_end.isoformat(),
        },
        "outer": outer,
        "inner_walk_forward": {
            "train_months": train_months,
            "val_months": val_months,
            "step_months": step_months,
            "purge_gap_hours": purge_gap_hours,
            "fold_count": len(folds),
            "folds": folds,
        },
    }
    validate_split_config(cfg)
    return cfg


def main() -> None:
    """Generate, validate, and persist ``config/splits.yaml`` from local 4H data."""
    warmup_bars_4h = load_warmup_bars_4h(DEFAULT_CONFIG_PATH)
    df_4h = pd.read_parquet(DEFAULT_PROCESSED_DIR / "btcusdt_perp_4h.parquet")
    cfg = build_split_config(df_4h, warmup_bars_4h=warmup_bars_4h)

    DEFAULT_SPLITS_PATH.parent.mkdir(parents=True, exist_ok=True)
    DEFAULT_SPLITS_PATH.write_text(
        yaml.safe_dump(cfg, sort_keys=False),
        encoding="utf-8",
    )

    outer = cfg["outer"]
    inner = cfg["inner_walk_forward"]
    print(f"Saved locked splits to: {DEFAULT_SPLITS_PATH}")
    print(
        f"Outer Research (80%): {outer['research_start']} -> {outer['research_end']}"
    )
    print(
        f"Outer Holdout  (20%): {outer['holdout_start']} -> {outer['holdout_end']} "
        f"(access_count={outer['holdout_access_count']}, shuffle={outer['shuffle']})"
    )
    print(
        f"Inner Walk-Forward: {inner['fold_count']} folds "
        f"(train={inner['train_months']}m, purge={inner['purge_gap_hours']}h, "
        f"val={inner['val_months']}m, step={inner['step_months']}m)"
    )


if __name__ == "__main__":
    main()
