"""Micro-capital (50 & 100 USDC) Lighter min-order feasibility audit (todo-optimasi 1.4)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from algo_trade_btc.backtest.compounded import simulate_compounded_equity
from algo_trade_btc.backtest.costs import load_cost_model
from algo_trade_btc.backtest.metrics import TradeRecord
from algo_trade_btc.backtest.mtf_runner import (
    load_mtf_strategy_config,
    load_research_1h_dataset,
    run_mtf_simulation,
)
from algo_trade_btc.backtest.sample_check import load_research_4h_dataset
from algo_trade_btc.execution.market_specs import MarketSpec
from algo_trade_btc.execution.scaling import unscale_size, validate_min_order_constraints
from algo_trade_btc.risk import (
    HwmRatchetState,
    calculate_position_size_usd,
    compute_drawdown_pct,
    drawdown_risk_multiplier,
    load_drawdown_throttle_config,
    load_hwm_reserve_ratio,
    step_hwm_ratchet_trade,
)
from algo_trade_btc.risk.compounding import DEFAULT_RESERVE_RATIO
from algo_trade_btc.risk.throttle import DrawdownThrottleConfig

DEFAULT_LIGHTER_BTC_SPEC = MarketSpec(
    symbol="BTC",
    market_id=1,
    price_decimals=1,
    size_decimals=5,
    price_step=Decimal("0.1"),
    amount_step=Decimal("0.00001"),
    min_base_amount=Decimal("0.0001"),
    min_quote_amount=Decimal("10"),
    market_type="perp",
    status="active",
)


@dataclass(frozen=True)
class MicroCapitalAuditResult:
    """Order feasibility summary for one micro-capital scenario against exchange limits."""

    initial_capital: float
    mode: str
    total_trades: int
    passed_trades: int
    failed_trades: int
    min_working_capital: float
    min_raw_notional_usdc: float
    min_actual_notional_usdc: float
    min_actual_base_btc: float
    passed: bool


def _require_trade_snapshots(trades: Sequence[TradeRecord]) -> list[tuple[float, float, float]]:
    snapshots: list[tuple[float, float, float]] = []
    for idx, t in enumerate(trades):
        if t.entry_price is None or t.sl_distance_pct is None:
            raise ValueError(
                f"Trade at index {idx} is missing entry_price/sl_distance_pct for order audit"
            )
        if t.entry_price <= 0 or t.sl_distance_pct <= 0:
            raise ValueError(
                f"Trade at index {idx} has invalid entry_price={t.entry_price} or "
                f"sl_distance_pct={t.sl_distance_pct}"
            )
        snapshots.append((float(t.entry_price), float(t.sl_distance_pct), float(t.net_r)))
    return snapshots


def audit_micro_capital_orders(
    trades: Sequence[TradeRecord],
    *,
    initial_capital: float,
    risk_fraction: float = 0.03,
    reserve_ratio: float = DEFAULT_RESERVE_RATIO,
    throttle_config: DrawdownThrottleConfig | None = None,
    spec: MarketSpec = DEFAULT_LIGHTER_BTC_SPEC,
) -> MicroCapitalAuditResult:
    """Audit chronological compounded trades against Lighter min base and quote limits."""
    snapshots = _require_trade_snapshots(trades)
    if initial_capital <= 0:
        raise ValueError(f"initial_capital must be > 0, got {initial_capital}")
    if not snapshots:
        return MicroCapitalAuditResult(
            initial_capital=initial_capital,
            mode="chronological",
            total_trades=0,
            passed_trades=0,
            failed_trades=0,
            min_working_capital=initial_capital,
            min_raw_notional_usdc=0.0,
            min_actual_notional_usdc=0.0,
            min_actual_base_btc=0.0,
            passed=False,
        )

    cfg = throttle_config if throttle_config is not None else DrawdownThrottleConfig()
    state = HwmRatchetState(
        hwm_equity=float(initial_capital),
        working_capital=float(initial_capital),
        reserve_capital=0.0,
    )
    passed_count = 0
    failed_count = 0
    min_working = float(initial_capital)
    min_raw_notional = float("inf")
    min_actual_notional = float("inf")
    min_actual_base = float("inf")

    for entry_px, sl_pct, net_r in snapshots:
        total_eq = state.working_capital + state.reserve_capital
        dd = compute_drawdown_pct(total_eq, state.hwm_equity)
        mult = drawdown_risk_multiplier(dd, config=cfg)
        if mult <= 0.0:
            break
        eff_risk = risk_fraction * mult
        raw_notional = calculate_position_size_usd(
            equity_usd=state.working_capital,
            risk_fraction=eff_risk,
            sl_distance_pct=sl_pct,
        )
        min_working = min(min_working, state.working_capital)
        min_raw_notional = min(min_raw_notional, raw_notional)
        try:
            scaled_size, actual_notional = validate_min_order_constraints(
                raw_notional, entry_px, spec
            )
            actual_base = float(unscale_size(scaled_size, spec))
            min_actual_notional = min(min_actual_notional, float(actual_notional))
            min_actual_base = min(min_actual_base, actual_base)
            passed_count += 1
        except ValueError:
            failed_count += 1

        pnl_usd = state.working_capital * eff_risk * net_r
        state = step_hwm_ratchet_trade(state, pnl_usd, reserve_ratio=reserve_ratio)

    total = passed_count + failed_count
    return MicroCapitalAuditResult(
        initial_capital=round(initial_capital, 4),
        mode="chronological",
        total_trades=total,
        passed_trades=passed_count,
        failed_trades=failed_count,
        min_working_capital=round(min_working, 4),
        min_raw_notional_usdc=round(min_raw_notional if total > 0 else 0.0, 4),
        min_actual_notional_usdc=round(
            min_actual_notional if passed_count > 0 else 0.0, 4
        ),
        min_actual_base_btc=round(min_actual_base if passed_count > 0 else 0.0, 6),
        passed=(total > 0 and failed_count == 0),
    )


def audit_day1_drawdown_stress(
    trades: Sequence[TradeRecord],
    *,
    initial_capital: float,
    stress_drawdown_pct: float,
    risk_fraction: float = 0.03,
    throttle_config: DrawdownThrottleConfig | None = None,
    spec: MarketSpec = DEFAULT_LIGHTER_BTC_SPEC,
) -> MicroCapitalAuditResult:
    """Stress-test every trade assuming worst historical drawdown hits immediately on Day 1."""
    snapshots = _require_trade_snapshots(trades)
    if not (0.0 <= stress_drawdown_pct < 1.0):
        raise ValueError(
            f"stress_drawdown_pct must be in [0, 1), got {stress_drawdown_pct}"
        )
    cfg = throttle_config if throttle_config is not None else DrawdownThrottleConfig()
    mult = drawdown_risk_multiplier(stress_drawdown_pct, config=cfg)
    if mult <= 0.0:
        raise ValueError(
            f"stress_drawdown_pct={stress_drawdown_pct} triggers 0.00x throttle stop"
        )
    stressed_working = float(initial_capital) * (1.0 - stress_drawdown_pct)
    eff_risk = risk_fraction * mult

    passed_count = 0
    failed_count = 0
    min_raw_notional = float("inf")
    min_actual_notional = float("inf")
    min_actual_base = float("inf")

    for entry_px, sl_pct, _ in snapshots:
        raw_notional = calculate_position_size_usd(
            equity_usd=stressed_working,
            risk_fraction=eff_risk,
            sl_distance_pct=sl_pct,
        )
        min_raw_notional = min(min_raw_notional, raw_notional)
        try:
            scaled_size, actual_notional = validate_min_order_constraints(
                raw_notional, entry_px, spec
            )
            actual_base = float(unscale_size(scaled_size, spec))
            min_actual_notional = min(min_actual_notional, float(actual_notional))
            min_actual_base = min(min_actual_base, actual_base)
            passed_count += 1
        except ValueError:
            failed_count += 1

    total = len(snapshots)
    return MicroCapitalAuditResult(
        initial_capital=round(initial_capital, 4),
        mode=f"day1_stress_dd_{stress_drawdown_pct * 100:.2f}pct",
        total_trades=total,
        passed_trades=passed_count,
        failed_trades=failed_count,
        min_working_capital=round(stressed_working, 4),
        min_raw_notional_usdc=round(min_raw_notional if total > 0 else 0.0, 4),
        min_actual_notional_usdc=round(
            min_actual_notional if passed_count > 0 else 0.0, 4
        ),
        min_actual_base_btc=round(min_actual_base if passed_count > 0 else 0.0, 6),
        passed=(total > 0 and failed_count == 0),
    )


def compute_min_safe_day1_capital(
    trades: Sequence[TradeRecord],
    *,
    stress_drawdown_pct: float,
    risk_fraction: float = 0.03,
    throttle_config: DrawdownThrottleConfig | None = None,
    spec: MarketSpec = DEFAULT_LIGHTER_BTC_SPEC,
) -> float:
    """Compute the smallest Day-1 starting capital (whole USDC) with 0 stress fails."""
    snapshots = _require_trade_snapshots(trades)
    if not snapshots:
        return 0.0
    cfg = throttle_config if throttle_config is not None else DrawdownThrottleConfig()
    mult = drawdown_risk_multiplier(stress_drawdown_pct, config=cfg)
    if mult <= 0.0:
        raise ValueError(
            f"stress_drawdown_pct={stress_drawdown_pct} triggers 0.00x throttle stop"
        )
    eff_risk = risk_fraction * mult
    min_cap = 0.0
    step = float(spec.amount_step)
    min_base = float(spec.min_base_amount)
    min_quote = float(spec.min_quote_amount)
    denom = (1.0 - stress_drawdown_pct) * eff_risk

    for entry_px, sl_pct, _ in snapshots:
        # Account for up to 1 amount_step rounded down so post-rounding notional still passes.
        req_quote_with_pad = min_quote + step * entry_px
        req_notional = max(req_quote_with_pad, min_base * entry_px)
        req_cap = (req_notional * sl_pct) / denom
        if req_cap > min_cap:
            min_cap = req_cap
    return float(int(min_cap) + (1 if min_cap > int(min_cap) else 0))


def evaluate_micro_capital_feasibility(
    trades: Sequence[TradeRecord],
    *,
    risk_fraction: float = 0.03,
    reserve_ratio: float = DEFAULT_RESERVE_RATIO,
    throttle_config: DrawdownThrottleConfig | None = None,
    stress_drawdown_pct: float | None = None,
    spec: MarketSpec = DEFAULT_LIGHTER_BTC_SPEC,
) -> dict[str, Any]:
    """Run full 50 & 100 USDC feasibility audit (chronological + Day-1 worst DD stress)."""
    cfg = throttle_config if throttle_config is not None else DrawdownThrottleConfig()
    chron_50 = audit_micro_capital_orders(
        trades,
        initial_capital=50.0,
        risk_fraction=risk_fraction,
        reserve_ratio=reserve_ratio,
        throttle_config=cfg,
        spec=spec,
    )
    chron_100 = audit_micro_capital_orders(
        trades,
        initial_capital=100.0,
        risk_fraction=risk_fraction,
        reserve_ratio=reserve_ratio,
        throttle_config=cfg,
        spec=spec,
    )
    if stress_drawdown_pct is None:
        comp = simulate_compounded_equity(
            [t.net_r for t in trades],
            initial_capital=100.0,
            risk_per_trade_pct=risk_fraction,
            reserve_ratio=reserve_ratio,
            throttle_config=cfg,
        )
        stress_dd = comp.max_drawdown_pct / 100.0
    else:
        stress_dd = float(stress_drawdown_pct)

    stress_100 = audit_day1_drawdown_stress(
        trades,
        initial_capital=100.0,
        stress_drawdown_pct=stress_dd,
        risk_fraction=risk_fraction,
        throttle_config=cfg,
        spec=spec,
    )
    stress_50 = audit_day1_drawdown_stress(
        trades,
        initial_capital=50.0,
        stress_drawdown_pct=stress_dd,
        risk_fraction=risk_fraction,
        throttle_config=cfg,
        spec=spec,
    )
    min_safe_day1 = compute_min_safe_day1_capital(
        trades,
        stress_drawdown_pct=stress_dd,
        risk_fraction=risk_fraction,
        throttle_config=cfg,
        spec=spec,
    )

    return {
        "chronological_50": chron_50,
        "chronological_100": chron_100,
        "day1_stress_100": stress_100,
        "day1_stress_50": stress_50,
        "stress_drawdown_pct": round(stress_dd * 100.0, 2),
        "min_safe_day1_capital_usdc": min_safe_day1,
        "passed": chron_50.passed and chron_100.passed and stress_100.passed,
    }


def main() -> None:
    """Run todo-optimasi 1.4 feasibility audit strictly on the locked 80% Research split."""
    df_4h, funding_4h, _ = load_research_4h_dataset()
    df_1h, funding_1h, warmup_end = load_research_1h_dataset()
    cm = load_cost_model()
    mtf_cfg = load_mtf_strategy_config()
    reserve_ratio = load_hwm_reserve_ratio()
    throttle_cfg = load_drawdown_throttle_config()

    trades, _ = run_mtf_simulation(
        df_1h,
        funding_1h,
        df_4h,
        funding_4h,
        warmup_end=warmup_end,
        cost_model=cm,
        sl_atr_mult=mtf_cfg.sl_atr_mult,
        sl_timeframe=mtf_cfg.sl_timeframe,
        sl_atr_4h_mult=mtf_cfg.sl_atr_4h_mult,
        tp_r_multiple=mtf_cfg.tp_r_multiple,
        max_hold_bars_1h=mtf_cfg.max_hold_bars_1h,
        breakeven_trigger_r=mtf_cfg.breakeven_trigger_r,
        partial_tp_enabled=mtf_cfg.partial_tp_enabled,
        partial_tp_r=mtf_cfg.partial_tp_r,
        partial_tp_fraction=mtf_cfg.partial_tp_fraction,
        macro_ema200_filter=mtf_cfg.macro_ema200_filter,
        allow_short=mtf_cfg.allow_short,
        rsi_min=mtf_cfg.rsi_min,
        rsi_max=mtf_cfg.rsi_max,
        loss_cooldown_bars=mtf_cfg.loss_cooldown_bars,
        breakout_4h=mtf_cfg.breakout_4h,
        mean_rev_1h=mtf_cfg.mean_rev_1h,
        funding_squeeze_1h=mtf_cfg.funding_squeeze_1h,
    )
    res = evaluate_micro_capital_feasibility(
        trades,
        risk_fraction=cm.risk_per_trade_pct,
        reserve_ratio=reserve_ratio,
        throttle_config=throttle_cfg,
    )

    print("=== TODO-OPTIMASI 1.4: MICRO-CAPITAL ORDER FEASIBILITY (50 & 100 USDC) ===")
    print(f"Overall Status (Opsi A): {'PASS' if res['passed'] else 'FAIL'}")
    for key in ("chronological_50", "chronological_100", "day1_stress_100", "day1_stress_50"):
        r: MicroCapitalAuditResult = res[key]
        print(
            f"  {key:18s} | Cap={r.initial_capital:5.1f} | "
            f"Pass={r.passed_trades}/{r.total_trades} Fail={r.failed_trades} | "
            f"MinWork={r.min_working_capital:5.2f} | "
            f"MinNotional={r.min_actual_notional_usdc:5.2f} USDC | "
            f"MinBase={r.min_actual_base_btc:.5f} BTC"
        )
    print(
        f"Day-1 Worst DD Used    : {res['stress_drawdown_pct']:.2f}% "
        f"(Min Safe Day-1 Capital = {res['min_safe_day1_capital_usdc']:.0f} USDC)"
    )


if __name__ == "__main__":
    main()
