"""Monte Carlo sequence-shuffling drawdown test and 1R calibration (todo 6.3)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from algo_trade_btc.risk.sizing import HARD_MAX_RISK_FRACTION


def _max_drawdown_pct(net_rs: np.ndarray, risk_per_trade_pct: float) -> float:
    equity_curve = 1.0 + np.cumsum(net_rs * risk_per_trade_pct)
    equity_with_start = np.concatenate(([1.0], equity_curve))
    running_peak = np.maximum.accumulate(equity_with_start)
    drawdowns = (running_peak - equity_with_start) / np.where(running_peak > 0, running_peak, 1.0)
    return float(drawdowns.max() * 100.0)


def run_monte_carlo_dd95(
    net_rs: Sequence[float],
    *,
    risk_per_trade_pct: float,
    iterations: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """Shuffle OOS trade order ``iterations`` times and compute dd50, dd95, dd99."""
    if iterations < 1000:
        raise ValueError(f"iterations must be >= 1000 for todo 6.3, got {iterations}")
    if not (0.0 < risk_per_trade_pct <= HARD_MAX_RISK_FRACTION):
        raise ValueError(
            f"risk_per_trade_pct must be in (0, {HARD_MAX_RISK_FRACTION}], "
            f"got {risk_per_trade_pct}"
        )

    values = np.array(net_rs, dtype="float64")
    if len(values) == 0:
        return {
            "iterations": iterations,
            "seed": seed,
            "oos_trade_count": 0,
            "risk_per_trade_pct": round(risk_per_trade_pct * 100.0, 4),
            "dd50_pct": 0.0,
            "dd95_pct": 0.0,
            "dd99_pct": 0.0,
            "calibrated_risk_pct": round(risk_per_trade_pct * 100.0, 4),
            "needs_risk_reduction": False,
            "passed": False,
        }

    rng = np.random.default_rng(seed)
    max_dds = np.empty(iterations, dtype="float64")
    for idx in range(iterations):
        shuffled = rng.permutation(values)
        max_dds[idx] = _max_drawdown_pct(shuffled, risk_per_trade_pct)

    dd50 = float(np.percentile(max_dds, 50))
    dd95 = float(np.percentile(max_dds, 95))
    dd99 = float(np.percentile(max_dds, 99))

    needs_reduction = dd95 > 25.0
    if needs_reduction and dd95 > 0:
        calibrated_risk = risk_per_trade_pct * (25.0 / dd95)
    else:
        calibrated_risk = risk_per_trade_pct

    return {
        "iterations": iterations,
        "seed": seed,
        "oos_trade_count": int(len(values)),
        "risk_per_trade_pct": round(risk_per_trade_pct * 100.0, 4),
        "dd50_pct": round(dd50, 4),
        "dd95_pct": round(dd95, 4),
        "dd99_pct": round(dd99, 4),
        "calibrated_risk_pct": round(calibrated_risk * 100.0, 4),
        "needs_risk_reduction": needs_reduction,
        "passed": dd95 <= 30.0,
    }
