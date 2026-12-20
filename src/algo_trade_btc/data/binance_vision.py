"""Binance Vision historical USD-M perpetual futures downloader and normalizer."""

from __future__ import annotations

import asyncio
import io
import zipfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pandas as pd
import yaml

BASE_URL = "https://data.binance.vision/data/futures/um"
DEFAULT_CONFIG_PATH = Path("config/default.yaml")

KLINE_COLUMNS = [
    "open_time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "close_time",
    "quote_volume",
    "count",
    "taker_buy_volume",
    "taker_buy_quote_volume",
    "ignore",
]

FUNDING_COLUMNS = ["calc_time", "funding_interval_hours", "last_funding_rate"]

METRICS_COLUMNS = [
    "create_time",
    "symbol",
    "sum_open_interest",
    "sum_open_interest_value",
    "count_toptrader_long_short_ratio",
    "sum_toptrader_long_short_ratio",
    "count_long_short_ratio",
    "sum_taker_long_short_vol_ratio",
]


@dataclass(frozen=True)
class DataConfig:
    """Externalized data collection settings loaded from YAML config."""

    symbol: str
    start_date: date
    end_date: date
    timeframes: tuple[str, ...]
    raw_dir: Path
    processed_dir: Path
    max_concurrency: int


def load_data_config(config_path: Path = DEFAULT_CONFIG_PATH) -> DataConfig:
    """Load data download settings from ``config/default.yaml``."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = raw.get("data") or {}
    symbol = str(cfg.get("symbol", "")).strip().upper()
    if not symbol:
        raise ValueError(f"data.symbol is missing in {config_path}")

    start_date = date.fromisoformat(str(cfg["start_date"]))
    end_date = date.fromisoformat(str(cfg["end_date"]))
    if start_date > end_date:
        raise ValueError(f"start_date {start_date} must be <= end_date {end_date}")

    timeframes = tuple(str(tf).strip() for tf in (cfg.get("timeframes") or ()))
    if not timeframes:
        raise ValueError(f"data.timeframes is empty in {config_path}")

    return DataConfig(
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        timeframes=timeframes,
        raw_dir=Path(str(cfg.get("raw_dir", "data/raw/binance_vision"))),
        processed_dir=Path(str(cfg.get("processed_dir", "data/processed"))),
        max_concurrency=int(cfg.get("max_concurrency", 16)),
    )


def iter_months(start_date: date, end_date: date) -> list[tuple[int, int]]:
    """Return all ``(year, month)`` pairs overlapping ``[start_date, end_date]``."""
    months: list[tuple[int, int]] = []
    year, month = start_date.year, start_date.month
    while (year, month) <= (end_date.year, end_date.month):
        months.append((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


def iter_days(start_date: date, end_date: date) -> list[date]:
    """Return every calendar date in ``[start_date, end_date]`` inclusive."""
    days: list[date] = []
    current = start_date
    while current <= end_date:
        days.append(current)
        current += timedelta(days=1)
    return days


def build_kline_url(symbol: str, timeframe: str, year: int, month: int) -> str:
    """Build monthly USD-M futures kline archive URL."""
    sym = symbol.upper()
    return (
        f"{BASE_URL}/monthly/klines/{sym}/{timeframe}/"
        f"{sym}-{timeframe}-{year:04d}-{month:02d}.zip"
    )


def build_funding_url(symbol: str, year: int, month: int) -> str:
    """Build monthly USD-M futures funding rate archive URL."""
    sym = symbol.upper()
    return f"{BASE_URL}/monthly/fundingRate/{sym}/{sym}-fundingRate-{year:04d}-{month:02d}.zip"


def build_metrics_url(symbol: str, day: date) -> str:
    """Build daily USD-M futures metrics (open interest) archive URL."""
    sym = symbol.upper()
    day_str = day.strftime("%Y-%m-%d")
    return f"{BASE_URL}/daily/metrics/{sym}/{sym}-metrics-{day_str}.zip"


def _has_header_row(csv_bytes: bytes, expected_first_col: str) -> bool:
    first_line = csv_bytes.split(b"\n", 1)[0].decode("utf-8", errors="ignore").strip()
    if not first_line:
        return False
    first_token = first_line.split(",", 1)[0].strip().strip('"').lower()
    return first_token == expected_first_col.lower()


def _normalize_epoch_to_utc(series: pd.Series) -> pd.Series:
    # Binance Vision switched some futures datasets from milliseconds (13 digits)
    # to microseconds (16 digits); detect unit from the magnitude of timestamps.
    numeric = pd.to_numeric(series, errors="raise").astype("int64")
    max_val = int(numeric.abs().max()) if len(numeric) else 0
    if max_val >= 10**17:
        unit = "ns"
    elif max_val >= 10**14:
        unit = "us"
    elif max_val >= 10**11:
        unit = "ms"
    else:
        unit = "s"
    return pd.to_datetime(numeric, unit=unit, utc=True)


def parse_kline_csv(csv_bytes: bytes) -> pd.DataFrame:
    """Parse a Binance Vision kline CSV (with or without header) into UTC DataFrame."""
    has_header = _has_header_row(csv_bytes, "open_time")
    raw = pd.read_csv(
        io.BytesIO(csv_bytes),
        header=0 if has_header else None,
        names=None if has_header else KLINE_COLUMNS,
    )
    raw.columns = [str(c).strip() for c in raw.columns]
    if "open_time" not in raw.columns:
        raw.columns = KLINE_COLUMNS[: len(raw.columns)]

    df = pd.DataFrame(
        {
            "timestamp": _normalize_epoch_to_utc(raw["open_time"]),
            "open": pd.to_numeric(raw["open"], errors="raise").astype("float64"),
            "high": pd.to_numeric(raw["high"], errors="raise").astype("float64"),
            "low": pd.to_numeric(raw["low"], errors="raise").astype("float64"),
            "close": pd.to_numeric(raw["close"], errors="raise").astype("float64"),
            "volume": pd.to_numeric(raw["volume"], errors="raise").astype("float64"),
            "quote_volume": pd.to_numeric(raw["quote_volume"], errors="raise").astype("float64"),
            "trades": pd.to_numeric(raw["count"], errors="raise").astype("int64"),
            "taker_buy_volume": pd.to_numeric(raw["taker_buy_volume"], errors="raise").astype(
                "float64"
            ),
        }
    )
    return df


def parse_funding_csv(csv_bytes: bytes) -> pd.DataFrame:
    """Parse a Binance Vision fundingRate CSV into normalized UTC settlement rows."""
    has_header = _has_header_row(csv_bytes, "calc_time")
    raw = pd.read_csv(
        io.BytesIO(csv_bytes),
        header=0 if has_header else None,
        names=None if has_header else FUNDING_COLUMNS,
    )
    raw.columns = [str(c).strip() for c in raw.columns]
    if "calc_time" not in raw.columns:
        raw.columns = FUNDING_COLUMNS[: len(raw.columns)]

    return pd.DataFrame(
        {
            "timestamp": _normalize_epoch_to_utc(raw["calc_time"]).dt.floor("h"),
            "funding_interval_hours": pd.to_numeric(
                raw["funding_interval_hours"], errors="raise"
            ).astype("int64"),
            "funding_rate_raw": pd.to_numeric(raw["last_funding_rate"], errors="raise").astype(
                "float64"
            ),
        }
    )


def expand_funding_to_hourly(funding_df: pd.DataFrame) -> pd.DataFrame:
    """Convert periodic funding settlements (typically 8h) into an hourly UTC rate grid.

    Lighter charges funding hourly on an 8h scale, so dividing each settlement rate by its
    ``funding_interval_hours`` gives an honest hourly equivalent for backtesting.
    """
    if funding_df.empty:
        return pd.DataFrame(
            columns=["timestamp", "funding_interval_hours", "funding_rate_raw", "funding_rate_1h"]
        )

    cleaned = (
        funding_df.sort_values("timestamp")
        .drop_duplicates(subset=["timestamp"], keep="last")
        .copy()
    )
    cleaned["funding_rate_1h"] = (
        cleaned["funding_rate_raw"] / cleaned["funding_interval_hours"].astype("float64")
    )

    hourly_index = pd.date_range(
        start=cleaned["timestamp"].min(),
        end=cleaned["timestamp"].max(),
        freq="1h",
        tz="UTC",
    )
    hourly = cleaned.set_index("timestamp").reindex(hourly_index).ffill().reset_index()
    hourly = hourly.rename(columns={"index": "timestamp"})
    hourly["funding_interval_hours"] = hourly["funding_interval_hours"].astype("int64")
    return hourly


def parse_metrics_csv(csv_bytes: bytes) -> pd.DataFrame:
    """Parse a Binance Vision 5-minute futures metrics CSV (including open interest)."""
    has_header = _has_header_row(csv_bytes, "create_time")
    raw = pd.read_csv(
        io.BytesIO(csv_bytes),
        header=0 if has_header else None,
        names=None if has_header else METRICS_COLUMNS,
    )
    raw.columns = [str(c).strip() for c in raw.columns]

    return pd.DataFrame(
        {
            "timestamp": pd.to_datetime(raw["create_time"], utc=True),
            "open_interest_btc": pd.to_numeric(raw["sum_open_interest"], errors="coerce").astype(
                "float64"
            ),
            "open_interest_usd": pd.to_numeric(
                raw["sum_open_interest_value"], errors="coerce"
            ).astype("float64"),
            "long_short_account_ratio": pd.to_numeric(
                raw["count_long_short_ratio"], errors="coerce"
            ).astype("float64"),
            "taker_buy_sell_ratio": pd.to_numeric(
                raw["sum_taker_long_short_vol_ratio"], errors="coerce"
            ).astype("float64"),
        }
    )


def _read_first_csv_from_zip(zip_path: Path) -> bytes:
    with zipfile.ZipFile(zip_path) as zf:
        csv_names = [name for name in zf.namelist() if name.lower().endswith(".csv")]
        if not csv_names:
            raise ValueError(f"No CSV file found inside zip archive: {zip_path}")
        return zf.read(csv_names[0])


async def _download_one(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    url: str,
    dest: Path,
    *,
    retries: int = 3,
) -> tuple[str, Path | None]:
    if dest.exists() and dest.stat().st_size > 0:
        return ("cached", dest)

    dest.parent.mkdir(parents=True, exist_ok=True)
    async with semaphore:
        for attempt in range(1, retries + 1):
            try:
                async with session.get(url) as resp:
                    if resp.status == 404:
                        return ("not_found", None)
                    resp.raise_for_status()
                    data = await resp.read()
                tmp_path = dest.with_suffix(".zip.part")
                tmp_path.write_bytes(data)
                tmp_path.replace(dest)
                return ("downloaded", dest)
            except (aiohttp.ClientError, TimeoutError):
                if attempt == retries:
                    raise
                await asyncio.sleep(0.5 * attempt)
    return ("failed", None)


async def _download_batch(
    tasks_spec: list[tuple[str, Path]],
    *,
    max_concurrency: int,
) -> tuple[list[Path], dict[str, int]]:
    semaphore = asyncio.Semaphore(max_concurrency)
    timeout = aiohttp.ClientTimeout(total=60)
    stats = {"downloaded": 0, "cached": 0, "not_found": 0, "failed": 0}
    paths: list[Path] = []

    async with aiohttp.ClientSession(timeout=timeout) as session:
        results = await asyncio.gather(
            *[_download_one(session, semaphore, url, dest) for url, dest in tasks_spec]
        )

    for status, path in results:
        stats[status] = stats.get(status, 0) + 1
        if path is not None:
            paths.append(path)

    return sorted(paths), stats


def _summarize_df(name: str, df: pd.DataFrame) -> dict[str, Any]:
    if df.empty:
        return {"name": name, "rows": 0, "start": None, "end": None, "days": 0, "has_2022": False}
    start = df["timestamp"].min()
    end = df["timestamp"].max()
    days = (end - start).total_seconds() / 86400.0
    has_2022 = bool((df["timestamp"].dt.year == 2022).any())
    return {
        "name": name,
        "rows": len(df),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": round(days, 1),
        "has_2022": has_2022,
    }


async def download_and_build_datasets(config: DataConfig) -> dict[str, Any]:
    """Download Binance Vision BTC perp archives and write normalized Parquet files."""
    config.raw_dir.mkdir(parents=True, exist_ok=True)
    config.processed_dir.mkdir(parents=True, exist_ok=True)
    sym_lower = config.symbol.lower()
    months = iter_months(config.start_date, config.end_date)
    days = iter_days(config.start_date, config.end_date)

    summary: dict[str, Any] = {"datasets": [], "download_stats": {}}

    for tf in config.timeframes:
        specs = [
            (
                build_kline_url(config.symbol, tf, y, m),
                config.raw_dir / "klines" / tf / f"{config.symbol}-{tf}-{y:04d}-{m:02d}.zip",
            )
            for y, m in months
        ]
        paths, stats = await _download_batch(specs, max_concurrency=config.max_concurrency)
        summary["download_stats"][f"klines_{tf}"] = stats
        frames = [parse_kline_csv(_read_first_csv_from_zip(p)) for p in paths]
        df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        if not df.empty:
            df = df.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(
                drop=True
            )
        out_path = config.processed_dir / f"{sym_lower}_perp_{tf}.parquet"
        df.to_parquet(out_path, index=False)
        summary["datasets"].append(_summarize_df(out_path.name, df))

    funding_specs = [
        (
            build_funding_url(config.symbol, y, m),
            config.raw_dir / "fundingRate" / f"{config.symbol}-fundingRate-{y:04d}-{m:02d}.zip",
        )
        for y, m in months
    ]
    funding_paths, funding_stats = await _download_batch(
        funding_specs, max_concurrency=config.max_concurrency
    )
    summary["download_stats"]["funding_rate"] = funding_stats
    funding_frames = [parse_funding_csv(_read_first_csv_from_zip(p)) for p in funding_paths]
    funding_raw = pd.concat(funding_frames, ignore_index=True) if funding_frames else pd.DataFrame()
    funding_1h = expand_funding_to_hourly(funding_raw)
    funding_out = config.processed_dir / f"{sym_lower}_perp_funding_1h.parquet"
    funding_1h.to_parquet(funding_out, index=False)
    summary["datasets"].append(_summarize_df(funding_out.name, funding_1h))

    metrics_specs = [
        (
            build_metrics_url(config.symbol, d),
            config.raw_dir / "metrics" / f"{config.symbol}-metrics-{d.strftime('%Y-%m-%d')}.zip",
        )
        for d in days
    ]
    metrics_paths, metrics_stats = await _download_batch(
        metrics_specs, max_concurrency=config.max_concurrency
    )
    summary["download_stats"]["metrics_oi"] = metrics_stats
    metrics_frames = [parse_metrics_csv(_read_first_csv_from_zip(p)) for p in metrics_paths]
    oi_5m = pd.concat(metrics_frames, ignore_index=True) if metrics_frames else pd.DataFrame()
    if not oi_5m.empty:
        oi_5m = (
            oi_5m.sort_values("timestamp")
            .drop_duplicates(subset=["timestamp"])
            .reset_index(drop=True)
        )
    oi_5m_out = config.processed_dir / f"{sym_lower}_perp_open_interest_5m.parquet"
    oi_5m.to_parquet(oi_5m_out, index=False)
    summary["datasets"].append(_summarize_df(oi_5m_out.name, oi_5m))

    oi_1h = (
        oi_5m.set_index("timestamp").resample("1h").last().reset_index()
        if not oi_5m.empty
        else pd.DataFrame()
    )
    oi_1h_out = config.processed_dir / f"{sym_lower}_perp_open_interest_1h.parquet"
    oi_1h.to_parquet(oi_1h_out, index=False)
    summary["datasets"].append(_summarize_df(oi_1h_out.name, oi_1h))

    return summary


def main() -> None:
    """Run the configured Binance Vision download and print coverage summary."""
    config = load_data_config()
    summary = asyncio.run(download_and_build_datasets(config))
    print("=== DOWNLOAD STATS ===")
    for key, stats in summary["download_stats"].items():
        print(f"{key}: {stats}")
    print("=== DATASET COVERAGE ===")
    for item in summary["datasets"]:
        print(
            f"{item['name']}: rows={item['rows']} start={item['start']} "
            f"end={item['end']} days={item['days']} has_2022={item['has_2022']}"
        )


if __name__ == "__main__":
    main()
