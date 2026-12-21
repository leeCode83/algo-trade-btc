"""Step-down drawdown risk throttle (todo 4.5, recalibrated for 1R = 3.0% in todo-optimasi 1.2)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATH = Path("config/default.yaml")


@dataclass(frozen=True)
class DrawdownThrottleConfig:
    """Externalized step-down drawdown thresholds and risk multipliers."""

    step_1_dd: float = 0.10
    step_1_mult: float = 1.00
    step_2_dd: float = 0.20
    step_2_mult: float = 0.75
    step_3_dd: float = 0.30
    step_3_mult: float = 0.50

    def __post_init__(self) -> None:
        if not (0.0 < self.step_1_dd < self.step_2_dd < self.step_3_dd <= 1.0):
            raise ValueError(
                "Drawdown thresholds must satisfy 0 < step_1_dd < step_2_dd < step_3_dd <= 1, "
                f"got ({self.step_1_dd}, {self.step_2_dd}, {self.step_3_dd})"
            )
        for name, mult in (
            ("step_1_mult", self.step_1_mult),
            ("step_2_mult", self.step_2_mult),
            ("step_3_mult", self.step_3_mult),
        ):
            if not (0.0 < mult <= 1.0):
                raise ValueError(f"{name} must be in (0, 1], got {mult}")


def load_drawdown_throttle_config(
    config_path: Path = DEFAULT_CONFIG_PATH,
) -> DrawdownThrottleConfig:
    """Load ``DrawdownThrottleConfig`` from ``risk.drawdown_throttle`` in YAML config."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = (raw.get("risk") or {}).get("drawdown_throttle") or {}
    return DrawdownThrottleConfig(
        step_1_dd=float(cfg.get("step_1_dd", 0.10)),
        step_1_mult=float(cfg.get("step_1_mult", 1.00)),
        step_2_dd=float(cfg.get("step_2_dd", 0.20)),
        step_2_mult=float(cfg.get("step_2_mult", 0.75)),
        step_3_dd=float(cfg.get("step_3_dd", 0.30)),
        step_3_mult=float(cfg.get("step_3_mult", 0.50)),
    )


def compute_drawdown_pct(current_equity: float, hwm_equity: float) -> float:
    """Compute non-negative fractional drawdown from High-Water Mark (e.g. 0.12 = 12%)."""
    if hwm_equity <= 0:
        raise ValueError(f"hwm_equity must be > 0, got {hwm_equity}")
    if current_equity < 0:
        raise ValueError(f"current_equity must be >= 0, got {current_equity}")
    if current_equity >= hwm_equity:
        return 0.0
    return float((hwm_equity - current_equity) / hwm_equity)


def drawdown_risk_multiplier(
    drawdown_pct: float,
    *,
    config: DrawdownThrottleConfig | None = None,
) -> float:
    """Return automatic risk multiplier for a fractional drawdown value.

    Default schedule (calibrated for 1R = 3.0% micro-capital):
    - DD < 10%         -> 1.00x
    - 10% <= DD < 20%  -> 0.75x
    - 20% <= DD < 30%  -> 0.50x
    - DD >= 30%        -> 0.00x (hard stop: zero new entries)
    """
    if drawdown_pct < 0:
        raise ValueError(f"drawdown_pct must be >= 0, got {drawdown_pct}")
    cfg = config if config is not None else DrawdownThrottleConfig()
    if drawdown_pct < cfg.step_1_dd:
        return cfg.step_1_mult
    if drawdown_pct < cfg.step_2_dd:
        return cfg.step_2_mult
    if drawdown_pct < cfg.step_3_dd:
        return cfg.step_3_mult
    return 0.00
