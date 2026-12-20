"""Offline unit tests for automated data quality audit (todo 2.2)."""

import numpy as np
import pandas as pd

from algo_trade_btc.data.audit import audit_dataframe


def _make_ohlc(periods: int = 10, *, tz: str | None = "UTC") -> pd.DataFrame:
    ts = pd.date_range("2022-01-01", periods=periods, freq="1h", tz=tz)
    return pd.DataFrame(
        {
            "timestamp": ts,
            "open": [100.0] * periods,
            "high": [105.0] * periods,
            "low": [95.0] * periods,
            "close": [102.0] * periods,
        }
    )


def test_clean_ohlc_passes_all_checks() -> None:
    res = audit_dataframe(_make_ohlc(), name="clean.parquet", expected_freq="1h", is_ohlc=True)
    assert res.passed is True
    assert res.duplicate_timestamps == 0
    assert res.nan_or_inf_rows == 0
    assert res.invalid_hl_bars == 0
    assert res.is_utc is True
    assert res.missing_bars == 0
    assert res.gaps == []


def test_detects_duplicate_timestamps() -> None:
    df = _make_ohlc(5)
    df = pd.concat([df, df.iloc[[2]]], ignore_index=True)
    res = audit_dataframe(df, name="dup.parquet", expected_freq="1h", is_ohlc=True)
    assert res.passed is False
    assert res.duplicate_timestamps == 1


def test_detects_nan_and_inf_rows() -> None:
    df = _make_ohlc(5)
    df.loc[1, "close"] = np.nan
    df.loc[3, "high"] = np.inf
    res = audit_dataframe(df, name="badnum.parquet", expected_freq="1h", is_ohlc=True)
    assert res.passed is False
    assert res.nan_or_inf_rows == 2


def test_detects_high_less_than_low() -> None:
    df = _make_ohlc(5)
    df.loc[2, "high"] = 90.0
    df.loc[2, "low"] = 95.0
    res = audit_dataframe(df, name="badhl.parquet", expected_freq="1h", is_ohlc=True)
    assert res.passed is False
    assert res.invalid_hl_bars == 1


def test_detects_non_utc_timezone() -> None:
    df = _make_ohlc(5, tz=None)
    res = audit_dataframe(df, name="noutc.parquet", expected_freq="1h", is_ohlc=True)
    assert res.passed is False
    assert res.is_utc is False


def test_detects_and_marks_missing_gaps_over_threshold() -> None:
    df = _make_ohlc(10).drop(index=[3, 4]).reset_index(drop=True)
    res = audit_dataframe(df, name="gaps.parquet", expected_freq="1h", is_ohlc=True)
    assert res.passed is False
    assert res.missing_bars == 2
    assert len(res.gaps) == 1
    assert res.gaps[0]["missing_count"] == 2
    assert res.gaps[0]["start"] == "2022-01-01T03:00:00+00:00"
    assert res.gaps[0]["end"] == "2022-01-01T04:00:00+00:00"


def test_marks_small_gap_under_threshold_and_passes() -> None:
    df = _make_ohlc(1005).drop(index=[500]).reset_index(drop=True)
    res = audit_dataframe(df, name="tinygap.parquet", expected_freq="1h", is_ohlc=True)
    assert res.passed is True
    assert res.missing_bars == 1
    assert res.missing_pct < 0.1
    assert len(res.gaps) == 1
