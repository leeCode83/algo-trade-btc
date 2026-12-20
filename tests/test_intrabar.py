"""Offline unit tests for pessimistic intra-bar SL/TP resolution (todo 3.2)."""

import pytest

from algo_trade_btc.backtest.intrabar import resolve_intrabar_exit


def test_long_ambiguous_both_hit_chooses_sl() -> None:
    reason, price = resolve_intrabar_exit(
        side="LONG", bar_open=100.0, bar_high=112.0, bar_low=94.0, stop_loss=95.0, take_profit=110.0
    )
    assert (reason, price) == ("SL", 95.0)


def test_short_ambiguous_both_hit_chooses_sl() -> None:
    reason, price = resolve_intrabar_exit(
        side="SHORT",
        bar_open=100.0,
        bar_high=106.0,
        bar_low=88.0,
        stop_loss=105.0,
        take_profit=90.0,
    )
    assert (reason, price) == ("SL", 105.0)


def test_long_sl_only() -> None:
    assert resolve_intrabar_exit(
        side="LONG", bar_open=100.0, bar_high=104.0, bar_low=94.0, stop_loss=95.0, take_profit=110.0
    ) == ("SL", 95.0)


def test_long_tp_only() -> None:
    assert resolve_intrabar_exit(
        side="LONG", bar_open=100.0, bar_high=111.0, bar_low=96.0, stop_loss=95.0, take_profit=110.0
    ) == ("TP", 110.0)


def test_short_sl_only() -> None:
    assert resolve_intrabar_exit(
        side="SHORT",
        bar_open=100.0,
        bar_high=106.0,
        bar_low=96.0,
        stop_loss=105.0,
        take_profit=90.0,
    ) == ("SL", 105.0)


def test_short_tp_only() -> None:
    assert resolve_intrabar_exit(
        side="SHORT",
        bar_open=100.0,
        bar_high=103.0,
        bar_low=89.0,
        stop_loss=105.0,
        take_profit=90.0,
    ) == ("TP", 90.0)


def test_gap_through_open_fills_at_open() -> None:
    assert resolve_intrabar_exit(
        side="LONG", bar_open=92.0, bar_high=112.0, bar_low=91.0, stop_loss=95.0, take_profit=110.0
    ) == ("SL", 92.0)
    assert resolve_intrabar_exit(
        side="SHORT",
        bar_open=108.0,
        bar_high=110.0,
        bar_low=88.0,
        stop_loss=105.0,
        take_profit=90.0,
    ) == ("SL", 108.0)


def test_neither_hit_returns_none() -> None:
    assert resolve_intrabar_exit(
        side="LONG", bar_open=100.0, bar_high=105.0, bar_low=97.0, stop_loss=95.0, take_profit=110.0
    ) == (None, None)


def test_invalid_bar_or_levels_raise() -> None:
    with pytest.raises(ValueError, match="bar_high"):
        resolve_intrabar_exit(
            side="LONG",
            bar_open=100.0,
            bar_high=90.0,
            bar_low=95.0,
            stop_loss=92.0,
            take_profit=110.0,
        )
    with pytest.raises(ValueError, match="LONG requires"):
        resolve_intrabar_exit(
            side="LONG",
            bar_open=100.0,
            bar_high=105.0,
            bar_low=95.0,
            stop_loss=110.0,
            take_profit=95.0,
        )
