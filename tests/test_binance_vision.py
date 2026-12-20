"""Offline unit tests for Binance Vision URL builders and CSV parsers (todo 2.1)."""

from datetime import date

import pytest

from algo_trade_btc.data.binance_vision import (
    build_funding_url,
    build_kline_url,
    build_metrics_url,
    expand_funding_to_hourly,
    iter_days,
    iter_months,
    parse_funding_csv,
    parse_kline_csv,
    parse_metrics_csv,
)


def test_url_builders_match_binance_vision_layout() -> None:
    assert build_kline_url("BTCUSDT", "15m", 2022, 6) == (
        "https://data.binance.vision/data/futures/um/monthly/klines/"
        "BTCUSDT/15m/BTCUSDT-15m-2022-06.zip"
    )
    assert build_funding_url("BTCUSDT", 2022, 6) == (
        "https://data.binance.vision/data/futures/um/monthly/fundingRate/"
        "BTCUSDT/BTCUSDT-fundingRate-2022-06.zip"
    )
    assert build_metrics_url("BTCUSDT", date(2022, 6, 5)) == (
        "https://data.binance.vision/data/futures/um/daily/metrics/"
        "BTCUSDT/BTCUSDT-metrics-2022-06-05.zip"
    )


def test_parse_kline_csv_with_and_without_header() -> None:
    row = (
        "1640995200000,46216.9,46500.0,46100.0,46400.5,123.45,"
        "1640996099999,5720000.0,500,60.0,2780000.0,0\n"
    )
    header = (
        "open_time,open,high,low,close,volume,close_time,quote_volume,"
        "count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
    )

    df_no_header = parse_kline_csv(row.encode("utf-8"))
    df_with_header = parse_kline_csv((header + row).encode("utf-8"))

    assert len(df_no_header) == 1
    assert len(df_with_header) == 1
    assert df_no_header["close"].iloc[0] == pytest.approx(46400.5)
    assert df_with_header["timestamp"].iloc[0] == df_no_header["timestamp"].iloc[0]
    assert str(df_no_header["timestamp"].dt.tz) == "UTC"


def test_parse_kline_csv_handles_microsecond_timestamps() -> None:
    row = (
        "1735689600000000,93000.0,93100.0,92900.0,93050.0,10.0,"
        "1735690499999999,930500.0,100,5.0,465250.0,0\n"
    )
    df = parse_kline_csv(row.encode("utf-8"))
    assert df["timestamp"].iloc[0].year == 2025
    assert df["timestamp"].iloc[0].month == 1
    assert df["timestamp"].iloc[0].day == 1


def test_parse_funding_csv_and_expand_to_hourly() -> None:
    csv_bytes = (
        b"calc_time,funding_interval_hours,last_funding_rate\n"
        b"1640995200000,8,0.0008\n"
        b"1641024000000,8,-0.0004\n"
    )

    parsed = parse_funding_csv(csv_bytes)
    hourly = expand_funding_to_hourly(parsed)

    assert len(hourly) == 9
    assert hourly["funding_rate_1h"].iloc[0] == pytest.approx(0.0001)
    assert hourly["funding_rate_1h"].iloc[7] == pytest.approx(0.0001)
    assert hourly["funding_rate_1h"].iloc[8] == pytest.approx(-0.00005)
    assert str(hourly["timestamp"].dt.tz) == "UTC"


def test_parse_metrics_csv_extracts_open_interest() -> None:
    csv_bytes = (
        b"create_time,symbol,sum_open_interest,sum_open_interest_value,"
        b"count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
        b"count_long_short_ratio,sum_taker_long_short_vol_ratio\n"
        b"2022-06-05 00:00:00,BTCUSDT,85000.5,2550015000.0,1.2,1.1,1.3,0.95\n"
    )

    df = parse_metrics_csv(csv_bytes)

    assert len(df) == 1
    assert df["open_interest_btc"].iloc[0] == pytest.approx(85000.5)
    assert df["open_interest_usd"].iloc[0] == pytest.approx(2550015000.0)
    assert str(df["timestamp"].dt.tz) == "UTC"


def test_date_range_helpers_cover_multiple_years_including_2022() -> None:
    months = iter_months(date(2020, 9, 1), date(2026, 11, 30))
    days = iter_days(date(2020, 9, 1), date(2026, 11, 30))

    assert months[0] == (2020, 9)
    assert months[-1] == (2026, 11)
    assert len(months) == 75
    assert len(days) >= 1825
    assert any(d.year == 2022 for d in days)
