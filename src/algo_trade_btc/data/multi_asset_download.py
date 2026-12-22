"""Download ETHUSDT and SOLUSDT perpetual datasets for todo 3.3 multi-asset test."""

from __future__ import annotations

import asyncio
from dataclasses import replace

from algo_trade_btc.data.binance_vision import download_and_build_datasets, load_data_config

MULTI_ASSET_SYMBOLS: tuple[str, ...] = ("ETHUSDT", "SOLUSDT")


def main() -> None:
    """Download 1h, 4h, and funding_1h archives for ETHUSDT and SOLUSDT."""
    base_cfg = load_data_config()
    for symbol in MULTI_ASSET_SYMBOLS:
        cfg = replace(base_cfg, symbol=symbol, timeframes=("1h", "4h"))
        summary = asyncio.run(download_and_build_datasets(cfg, include_metrics=False))
        print(f"=== {symbol} DOWNLOAD SUMMARY ===")
        for key, stats in summary["download_stats"].items():
            print(f"  {key}: {stats}")
        for item in summary["datasets"]:
            print(
                f"  {item['name']}: rows={item['rows']} start={item['start']} "
                f"end={item['end']} days={item['days']} has_2022={item['has_2022']}"
            )


if __name__ == "__main__":
    main()
