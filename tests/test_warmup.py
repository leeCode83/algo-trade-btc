"""Offline unit tests for indicator warmup gating (todo 2.3)."""

import pandas as pd
import pytest

from algo_trade_btc.data.warmup import (
    compute_warmup_end_timestamp,
    filter_tradable_bars,
    load_warmup_bars_4h,
    mark_warmup,
    validate_warmup_bars_4h,
)


def _make_bars(freq: str, periods: int, *, tz: str | None = "UTC") -> pd.DataFrame:
    return pd.DataFrame(
        {"timestamp": pd.date_range("2020-09-01", periods=periods, freq=freq, tz=tz)}
    )


@pytest.mark.parametrize("bad_value", [149, 0, -1, True, False, "150"])
def test_validate_warmup_rejects_below_minimum(bad_value: object) -> None:
    with pytest.raises(ValueError):
        validate_warmup_bars_4h(bad_value)  # type: ignore[arg-type]


def test_compute_warmup_end_timestamp_exact_600_hours() -> None:
    df_4h = _make_bars("4h", 200)
    warmup_end = compute_warmup_end_timestamp(df_4h, 150)
    assert warmup_end == pd.Timestamp("2020-09-26T00:00:00+00:00")
    assert (warmup_end - df_4h["timestamp"].iloc[0]).total_seconds() / 3600.0 == 600.0


def test_compute_warmup_end_rejects_insufficient_bars() -> None:
    with pytest.raises(ValueError, match="Insufficient 4H bars"):
        compute_warmup_end_timestamp(_make_bars("4h", 150), 150)


def test_compute_warmup_end_rejects_non_utc() -> None:
    with pytest.raises(ValueError, match="UTC"):
        compute_warmup_end_timestamp(_make_bars("4h", 200, tz=None), 150)


def test_mark_and_filter_produce_zero_tradable_warmup_bars() -> None:
    df_4h = _make_bars("4h", 200)
    df_1h = _make_bars("1h", 800)
    df_15m = _make_bars("15min", 3200)
    warmup_end = compute_warmup_end_timestamp(df_4h, 150)

    for frame, expected_warmup in ((df_4h, 150), (df_1h, 600), (df_15m, 2400)):
        marked = mark_warmup(frame, warmup_end)
        tradable = filter_tradable_bars(frame, warmup_end)
        assert int(marked["is_warmup"].sum()) == expected_warmup
        assert int((tradable["timestamp"] < warmup_end).sum()) == 0
        assert len(tradable) == len(frame) - expected_warmup


def test_load_warmup_bars_4h_reads_default_config() -> None:
    assert load_warmup_bars_4h() == 150
