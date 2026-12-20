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
from algo_trade_btc.data.splits import (
    build_split_config,
    compute_outer_split,
    generate_purged_walk_forward_folds,
    load_split_config,
    validate_split_config,
)
from algo_trade_btc.data.warmup import (
    MIN_WARMUP_BARS_4H,
    compute_warmup_end_timestamp,
    filter_tradable_bars,
    load_warmup_bars_4h,
    mark_warmup,
    validate_warmup_bars_4h,
)

__all__ = [
    "MIN_WARMUP_BARS_4H",
    "AuditResult",
    "DataConfig",
    "audit_all_datasets",
    "audit_dataframe",
    "build_funding_url",
    "build_kline_url",
    "build_metrics_url",
    "build_split_config",
    "compute_outer_split",
    "compute_warmup_end_timestamp",
    "download_and_build_datasets",
    "expand_funding_to_hourly",
    "filter_tradable_bars",
    "find_missing_gaps",
    "generate_purged_walk_forward_folds",
    "iter_days",
    "iter_months",
    "load_data_config",
    "load_split_config",
    "load_warmup_bars_4h",
    "mark_warmup",
    "parse_funding_csv",
    "parse_kline_csv",
    "parse_metrics_csv",
    "validate_split_config",
    "validate_warmup_bars_4h",
]
