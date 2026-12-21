"""Monte Carlo sequence-shuffling drawdown test and 1R calibration (todo 6.3)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from algo_trade_btc.backtest.compounded import simulate_compounded_equity
from algo_trade_btc.risk.compounding import DEFAULT_RESERVE_RATIO
from algo_trade_btc.risk.sizing import HARD_MAX_RISK_FRACTION
from algo_trade_btc.risk.throttle import DrawdownThrottleConfig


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


def run_compounded_monte_carlo(
    net_rs: Sequence[float],
    *,
    risk_per_trade_pct: float = 0.03,
    initial_capital: float = 100.0,
    reserve_ratio: float = DEFAULT_RESERVE_RATIO,
    throttle_config: DrawdownThrottleConfig | None = None,
    iterations: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """Shuffle trade R-multiples and evaluate compounded equity with HWM + Drawdown Throttle."""
    if iterations < 1000:
        raise ValueError(f"iterations must be >= 1000, got {iterations}")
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
            "trade_count": 0,
            "initial_capital": round(initial_capital, 4),
            "risk_per_trade_pct": round(risk_per_trade_pct * 100.0, 4),
            "dd50_pct": 0.0,
            "dd95_pct": 0.0,
            "dd99_pct": 0.0,
            "median_final_equity": round(initial_capital, 4),
            "p5_final_equity": round(initial_capital, 4),
            "p95_final_equity": round(initial_capital, 4),
            "prob_dd_ge_50_pct": 0.0,
            "prob_throttle_stop_pct": 0.0,
            "passed": False,
        }

    cfg = throttle_config if throttle_config is not None else DrawdownThrottleConfig()
    rng = np.random.default_rng(seed)
    max_dds = np.empty(iterations, dtype="float64")
    finals = np.empty(iterations, dtype="float64")
    stops = np.empty(iterations, dtype=bool)

    for idx in range(iterations):
        shuffled = rng.permutation(values)
        rep = simulate_compounded_equity(
            shuffled.tolist(),
            initial_capital=initial_capital,
            risk_per_trade_pct=risk_per_trade_pct,
            reserve_ratio=reserve_ratio,
            throttle_config=cfg,
        )
        max_dds[idx] = rep.max_drawdown_pct
        finals[idx] = rep.final_total_equity
        stops[idx] = rep.stopped_by_throttle

    dd50 = float(np.percentile(max_dds, 50))
    dd95 = float(np.percentile(max_dds, 95))
    dd99 = float(np.percentile(max_dds, 99))
    prob_dd_50 = float(np.mean(max_dds >= 50.0) * 100.0)
    prob_stop = float(np.mean(stops) * 100.0)

    return {
        "iterations": iterations,
        "seed": seed,
        "trade_count": int(len(values)),
        "initial_capital": round(initial_capital, 4),
        "risk_per_trade_pct": round(risk_per_trade_pct * 100.0, 4),
        "dd50_pct": round(dd50, 4),
        "dd95_pct": round(dd95, 4),
        "dd99_pct": round(dd99, 4),
        "median_final_equity": round(float(np.median(finals)), 4),
        "p5_final_equity": round(float(np.percentile(finals, 5)), 4),
        "p95_final_equity": round(float(np.percentile(finals, 95)), 4),
        "prob_dd_ge_50_pct": round(prob_dd_50, 4),
        "prob_throttle_stop_pct": round(prob_stop, 4),
        "passed": dd95 <= 35.0 and prob_dd_50 <= 0.5,
    }
