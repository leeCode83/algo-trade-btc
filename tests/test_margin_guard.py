"""Offline unit tests for isolated margin and leverage guardrails (todo 1.5)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from algo_trade_btc.execution.margin_guard import (
    HARD_MAX_LEVERAGE,
    MarginSettings,
    compute_margin_fraction,
    load_margin_settings,
    resolve_trade_margin_settings,
    validate_margin_settings,
    verify_position_margin,
)


def _account_response(positions: list[SimpleNamespace]) -> SimpleNamespace:
    return SimpleNamespace(accounts=[SimpleNamespace(positions=positions)])


def _position(
    market_id: int,
    *,
    symbol: str = "BTC",
    margin_mode: int = 1,
    initial_margin_fraction: str | int = "33.33",
) -> SimpleNamespace:
    return SimpleNamespace(
        market_id=market_id,
        symbol=symbol,
        margin_mode=margin_mode,
        initial_margin_fraction=initial_margin_fraction,
    )


def test_compute_margin_fraction_matches_lighter_formula() -> None:
    assert compute_margin_fraction(3) == 3333
    assert compute_margin_fraction(5) == 2000


def test_validate_margin_settings_accepts_isolated_within_cap() -> None:
    assert HARD_MAX_LEVERAGE == 8
    validate_margin_settings(1, 3, max_leverage=3)
    validate_margin_settings(1, 5, max_leverage=5)
    validate_margin_settings(1, 8, max_leverage=8)


def test_validate_margin_settings_rejects_cross_margin() -> None:
    with pytest.raises(ValueError, match="Isolated"):
        validate_margin_settings(0, 3)


def test_validate_margin_settings_rejects_excessive_leverage_and_15x() -> None:
    with pytest.raises(ValueError, match="safe bounds"):
        validate_margin_settings(1, 9, max_leverage=9)
    with pytest.raises(ValueError, match="safe bounds"):
        validate_margin_settings(1, 15, max_leverage=15)
    with pytest.raises(ValueError, match="safe bounds"):
        validate_margin_settings(1, 6, max_leverage=5)


def test_verify_position_margin_passes_for_isolated_3x() -> None:
    resp = _account_response([_position(4096, margin_mode=1, initial_margin_fraction="33.33")])
    result = verify_position_margin(resp, market_id=4096, max_leverage=5)
    assert result["market_id"] == 4096
    assert result["margin_mode"] == 1
    assert result["leverage"] == pytest.approx(3.0, abs=0.01)


def test_verify_position_margin_passes_for_bps_fraction() -> None:
    resp = _account_response([_position(4096, margin_mode=1, initial_margin_fraction=3333)])
    result = verify_position_margin(resp, market_id=4096, max_leverage=5)
    assert result["margin_mode"] == 1
    assert result["leverage"] == pytest.approx(3.0, abs=0.01)


def test_verify_position_margin_fails_for_cross_margin() -> None:
    resp = _account_response([_position(4096, margin_mode=0, initial_margin_fraction="33.33")])
    with pytest.raises(RuntimeError, match="margin_mode=1"):
        verify_position_margin(resp, market_id=4096, max_leverage=5)


def test_verify_position_margin_fails_for_over_leverage() -> None:
    resp = _account_response([_position(4096, margin_mode=1, initial_margin_fraction="10.00")])
    with pytest.raises(RuntimeError, match="exceeds cap"):
        verify_position_margin(resp, market_id=4096, max_leverage=5)


def test_verify_position_margin_fails_when_market_missing() -> None:
    resp = _account_response([_position(0, symbol="ETH", margin_mode=1)])
    with pytest.raises(RuntimeError, match="market_id=4096"):
        verify_position_margin(resp, market_id=4096, max_leverage=5)


def test_margin_settings_repr_hides_private_key() -> None:
    settings = MarginSettings(
        base_url="https://api.testnet.lighter.xyz",
        account_index=281474976710418,
        api_key_index=4,
        api_private_key="super-secret-value-never-log",
        symbol="BTC",
        margin_mode=1,
        leverage=3,
    )
    assert "super-secret-value-never-log" not in repr(settings)


def test_resolve_trade_margin_settings_and_reject_15x_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = MarginSettings(
        base_url="https://api.testnet.lighter.xyz",
        account_index=1,
        api_key_index=0,
        api_private_key="secret",
        symbol="BTC",
        margin_mode=1,
        leverage=5,
        max_leverage=8,
    )
    resolved_tight = resolve_trade_margin_settings(
        base, risk_fraction=0.03, sl_distance_pct=0.0102
    )
    assert resolved_tight.leverage == 8
    resolved_wide = resolve_trade_margin_settings(
        base, risk_fraction=0.03, sl_distance_pct=0.0832
    )
    assert resolved_wide.leverage == 5

    monkeypatch.setenv("LIGHTER_BASE_URL", "https://testnet.zklighter.elliot.ai")
    monkeypatch.setenv("LIGHTER_ACCOUNT_INDEX", "1")
    monkeypatch.setenv("LIGHTER_API_KEY_INDEX", "0")
    monkeypatch.setenv("LIGHTER_API_PRIVATE_KEY", "abc")

    bad_cfg = tmp_path / "bad_15x.yaml"
    bad_cfg.write_text(
        "\n".join(
            [
                "market:",
                "  symbol: BTC",
                "  margin_mode: 1",
                "risk:",
                "  max_leverage_long: 15",
                "  max_leverage_short: 5",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="HARD_MAX_LEVERAGE"):
        load_margin_settings(bad_cfg)
