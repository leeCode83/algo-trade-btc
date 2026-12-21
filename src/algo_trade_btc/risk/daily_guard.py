"""Daily trade cap, daily loss limit, and consecutive-loss cooldown guard (todo 4.3)."""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

DEFAULT_MAX_TRADES_PER_DAY = 5  # User override from original 1-3 recommendation.
# 2x 1R (at 1R = 3.0%) so a single Stop-Loss does not immediately trigger a 24h cooldown.
DEFAULT_MAX_DAILY_LOSS_PCT = 0.06
DEFAULT_DAILY_LOSS_COOLDOWN_HOURS = 24
DEFAULT_CONSECUTIVE_LOSS_LIMIT = 4
DEFAULT_CONSECUTIVE_LOSS_COOLDOWN_HOURS = 6


@dataclass
class DailyRiskState:
    """Mutable intraday risk tracking state persisted across trades."""

    trade_timestamps: list[pd.Timestamp] = field(default_factory=list)
    trade_pnls: list[tuple[pd.Timestamp, float]] = field(default_factory=list)
    consecutive_losses: int = 0
    cooldown_until: pd.Timestamp | None = None


def evaluate_daily_trade_permission(
    state: DailyRiskState,
    now_ts: pd.Timestamp,
    *,
    max_trades_per_day: int = DEFAULT_MAX_TRADES_PER_DAY,
    max_daily_loss_pct: float = DEFAULT_MAX_DAILY_LOSS_PCT,
) -> tuple[bool, str]:
    """Check whether opening a new trade is allowed at ``now_ts``."""
    if state.cooldown_until is not None and now_ts < state.cooldown_until:
        return (False, f"Cooldown active until {state.cooldown_until.isoformat()}")

    window_start = now_ts - pd.Timedelta(hours=24)
    recent_trades = [ts for ts in state.trade_timestamps if ts >= window_start]
    if len(recent_trades) >= max_trades_per_day:
        return (
            False,
            f"Daily trade cap reached ({len(recent_trades)}/{max_trades_per_day} in 24h)",
        )

    recent_pnl = sum(pnl for ts, pnl in state.trade_pnls if ts >= window_start)
    if round(recent_pnl, 12) <= -round(max_daily_loss_pct, 12):
        return (
            False,
            f"Daily loss limit reached "
            f"({recent_pnl * 100:.2f}% <= -{max_daily_loss_pct * 100:.2f}%)",
        )

    return (True, "OK")


def record_trade_outcome(
    state: DailyRiskState,
    trade_ts: pd.Timestamp,
    pnl_pct: float,
    *,
    max_daily_loss_pct: float = DEFAULT_MAX_DAILY_LOSS_PCT,
    daily_loss_cooldown_hours: int = DEFAULT_DAILY_LOSS_COOLDOWN_HOURS,
    consecutive_loss_limit: int = DEFAULT_CONSECUTIVE_LOSS_LIMIT,
    consecutive_loss_cooldown_hours: int = DEFAULT_CONSECUTIVE_LOSS_COOLDOWN_HOURS,
) -> None:
    """Update rolling 24h counters and trigger automatic cooldowns on breach."""
    state.trade_timestamps.append(trade_ts)
    state.trade_pnls.append((trade_ts, pnl_pct))

    if pnl_pct < 0:
        state.consecutive_losses += 1
    else:
        state.consecutive_losses = 0

    window_start = trade_ts - pd.Timedelta(hours=24)
    rolling_loss_pnl = sum(pnl for ts, pnl in state.trade_pnls if ts >= window_start)

    new_cooldown: pd.Timestamp | None = None
    if round(rolling_loss_pnl, 12) <= -round(max_daily_loss_pct, 12):
        new_cooldown = trade_ts + pd.Timedelta(hours=daily_loss_cooldown_hours)
    elif state.consecutive_losses >= consecutive_loss_limit:
        new_cooldown = trade_ts + pd.Timedelta(hours=consecutive_loss_cooldown_hours)

    if new_cooldown is not None and (
        state.cooldown_until is None or new_cooldown > state.cooldown_until
    ):
        state.cooldown_until = new_cooldown
