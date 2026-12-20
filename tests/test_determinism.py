"""Offline verification that two identical simulation runs match 100% (todo 5.5)."""

import numpy as np
import pandas as pd

from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.runner import run_deterministic_simulation


def _synthetic_market(n: int = 350) -> tuple[pd.DataFrame, pd.Series]:
    rng = np.random.default_rng(123)
    steps = rng.normal(5.0, 220.0, size=n)
    closes = 30_000.0 + np.cumsum(steps)
    opens = np.roll(closes, 1)
    opens[0] = 30_000.0
    highs = np.maximum(opens, closes) + rng.uniform(20.0, 180.0, size=n)
    lows = np.minimum(opens, closes) - rng.uniform(20.0, 180.0, size=n)
    df = pd.DataFrame(
        {
            "timestamp": pd.date_range("2022-01-01", periods=n, freq="4h", tz="UTC"),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
        }
    )
    funding = pd.Series(rng.normal(0.0001, 0.0003, size=n))
    return df, funding


def test_simulation_is_100_pct_deterministic() -> None:
    df_4h, funding_4h = _synthetic_market()
    cost_model = load_cost_model()

    trades_1, report_1 = run_deterministic_simulation(df_4h, funding_4h, cost_model=cost_model)
    trades_2, report_2 = run_deterministic_simulation(df_4h, funding_4h, cost_model=cost_model)

    assert trades_1 == trades_2
    assert report_1 == report_2
    assert abs(report_1.net_r - report_2.net_r) == 0.0
