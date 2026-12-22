"""Live engine orchestrator: context -> risk gates -> broker -> persistence (todo 7.4-7.6).

The engine owns no strategy logic of its own: regimes and entry signals come from
:class:`LiveContextBuilder` (identical to the backtest pipeline), sizing and hard
limits from the ``risk/`` modules, order simulation from :class:`PaperBroker`
(DRY_RUN) or :class:`TestnetBroker` (TESTNET), and every state mutation is
persisted to SQLite so a killed process resumes without duplicates (todo 7.5).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pandas as pd
import yaml

from algo_trade_btc.live.config import LiveConfig
from algo_trade_btc.live.context import LiveContextBuilder
from algo_trade_btc.live.guardrails import GuardrailAction, evaluate_position_guardrails
from algo_trade_btc.live.paper_broker import PaperBroker
from algo_trade_btc.live.state_store import StateStore
from algo_trade_btc.live.types import BotState, FillRecord, OpenPosition, OrderIntent
from algo_trade_btc.live.ws_client import ClosedCandle
from algo_trade_btc.risk.compounding import HwmRatchetState, step_hwm_ratchet_trade
from algo_trade_btc.risk.daily_guard import (
    DailyRiskState,
    evaluate_daily_trade_permission,
    record_trade_outcome,
)
from algo_trade_btc.risk.limits import (
    LIGHTER_BTC_MMR,
    compute_optimal_leverage,
    estimate_isolated_liquidation_price,
    validate_order_risk_limits,
)
from algo_trade_btc.risk.sizing import calculate_position_size_usd
from algo_trade_btc.risk.throttle import (
    compute_drawdown_pct,
    drawdown_risk_multiplier,
    load_drawdown_throttle_config,
)

DEFAULT_CONFIG_PATH = Path("config/default.yaml")
BROKER_SNAPSHOT_KEY = "broker_snapshot"
ENTRY_EXPIRY_BARS_1H = 1  # backtest T+1 touch_limit: an unfilled entry dies next bar


@dataclass(frozen=True)
class RiskEngineConfig:
    """Explicit copies of the ``risk:`` YAML values used by the engine."""

    base_risk_fraction: float = 0.03
    max_risk_fraction: float = 0.03
    max_leverage_long: int = 5
    max_leverage_short: int = 5
    dynamic_leverage_cap: int = 8
    max_margin_share: float = 0.5
    min_liquidation_buffer_mult: float = 2.0
    max_trades_per_day: int = 5
    max_daily_loss_pct: float = 0.06
    daily_loss_cooldown_hours: int = 24
    consecutive_loss_limit: int = 4
    consecutive_loss_cooldown_hours: int = 6
    hwm_reserve_ratio: float = 0.4

    def __post_init__(self) -> None:
        if not 0 < self.base_risk_fraction <= self.max_risk_fraction <= 0.03:
            raise ValueError(
                "risk fractions must satisfy 0 < base <= max <= 0.03, got "
                f"base={self.base_risk_fraction} max={self.max_risk_fraction}"
            )
        if not 0 < self.max_leverage_long <= self.dynamic_leverage_cap <= 8:
            raise ValueError(
                "leverage caps must satisfy 0 < long <= dynamic_cap <= 8, got "
                f"long={self.max_leverage_long} cap={self.dynamic_leverage_cap}"
            )
        if not 0 < self.max_leverage_short <= self.dynamic_leverage_cap <= 8:
            raise ValueError(
                "leverage caps must satisfy 0 < short <= dynamic_cap <= 8, got "
                f"short={self.max_leverage_short} cap={self.dynamic_leverage_cap}"
            )
        if not 0 < self.max_margin_share <= 1.0:
            raise ValueError(f"max_margin_share must be in (0, 1], got {self.max_margin_share}")
        if self.min_liquidation_buffer_mult < 1.0:
            raise ValueError(
                "min_liquidation_buffer_mult must be >= 1.0, got "
                f"{self.min_liquidation_buffer_mult}"
            )
        if self.max_trades_per_day < 0 or self.max_daily_loss_pct <= 0:
            raise ValueError(
                "max_trades_per_day must be >= 0 and max_daily_loss_pct > 0, got "
                f"{self.max_trades_per_day}, {self.max_daily_loss_pct}"
            )
        if not 0.3 <= self.hwm_reserve_ratio <= 0.5:
            raise ValueError(
                f"hwm_reserve_ratio must be in [0.3, 0.5], got {self.hwm_reserve_ratio}"
            )


def load_risk_engine_config(config_path: Path = DEFAULT_CONFIG_PATH) -> RiskEngineConfig:
    """Load the ``risk:`` YAML section for the live engine."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("risk") or {}
    return RiskEngineConfig(
        base_risk_fraction=float(cfg.get("risk_fraction_1r", 0.03)),
        max_risk_fraction=float(cfg.get("max_risk_fraction_1r", 0.03)),
        max_leverage_long=int(cfg.get("max_leverage_long", 5)),
        max_leverage_short=int(cfg.get("max_leverage_short", 5)),
        dynamic_leverage_cap=int(cfg.get("dynamic_leverage_cap", 8)),
        max_margin_share=float(cfg.get("max_margin_share", 0.5)),
        min_liquidation_buffer_mult=float(cfg.get("min_liquidation_buffer_mult", 2.0)),
        max_trades_per_day=int(cfg.get("max_trades_per_day", 5)),
        max_daily_loss_pct=float(cfg.get("max_daily_loss_pct", 0.06)),
        daily_loss_cooldown_hours=int(cfg.get("daily_loss_cooldown_hours", 24)),
        consecutive_loss_limit=int(cfg.get("consecutive_loss_limit", 4)),
        consecutive_loss_cooldown_hours=int(cfg.get("consecutive_loss_cooldown_hours", 6)),
        hwm_reserve_ratio=float(cfg.get("hwm_reserve_ratio", 0.4)),
    )


