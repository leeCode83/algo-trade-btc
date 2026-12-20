"""Historical BTC perpetual data collection and quality audit module."""

from algo_trade_btc.data.audit import (
    AuditResult,
    audit_all_datasets,
    audit_dataframe,
    find_missing_gaps,
)
from algo_trade_btc.data.binance_vision import (
    DataConfig,
    build_funding_url,
    build_kline_url,
    build_metrics_url,
    download_and_build_datasets,
    expand_funding_to_hourly,
    iter_days,
    iter_months,
    load_data_config,
    parse_funding_csv,
    parse_kline_csv,
    parse_metrics_csv,
)

__all__ = [
    "AuditResult",
    "DataConfig",
    "audit_all_datasets",
    "audit_dataframe",
    "build_funding_url",
    "build_kline_url",
    "build_metrics_url",
    "download_and_build_datasets",
    "expand_funding_to_hourly",
    "find_missing_gaps",
    "iter_days",
    "iter_months",
    "load_data_config",
    "parse_funding_csv",
    "parse_kline_csv",
    "parse_metrics_csv",
]
