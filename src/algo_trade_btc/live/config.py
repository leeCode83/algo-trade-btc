"""Externalized configuration for the live/paper trading engine (todo Group 7).

All tunables live in the ``live:`` section of ``config/default.yaml``. Safety
targets from todo 7.1-7.4 are enforced as ceilings in code: config can tighten
them but never loosen them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("config/default.yaml")

# Safety ceilings from docs/todo-dev-algo-trade.md Kelompok 7 (enforced, not just documented).
WS_PING_INTERVAL_S_CEILING = 90.0  # server drops idle connections at 120s
WS_RECONNECT_DELAY_S_CEILING = 5.0
REST_MAX_REQUESTS_PER_MIN_CEILING = 45  # vs Lighter Standard limit of 60 req/min
CHASER_MAX_SLIPPAGE_PCT_CEILING = 0.0005  # 0.05%
CHASER_MAX_REPLACE_COUNT_CEILING = 5
CHASER_MIN_REPLACE_DELAY_S = 5.0
OTO_ATTACH_TIMEOUT_S_CEILING = 3.0


@dataclass(frozen=True)
class ChaserConfig:
    """Bounded Post-Only entry chaser limits (todo 7.2)."""

    max_slippage_pct: float = 0.0005  # <= 0.05% from the signal price
    max_replace_count: int = 5
    replace_delay_s: float = 5.0  # >= 5s between replacements
    timeout_minutes: float = 30.0  # 2 x 15m candles

    def __post_init__(self) -> None:
        if self.max_slippage_pct <= 0 or self.max_slippage_pct > CHASER_MAX_SLIPPAGE_PCT_CEILING:
            raise ValueError(
                f"chaser.max_slippage_pct must be in (0, {CHASER_MAX_SLIPPAGE_PCT_CEILING}], "
                f"got {self.max_slippage_pct}"
            )
        if not (0 < self.max_replace_count <= CHASER_MAX_REPLACE_COUNT_CEILING):
            raise ValueError(
                f"chaser.max_replace_count must be in (0, {CHASER_MAX_REPLACE_COUNT_CEILING}], "
                f"got {self.max_replace_count}"
            )
        if self.replace_delay_s < CHASER_MIN_REPLACE_DELAY_S:
            raise ValueError(
                f"chaser.replace_delay_s must be >= {CHASER_MIN_REPLACE_DELAY_S}, "
                f"got {self.replace_delay_s}"
            )
        if self.timeout_minutes <= 0:
            raise ValueError(f"chaser.timeout_minutes must be > 0, got {self.timeout_minutes}")


@dataclass(frozen=True)
class GuardrailConfig:
    """Thresholds for the 5 position guardrails (todo 7.4)."""

    liq_warn_pct: float = 0.10  # warn at 10% from liquidation price
    liq_reduce_pct: float = 0.05  # reduce 50% at 5%
    liq_close_pct: float = 0.02  # close 100% at 2%
    no_tpsl_scan_s: float = 60.0
    no_tpsl_max_s: float = 300.0  # position without SL/TP for > 5min -> fix/close
    margin_block_pct: float = 0.80  # block new orders above 80% equity margin usage
    funding_bleed_r: float = 0.33  # projected funding > 33% of 1R -> trim position
    stale_order_distance_pct: float = 0.03  # > 3% from mid price
    stale_order_max_age_hours: float = 12.0

    def __post_init__(self) -> None:
        ordered = (
            ("liq_close_pct", self.liq_close_pct),
            ("liq_reduce_pct", self.liq_reduce_pct),
            ("liq_warn_pct", self.liq_warn_pct),
        )
        for name, value in ordered:
            if not 0 < value < 1:
                raise ValueError(f"guardrails.{name} must be in (0, 1), got {value}")
        if not self.liq_close_pct < self.liq_reduce_pct < self.liq_warn_pct:
            raise ValueError(
                "guardrails liquidation thresholds must be ordered "
                f"close < reduce < warn, got close={self.liq_close_pct} "
                f"reduce={self.liq_reduce_pct} warn={self.liq_warn_pct}"
            )
        if self.no_tpsl_scan_s <= 0 or self.no_tpsl_max_s <= self.no_tpsl_scan_s:
            raise ValueError(
                "guardrails.no_tpsl_max_s must be > no_tpsl_scan_s, got "
                f"scan={self.no_tpsl_scan_s} max={self.no_tpsl_max_s}"
            )
        if not 0 < self.margin_block_pct <= 1:
            raise ValueError(
                f"guardrails.margin_block_pct must be in (0, 1], got {self.margin_block_pct}"
            )
        if not 0 < self.funding_bleed_r <= 1:
            raise ValueError(
                f"guardrails.funding_bleed_r must be in (0, 1], got {self.funding_bleed_r}"
            )
        if self.stale_order_distance_pct <= 0 or self.stale_order_max_age_hours <= 0:
            raise ValueError(
                "guardrails.stale_order_* must be positive, got "
                f"distance={self.stale_order_distance_pct} age_h={self.stale_order_max_age_hours}"
            )


@dataclass(frozen=True)
class LiveConfig:
    """Connection, state, and execution tunables for the live engine."""

    ws_url: str = ""  # empty = derive wss://<host>/stream from LIGHTER_BASE_URL
    ws_ping_interval_s: float = 60.0
    ws_reconnect_delay_s: float = 5.0
    rest_max_requests_per_min: int = 45
    paper_initial_equity_usdc: float = 100.0
    state_db_path: Path = field(default_factory=lambda: Path("data/live/state.db"))
    otoco_attach_timeout_s: float = 3.0
    chaser: ChaserConfig = field(default_factory=ChaserConfig)
    guardrails: GuardrailConfig = field(default_factory=GuardrailConfig)

    def __post_init__(self) -> None:
        if not 0 < self.ws_ping_interval_s <= WS_PING_INTERVAL_S_CEILING:
            raise ValueError(
                f"live.ws_ping_interval_s must be in (0, {WS_PING_INTERVAL_S_CEILING}], "
                f"got {self.ws_ping_interval_s}"
            )
        if not 0 < self.ws_reconnect_delay_s <= WS_RECONNECT_DELAY_S_CEILING:
            raise ValueError(
                f"live.ws_reconnect_delay_s must be in (0, {WS_RECONNECT_DELAY_S_CEILING}], "
                f"got {self.ws_reconnect_delay_s}"
            )
        if not 0 < self.rest_max_requests_per_min <= REST_MAX_REQUESTS_PER_MIN_CEILING:
            raise ValueError(
                f"live.rest_max_requests_per_min must be in (0, "
                f"{REST_MAX_REQUESTS_PER_MIN_CEILING}], got {self.rest_max_requests_per_min}"
            )
        if self.paper_initial_equity_usdc <= 0:
            raise ValueError(
                f"live.paper_initial_equity_usdc must be > 0, got {self.paper_initial_equity_usdc}"
            )
        if not 0 < self.otoco_attach_timeout_s <= OTO_ATTACH_TIMEOUT_S_CEILING:
            raise ValueError(
                f"live.otoco_attach_timeout_s must be in (0, {OTO_ATTACH_TIMEOUT_S_CEILING}], "
                f"got {self.otoco_attach_timeout_s}"
            )


def load_live_config(config_path: Path = DEFAULT_CONFIG_PATH) -> LiveConfig:
    """Load the ``live:`` section from YAML config with safety ceilings enforced."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("live") or {}
    chaser_raw = cfg.get("chaser") or {}
    guard_raw = cfg.get("guardrails") or {}
    return LiveConfig(
        ws_url=str(cfg.get("ws_url", "")),
        ws_ping_interval_s=float(cfg.get("ws_ping_interval_s", 60.0)),
        ws_reconnect_delay_s=float(cfg.get("ws_reconnect_delay_s", 5.0)),
        rest_max_requests_per_min=int(cfg.get("rest_max_requests_per_min", 45)),
        paper_initial_equity_usdc=float(cfg.get("paper_initial_equity_usdc", 100.0)),
        state_db_path=Path(str(cfg.get("state_db_path", "data/live/state.db"))),
        otoco_attach_timeout_s=float(cfg.get("otoco_attach_timeout_s", 3.0)),
        chaser=ChaserConfig(
            max_slippage_pct=float(chaser_raw.get("max_slippage_pct", 0.0005)),
            max_replace_count=int(chaser_raw.get("max_replace_count", 5)),
            replace_delay_s=float(chaser_raw.get("replace_delay_s", 5.0)),
            timeout_minutes=float(chaser_raw.get("timeout_minutes", 30.0)),
        ),
        guardrails=GuardrailConfig(
            liq_warn_pct=float(guard_raw.get("liq_warn_pct", 0.10)),
            liq_reduce_pct=float(guard_raw.get("liq_reduce_pct", 0.05)),
            liq_close_pct=float(guard_raw.get("liq_close_pct", 0.02)),
            no_tpsl_scan_s=float(guard_raw.get("no_tpsl_scan_s", 60.0)),
            no_tpsl_max_s=float(guard_raw.get("no_tpsl_max_s", 300.0)),
            margin_block_pct=float(guard_raw.get("margin_block_pct", 0.80)),
            funding_bleed_r=float(guard_raw.get("funding_bleed_r", 0.33)),
            stale_order_distance_pct=float(guard_raw.get("stale_order_distance_pct", 0.03)),
            stale_order_max_age_hours=float(guard_raw.get("stale_order_max_age_hours", 12.0)),
        ),
    )


def resolve_ws_url(base_url: str, ws_url: str = "") -> str:
    """Derive ``wss://<host>/stream`` from the REST base URL unless explicitly set.

    Lighter docs list a dedicated WS host for some environments, so ``live.ws_url``
    can override the derivation.
    """
    explicit = ws_url.strip()
    if explicit:
        return explicit.rstrip("/")
    clean = base_url.strip().rstrip("/")
    if not clean:
        raise ValueError("base_url must be a non-empty URL when ws_url is unset")
    return clean.replace("https://", "wss://") + "/stream"