def _ts_from_ms(ts_ms: int) -> pd.Timestamp:
    return pd.Timestamp(ts_ms, unit="ms", tz="UTC")


class LiveEngine:
    """Event-driven orchestrator for paper/testnet trading on Lighter."""

    def __init__(
        self,
        *,
        context: LiveContextBuilder,
        broker: PaperBroker,
        store: StateStore,
        live_config: LiveConfig,
        mode: Literal["paper", "testnet"] = "paper",
        config_path: Path = DEFAULT_CONFIG_PATH,
        notify: Callable[[str], None] | None = None,
        now_fn: Callable[[], int] | None = None,
    ) -> None:
        if mode not in ("paper", "testnet"):
            raise ValueError(f"mode must be 'paper' or 'testnet', got {mode!r}")
        self._live_config = live_config
        self._context = context
        self._broker = broker
        self._store = store
        self._mode = mode
        self._notify = notify
        self._risk = load_risk_engine_config(config_path)
        self._throttle = load_drawdown_throttle_config(config_path)
        self._now_fn: Callable[[], int] = (
            now_fn or (lambda: int(pd.Timestamp.now().timestamp() * 1000))
        )

        initial_equity = getattr(broker, "equity_usdc", live_config.paper_initial_equity_usdc)
        self._hwm = HwmRatchetState(hwm_equity=initial_equity, working_capital=initial_equity)
        self._daily = DailyRiskState()
        self._pending_order_index: int | None = None
        self._pending_created_ms: int | None = None
        self._position_row_id: int | None = None
        self._equity_at_entry: float | None = None
        self._funding_accum_usdc = 0.0
        self._funding_last_ms: int | None = None
        self._sl_missing_since_ms: int | None = None
        self._active_guard_alerts: set[tuple[str, str]] = set()
        self._intent_by_order: dict[int, OrderIntent] = {}
        self._funding_rate_cache: float | None = None
        # Testnet equity is pushed by the runner from account read-backs.
        self._testnet_equity: float = float(initial_equity)

        self._restore(now_ms=self._now_fn())

    # -- public event surface ------------------------------------------------

    async def on_closed_1h(
        self, candle: ClosedCandle, funding_rate_1h: float, *, now_ms: int
    ) -> None:
        """Advance the engine by one closed 1H candle (regime, fills, entries)."""
        self._context.append_closed_1h(candle, funding_rate_1h)
        if self._mode == "paper":
            self._broker.on_market_tick(candle.close, ts_ms=now_ms)
        self._expire_stale_pending(now_ms=now_ms)
        await self._drain_fills(now_ms=now_ms)
        await self._run_guardrails(mark_price=candle.close, ts_ms=now_ms)
        await self._maybe_enter(entry_price=candle.close, now_ms=now_ms)
        self._persist(now_ms=now_ms)

    async def on_closed_4h(self, candle: ClosedCandle, *, now_ms: int) -> None:
        """Advance the regime state machine by one closed 4H candle."""
        self._context.append_closed_4h(candle)
        self._persist(now_ms=now_ms)

    async def on_mark_tick(
        self, mark_price: float, *, ts_ms: int, funding_rate_1h: float | None = None
    ) -> None:
        """Advance exits/funding/guardrails on an intrabar mark-price update."""
        if funding_rate_1h is not None:
            self._funding_rate_cache = float(funding_rate_1h)
        self._accrue_hourly_funding(mark_price=mark_price, ts_ms=ts_ms, rate=funding_rate_1h)
        if self._mode == "paper":
            self._broker.on_market_tick(mark_price, ts_ms=ts_ms)
        await self._drain_fills(now_ms=ts_ms)
        await self._run_guardrails(mark_price=mark_price, ts_ms=ts_ms)
        self._persist(now_ms=ts_ms)

    def set_testnet_equity(self, equity_usdc: float) -> None:
        """Let the runner push account read-back equity in testnet mode."""
        if self._mode != "testnet":
            raise RuntimeError("set_testnet_equity is only valid in testnet mode")
        if equity_usdc <= 0:
            raise ValueError(f"equity_usdc must be > 0, got {equity_usdc}")
        self._testnet_equity = float(equity_usdc)

    async def on_testnet_entry_filled(
        self, *, order_index: int, fill_price: float, size_base: float, ts_ms: int
    ) -> None:
        """Record a filled testnet entry and request SL/TP protection (todo 7.3)."""
        intent = self._intent_for_order(order_index)
        if intent is None:
            raise RuntimeError(f"entry fill for unknown order_index={order_index}")
        leverage = intent.leverage
        liq = estimate_isolated_liquidation_price(
            side=intent.side, entry_price=fill_price, leverage=leverage, mmr=LIGHTER_BTC_MMR
        )
        position = OpenPosition(
            side=intent.side,
            entry_price=fill_price,
            size_base=size_base,
            leverage=leverage,
            stop_loss=intent.stop_loss,
            take_profit=intent.take_profit,
            breakeven_trigger_price=intent.breakeven_trigger_price,
            r_distance=intent.r_distance,
            entry_time_ms=ts_ms,
            max_hold_minutes=intent.max_hold_minutes,
            liquidation_price=liq,
            entry_order_index=order_index,
        )
        self._register_open_position(position, fill_order_index=order_index)
        sl_idx, tp_idx = await self._broker.submit_protection(position)  # type: ignore[attr-defined]
        self._store.update_position_protection(
            position_id=self._position_row_id or 0, sl_order_index=sl_idx, tp_order_index=tp_idx
        )
        self._sl_missing_since_ms = None
        self._persist(now_ms=ts_ms)

    async def on_testnet_exit(
        self, *, fill: FillRecord, exit_reason: str, now_ms: int
    ) -> None:
        """Handle a testnet exit fill pushed by the runner's account stream."""
        await self._handle_exit_fill(fill=fill, exit_reason=exit_reason, now_ms=now_ms)

    # -- properties for diagnostics / tests -----------------------------------

    @property
    def equity_usdc(self) -> float:
        return float(getattr(self._broker, "equity_usdc", 0.0))

    @property
    def position(self) -> OpenPosition | None:
        return getattr(self._broker, "position", None)

    @property
    def active_regime(self):
        return self._context.active_regime

    # -- internals -------------------------------------------------------------

    def _expire_stale_pending(self, *, now_ms: int) -> None:
        """Cancel an unfilled entry after 1 bar (T+1 touch_limit backtest parity)."""
        if self._pending_order_index is None or self._pending_created_ms is None:
            return
        expired = now_ms - self._pending_created_ms >= 3_600_000
        if expired and self._broker.pending_entry_order_index == self._pending_order_index:
            self._broker.cancel_pending_entry(self._pending_order_index)
            self._store.update_order_status(
                order_index=self._pending_order_index, status="cancelled", ts_ms=now_ms
            )
            self._notify_if("entry expired unfilled (1-bar touch_limit window)")
        self._pending_order_index = None
        self._pending_created_ms = None

    def _accrue_hourly_funding(
        self, *, mark_price: float, ts_ms: int, rate: float | None
    ) -> None:
        if rate is None:
            return
        position = self._broker.position
        if position is None:
            self._funding_last_ms = None
            return
        if self._funding_last_ms is None:
            self._funding_last_ms = ts_ms
            return
        hours = (ts_ms - self._funding_last_ms) / 3_600_000.0
        if hours < 1.0:
            return
        applied = self._broker.accrue_funding(
            funding_rate_1h=rate, hours_elapsed=hours, mark_price=mark_price, ts_ms=ts_ms
        )
        # Positive applied funding is a cost to a LONG; track magnitude for bookkeeping.
        self._funding_accum_usdc += abs(applied) if applied < 0 else 0.0
        self._funding_last_ms = ts_ms

    async def _drain_fills(self, *, now_ms: int) -> None:
        for fill in self._broker.poll_fills():
            if fill.kind == "entry":
                position = self._broker.position
                if position is not None:
                    self._register_open_position(position, fill_order_index=fill.order_index)
            else:
                await self._handle_exit_fill(fill=fill, exit_reason=fill.kind, now_ms=now_ms)

    def _register_open_position(self, position: OpenPosition, *, fill_order_index: int) -> None:
        self._store.update_order_status(
            order_index=fill_order_index, status="filled", ts_ms=position.entry_time_ms
        )
        self._position_row_id = self._store.save_open_position(position)
        self._equity_at_entry = self._equity()
        self._funding_accum_usdc = 0.0
        self._funding_last_ms = position.entry_time_ms
        # Paper protection is intrinsic (SL/TP simulated locally); testnet attaches
        # via submit_protection and clears the missing flag from on_testnet_entry_filled.
        self._sl_missing_since_ms = None if self._mode == "paper" else position.entry_time_ms
        self._notify_if(
            f"Entry {position.side} {position.size_base:.6f} BTC @ {position.entry_price:.1f} "
            f"(SL {position.stop_loss:.1f} / TP {position.take_profit:.1f})"
        )

    async def _handle_exit_fill(
        self, *, fill: FillRecord, exit_reason: str, now_ms: int
    ) -> None:
        position = self._store.load_open_position()
        if position is None:
            raise RuntimeError(
                f"exit fill {fill.order_index} for kind={fill.kind} with no open position in store"
            )
        if self._mode == "paper":
            net_usdc = self.equity_usdc - float(self._equity_at_entry or 0.0)
        else:
            direction = 1.0 if position.side == "LONG" else -1.0
            net_usdc = direction * (fill.price - position.entry_price) * fill.size_base
        funding_usdc = -self._funding_accum_usdc
        gross_usdc = net_usdc - funding_usdc
        self._store.record_trade(
            opened_at_ms=position.entry_time_ms,
            closed_at_ms=fill.ts_ms,
            side=position.side,
            entry_price=position.entry_price,
            exit_price=fill.price,
            size_base=fill.size_base,
            gross_usdc=gross_usdc,
            funding_usdc=funding_usdc,
            slippage_usdc=0.0,
            net_usdc=net_usdc,
            exit_reason=exit_reason,
        )
        if self._position_row_id is not None:
            self._store.close_position(
                position_id=self._position_row_id, exit_reason=exit_reason, closed_at_ms=fill.ts_ms
            )
        equity_before = float(self._equity_at_entry or self.equity_usdc)
        pnl_pct = net_usdc / equity_before if equity_before > 0 else 0.0
        record_trade_outcome(
            self._daily,
            _ts_from_ms(now_ms),
            pnl_pct,
            max_daily_loss_pct=self._risk.max_daily_loss_pct,
            daily_loss_cooldown_hours=self._risk.daily_loss_cooldown_hours,
            consecutive_loss_limit=self._risk.consecutive_loss_limit,
            consecutive_loss_cooldown_hours=self._risk.consecutive_loss_cooldown_hours,
        )
        self._hwm = step_hwm_ratchet_trade(
            self._hwm, net_usdc, reserve_ratio=self._risk.hwm_reserve_ratio
        )
        self._position_row_id = None
        self._equity_at_entry = None
        self._funding_accum_usdc = 0.0
        self._sl_missing_since_ms = None
        self._notify_if(
            f"Exit {exit_reason} @ {fill.price:.1f} net {net_usdc:+.4f} USDC "
            f"(equity {self.equity_usdc:.4f})"
        )

    async def _maybe_enter(self, *, entry_price: float, now_ms: int) -> None:
        if self._context.active_regime.value == "HIGH_VOL_CHAOS":
            return
        if self.position is not None or self._pending_order_index is not None:
            return
        signal = self._context.evaluate_entry_signal()
        if signal is None:
            return

        now_ts = _ts_from_ms(now_ms)
        allowed, reason = evaluate_daily_trade_permission(
            self._daily,
            now_ts,
            max_trades_per_day=self._risk.max_trades_per_day,
            max_daily_loss_pct=self._risk.max_daily_loss_pct,
        )
        if not allowed:
            self._notify_if(f"Entry blocked by daily guard: {reason}")
            return

        equity = self._equity()
        drawdown = compute_drawdown_pct(equity, self._hwm.hwm_equity)
        multiplier = drawdown_risk_multiplier(drawdown, config=self._throttle)
        if multiplier <= 0.0:
            self._notify_if(f"New trades halted by drawdown throttle (DD {drawdown:.2%})")
            return
        risk_fraction = min(
            self._risk.base_risk_fraction * multiplier, self._risk.max_risk_fraction
        )

        r_distance = signal.r_distance
        sl_distance_pct = r_distance / entry_price
        notional = calculate_position_size_usd(
            equity_usd=equity,
            risk_fraction=risk_fraction,
            sl_distance_pct=sl_distance_pct,
            max_risk_fraction=self._risk.max_risk_fraction,
        )
        leverage = compute_optimal_leverage(
            risk_fraction=risk_fraction,
            sl_distance_pct=sl_distance_pct,
            max_margin_share=self._risk.max_margin_share,
            min_buffer_mult=self._risk.min_liquidation_buffer_mult,
            mmr=LIGHTER_BTC_MMR,
            leverage_cap=self._risk.dynamic_leverage_cap,
        )
        side_cap = (
            self._risk.max_leverage_long
            if signal.side == "LONG"
            else self._risk.max_leverage_short
        )
        leverage = int(min(leverage, side_cap))
        margin_usdc = notional / leverage
        liquidation_price = estimate_isolated_liquidation_price(
            side=signal.side, entry_price=entry_price, leverage=leverage, mmr=LIGHTER_BTC_MMR
        )
        sign = 1.0 if signal.side == "LONG" else -1.0
        stop_loss = entry_price - sign * r_distance
        take_profit = entry_price + sign * r_distance * signal.tp_r_multiple
        breakeven = entry_price + sign * r_distance * signal.breakeven_trigger_r
        try:
            validate_order_risk_limits(
                side=signal.side,
                margin_mode=1,
                leverage=float(leverage),
                position_margin_usd=margin_usdc,
                free_balance_usd=equity,
                entry_price=entry_price,
                stop_loss_price=stop_loss,
                liquidation_price=liquidation_price,
                max_margin_share=self._risk.max_margin_share,
                min_buffer_mult=self._risk.min_liquidation_buffer_mult,
                max_leverage_long=float(self._risk.max_leverage_long),
                max_leverage_short=float(self._risk.max_leverage_short),
            )
        except ValueError as exc:
            self._notify_if(f"Entry rejected by risk limits: {exc}")
            return

        intent = OrderIntent(
            side=signal.side,
            entry_price=entry_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            breakeven_trigger_price=breakeven,
            r_distance=r_distance,
            max_hold_minutes=signal.max_hold_bars_1h * 60,
            size_base=notional / entry_price,
            leverage=leverage,
            created_at_ms=now_ms,
        )
        if self._mode == "paper":
            order_index = self._broker.submit_entry(intent)
        else:
            order_index = await self._broker.submit_entry_chase(intent)  # type: ignore[attr-defined]
            self._intent_by_order[order_index] = intent  # type: ignore[has-type]
        self._pending_order_index = order_index
        self._pending_created_ms = now_ms
        self._store.upsert_order(
            order_index=order_index,
            role="entry",
            status="pending" if self._mode == "paper" else "open",
            price=entry_price,
            size_base=intent.size_base,
            ts_ms=now_ms,
        )
        self._notify_if(
            f"Signal {signal.side} @ {entry_price:.1f} size {intent.size_base:.6f} BTC "
            f"{leverage}x risk {risk_fraction:.2%}"
        )

    async def _run_guardrails(self, *, mark_price: float, ts_ms: int) -> None:
        position = self._broker.position
        if position is None:
            self._active_guard_alerts.clear()
            return
        equity = self._equity()
        rate = self._funding_rate_cache
        projected_funding = abs(rate) * position.size_base * mark_price if rate else 0.0
        r_usdc = self._risk.base_risk_fraction * equity
        actions: list[GuardrailAction] = evaluate_position_guardrails(
            liquidation_price=position.liquidation_price,
            sl_missing_since_ms=self._sl_missing_since_ms,
            margin_used_usdc=position.entry_price * position.size_base / position.leverage,
            equity_usdc=equity,
            projected_funding_1h_usdc=projected_funding,
            r_usdc=r_usdc,
            now_ms=ts_ms,
            config=self._live_config.guardrails,
            mark_price=mark_price,
        )
        executed = False
        for action in actions:
            key = (action.guard, action.severity)
            if action.severity == "close":
                self._broker.close_position_at_market(mark_price=mark_price, ts_ms=ts_ms)
                self._notify_if(f"GUARDRAIL close [{action.guard}]: {action.message}")
                self._active_guard_alerts.clear()
                executed = True
                break
            if action.severity == "reduce":
                self._broker.reduce_position(0.5, mark_price=mark_price, ts_ms=ts_ms)
                self._notify_if(f"GUARDRAIL reduce [{action.guard}]: {action.message}")
                executed = True
            elif key not in self._active_guard_alerts:
                self._notify_if(f"GUARDRAIL {action.severity} [{action.guard}]: {action.message}")
            self._active_guard_alerts.add(key)
        if executed:
            await self._drain_fills(now_ms=ts_ms)

    def _persist(self, *, now_ms: int) -> None:
        now_ts = _ts_from_ms(now_ms)
        window_start = now_ts - pd.Timedelta(hours=24)
        daily_trades = sum(ts >= window_start for ts in self._daily.trade_timestamps)
        daily_loss_pct = sum(p for ts, p in self._daily.trade_pnls if ts >= window_start)
        cooldown_ms = 0
        if self._daily.cooldown_until is not None:
            cooldown_ms = int(self._daily.cooldown_until.timestamp() * 1000)
        hyst = self._context.hysteresis_state
        self._store.save_bot_state(
            BotState(
                active_regime=self._context.active_regime.value,
                candidate_regime=(
                    hyst.candidate_regime.value if hyst.candidate_regime is not None else None
                ),
                candidate_streak=hyst.candidate_streak,
                equity_usdc=self._equity(),
                hwm_equity_usdc=self._hwm.hwm_equity,
                working_capital_usdc=self._hwm.working_capital,
                reserve_capital_usdc=self._hwm.reserve_capital,
                daily_date_utc=str(now_ts.date()),
                daily_trades=daily_trades,
                daily_loss_pct=daily_loss_pct,
                consecutive_losses=self._daily.consecutive_losses,
                cooldown_until_ms=cooldown_ms,
                updated_at_ms=now_ms,
            )
        )
        if self._mode == "paper":
            self._store.set_kv(BROKER_SNAPSHOT_KEY, json.dumps(self._broker.export_state()))

    def _restore(self, *, now_ms: int) -> None:
        state = self._store.load_bot_state()
        snapshot_raw = self._store.get_kv(BROKER_SNAPSHOT_KEY)
        if state is None and snapshot_raw is None:
            return
        if state is None or snapshot_raw is None:
            raise RuntimeError(
                "recovery state is half-written: bot_state and broker snapshot must coexist"
            )
        if self._mode == "paper":
            self._broker.restore_state(json.loads(snapshot_raw))
        self._hwm = HwmRatchetState(
            hwm_equity=state.hwm_equity_usdc,
            working_capital=float(state.working_capital_usdc or state.equity_usdc),
            reserve_capital=float(state.reserve_capital_usdc or 0.0),
        )
        self._daily.consecutive_losses = state.consecutive_losses
        if state.cooldown_until_ms > 0:
            self._daily.cooldown_until = _ts_from_ms(state.cooldown_until_ms)
        for trade in self._store.load_recent_trades(since_ms=now_ms - 24 * 3_600_000):
            self._daily.trade_timestamps.append(_ts_from_ms(int(trade["closed_at_ms"])))
            self._daily.trade_pnls.append(
                (_ts_from_ms(int(trade["closed_at_ms"])), float(trade["net_usdc"]))
            )
        open_row = self._store.load_open_position()
        if self._mode == "paper" and open_row is not None and self._broker.position is None:
            raise RuntimeError(
                "store has an open position but the broker snapshot is flat; refusing to start"
            )
        self._notify_if("Recovered engine state from SQLite (todo 7.5)")

    def _equity(self) -> float:
        if self._mode == "testnet":
            return float(self._testnet_equity)
        return float(self._broker.equity_usdc)

    def _notify_if(self, message: str) -> None:
        if self._notify is not None:
            self._notify(message)

    def _intent_for_order(self, order_index: int) -> OrderIntent | None:
        return self._intent_by_order.get(order_index)
