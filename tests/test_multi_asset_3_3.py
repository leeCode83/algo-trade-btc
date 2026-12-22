"""Unit tests for todo 3.3 multi-asset margin cap and binance_vision include_metrics flag."""

from __future__ import annotations

import pandas as pd

from algo_trade_btc.backtest.metrics import TradeRecord
from algo_trade_btc.backtest.multi_asset_3_3 import filter_trades_by_margin_cap


def test_filter_trades_by_margin_cap_enforces_80pct_limit() -> None:
    t0 = pd.Timestamp("2024-01-01T00:00:00Z")
    t1 = pd.Timestamp("2024-01-02T00:00:00Z")
    # Each trade with risk=2%, sl=1%, lev=5x uses (0.02 / 0.01) / 5 = 40% margin.
    # Two concurrent trades = 80% (allowed); third concurrent trade = 120% (skipped).
    trades = [
        TradeRecord("LONG", t0, t1, 1.0, 0.0, 0.0, 1.0, entry_price=50000.0, sl_distance_pct=0.01),
        TradeRecord("LONG", t0, t1, 1.0, 0.0, 0.0, 1.0, entry_price=3000.0, sl_distance_pct=0.01),
        TradeRecord("LONG", t0, t1, 1.0, 0.0, 0.0, 1.0, entry_price=100.0, sl_distance_pct=0.01),
    ]
    accepted, peak_pct, skipped = filter_trades_by_margin_cap(
        trades, risk_per_trade_pct=0.02, leverage=5.0, max_margin_share=0.80
    )
    assert len(accepted) == 2
    assert skipped == 1
    assert peak_pct <= 80.0
