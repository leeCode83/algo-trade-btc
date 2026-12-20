"""Offline unit tests for nested chronological data splits (todo 2.4)."""

import copy

import pandas as pd
import pytest

from algo_trade_btc.data.splits import (
    build_split_config,
    compute_outer_split,
    generate_purged_walk_forward_folds,
    load_split_config,
    validate_split_config,
)


def _make_4h_df() -> pd.DataFrame:
    ts = pd.date_range("2020-09-01", "2026-11-30 20:00", freq="4h", tz="UTC")
    return pd.DataFrame({"timestamp": ts})


def test_outer_split_chronological_80_20_no_overlap() -> None:
    start = pd.Timestamp("2020-09-26T00:00:00+00:00")
    end = pd.Timestamp("2026-11-30T20:00:00+00:00")
    outer = compute_outer_split(start, end, holdout_ratio=0.2)

    assert outer["shuffle"] is False
    assert outer["holdout_access_count"] == 0
    assert outer["research_ratio"] == 0.8
    assert outer["holdout_ratio"] == 0.2
    assert pd.Timestamp(outer["research_end"]) < pd.Timestamp(outer["holdout_start"])


def test_walk_forward_generates_at_least_8_purged_folds() -> None:
    start = pd.Timestamp("2020-09-26T00:00:00+00:00")
    end = pd.Timestamp("2025-09-05T00:00:00+00:00")
    folds = generate_purged_walk_forward_folds(start, end)

    assert len(folds) >= 8
    for fold in folds:
        gap = pd.Timestamp(fold["val_start"]) - pd.Timestamp(fold["train_end"])
        assert gap >= pd.Timedelta(hours=24)


def test_walk_forward_never_touches_holdout() -> None:
    cfg = build_split_config(_make_4h_df(), warmup_bars_4h=150)
    holdout_start = pd.Timestamp(cfg["outer"]["holdout_start"])
    for fold in cfg["inner_walk_forward"]["folds"]:
        assert pd.Timestamp(fold["val_end"]) < holdout_start


def test_rejects_short_purge_gap() -> None:
    start = pd.Timestamp("2020-09-26T00:00:00+00:00")
    end = pd.Timestamp("2025-09-05T00:00:00+00:00")
    with pytest.raises(ValueError, match="purge_gap_hours"):
        generate_purged_walk_forward_folds(start, end, purge_gap_hours=12)


def test_rejects_shuffled_or_unlocked_holdout() -> None:
    cfg = build_split_config(_make_4h_df(), warmup_bars_4h=150)

    shuffled = copy.deepcopy(cfg)
    shuffled["outer"]["shuffle"] = True
    with pytest.raises(ValueError, match="shuffle"):
        validate_split_config(shuffled)

    unlocked = copy.deepcopy(cfg)
    unlocked["outer"]["holdout_access_count"] = 1
    with pytest.raises(ValueError, match="holdout_access_count"):
        validate_split_config(unlocked)


def test_saved_splits_yaml_passes_validation() -> None:
    cfg = load_split_config()
    assert cfg["outer"]["shuffle"] is False
    assert cfg["outer"]["holdout_access_count"] == 0
    assert cfg["inner_walk_forward"]["fold_count"] >= 8
