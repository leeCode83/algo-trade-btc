"""Indicator warmup gating helpers to ensure zero trades during initial 4H bars."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import yaml

DEFAULT_CONFIG_PATH = Path("config/default.yaml")
DEFAULT_PROCESSED_DIR = Path("data/processed")
MIN_WARMUP_BARS_4H = 150


def validate_warmup_bars_4h(warmup_bars_4h: int) -> int:
    """Validate that ``warmup_bars_4h`` is an integer >= 150 (600 hours)."""
    if isinstance(warmup_bars_4h, bool) or not isinstance(warmup_bars_4h, int):
        raise ValueError(f"warmup_bars_4h must be an integer, got {warmup_bars_4h!r}")
    if warmup_bars_4h < MIN_WARMUP_BARS_4H:
        raise ValueError(
            f"warmup_bars_4h must be >= {MIN_WARMUP_BARS_4H} "
            f"(>= {MIN_WARMUP_BARS_4H * 4} hours), got {warmup_bars_4h}"
        )
    return warmup_bars_4h


def load_warmup_bars_4h(config_path: Path = DEFAULT_CONFIG_PATH) -> int:
    """Load and validate ``data.warmup_bars_4h`` from YAML config."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    value = (raw.get("data") or {}).get("warmup_bars_4h")
    if value is None:
        raise ValueError(f"data.warmup_bars_4h is missing in config file: {config_path}")
    return validate_warmup_bars_4h(value)


def _require_utc_timestamps(df: pd.DataFrame, name: str) -> pd.Series:
    if "timestamp" not in df.columns:
        raise ValueError(f"{name} is missing required 'timestamp' column")
    ts = df["timestamp"]
    tz = getattr(ts.dt, "tz", None)
    if tz is None or str(tz) != "UTC":
        raise ValueError(f"{name} timestamps must use UTC timezone, got {tz!r}")
    return ts


def compute_warmup_end_timestamp(df_4h: pd.DataFrame, warmup_bars_4h: int) -> pd.Timestamp:
    """Return the first tradable UTC 4H timestamp after ``warmup_bars_4h`` bars complete."""
    bars = validate_warmup_bars_4h(warmup_bars_4h)
    ts = _require_utc_timestamps(df_4h, "df_4h").sort_values().reset_index(drop=True)
    if len(ts) <= bars:
        raise ValueError(
            f"Insufficient 4H bars for warmup: need > {bars} bars, got {len(ts)}"
        )
    # Bars 0..(bars - 1) are reserved exclusively for indicator warmup.
    return pd.Timestamp(ts.iloc[bars])


def mark_warmup(df: pd.DataFrame, warmup_end: pd.Timestamp) -> pd.DataFrame:
    """Return a copy of ``df`` with boolean ``is_warmup`` column."""
    ts = _require_utc_timestamps(df, "df")
    result = df.copy()
    result["is_warmup"] = ts < warmup_end
    return result


def filter_tradable_bars(df: pd.DataFrame, warmup_end: pd.Timestamp) -> pd.DataFrame:
    """Return only bars strictly at or after ``warmup_end`` (0 warmup trades allowed)."""
    ts = _require_utc_timestamps(df, "df")
    return df.loc[ts >= warmup_end].copy().reset_index(drop=True)


def main() -> None:
    """Verify warmup gating across local 4H, 1H, and 15m Parquet datasets."""
    warmup_bars_4h = load_warmup_bars_4h()
    df_4h = pd.read_parquet(DEFAULT_PROCESSED_DIR / "btcusdt_perp_4h.parquet")
    df_1h = pd.read_parquet(DEFAULT_PROCESSED_DIR / "btcusdt_perp_1h.parquet")
    df_15m = pd.read_parquet(DEFAULT_PROCESSED_DIR / "btcusdt_perp_15m.parquet")

    warmup_end = compute_warmup_end_timestamp(df_4h, warmup_bars_4h)
    warmup_hours = (warmup_end - df_4h["timestamp"].min()).total_seconds() / 3600.0
    print(
        f"warmup_bars_4h={warmup_bars_4h} warmup_hours={int(warmup_hours)} "
        f"warmup_end={warmup_end.isoformat()}"
    )
    for label, frame in (("4h", df_4h), ("1h", df_1h), ("15m", df_15m)):
        marked = mark_warmup(frame, warmup_end)
        tradable = filter_tradable_bars(frame, warmup_end)
        warmup_count = int(marked["is_warmup"].sum())
        leaked = int((tradable["timestamp"] < warmup_end).sum())
        print(
            f"{label}: total={len(frame)} warmup_bars={warmup_count} "
            f"tradable_bars={len(tradable)} warmup_trades_allowed={leaked}"
        )


if __name__ == "__main__":
    main()
