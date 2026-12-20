"""Offline unit tests for causal 4H-compass + 1H-pullback alignment (MTF runner)."""

import pandas as pd

from algo_trade_btc.backtest.mtf_runner import align_closed_4h_to_1h


def test_align_closed_4h_to_1h_has_zero_lookahead() -> None:
    df_4h_ctx = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                ["2022-01-01 00:00:00", "2022-01-01 04:00:00"], utc=True
            ),
            "active_regime": ["RANGING", "TRENDING"],
        }
    )
    df_1h = pd.DataFrame(
        {
            "timestamp": pd.date_range("2022-01-01 00:00:00", periods=6, freq="1h", tz="UTC"),
        }
    )
    merged = align_closed_4h_to_1h(df_1h, df_4h_ctx)

    # 4H bar opening at 00:00 closes at 04:00 -> invisible at 00:00..03:00!
    assert merged["active_regime"].iloc[:4].isna().all()
    assert merged["active_regime"].iloc[4] == "RANGING"
    assert merged["active_regime"].iloc[5] == "RANGING"
