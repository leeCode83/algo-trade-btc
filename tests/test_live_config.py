"""Offline unit tests for the live engine YAML config loader (todo Group 7)."""

from pathlib import Path

import pytest

from algo_trade_btc.live.config import load_live_config, resolve_ws_url


def _write_config(tmp_path: Path, live_section: str) -> Path:
    config_path = tmp_path / "default.yaml"
    config_path.write_text(f"mode: DRY_RUN\n{live_section}", encoding="utf-8")
    return config_path


def test_load_full_live_section(tmp_path):
    config_path = _write_config(
        tmp_path,
        "\n".join(
            [
                "live:",
                "  ws_ping_interval_s: 45",
                "  ws_reconnect_delay_s: 2",
                "  rest_max_requests_per_min: 30",
                "  paper_initial_equity_usdc: 250.0",
                "  state_db_path: data/live/paper.db",
                "  otoco_attach_timeout_s: 2",
                "  chaser:",
                "    max_slippage_pct: 0.0004",
                "    max_replace_count: 3",
                "    replace_delay_s: 6",
                "    timeout_minutes: 25",
                "  guardrails:",
                "    liq_warn_pct: 0.12",
                "    liq_reduce_pct: 0.06",
                "    liq_close_pct: 0.03",
                "",
            ]
        ),
    )

    config = load_live_config(config_path)
    assert config.ws_ping_interval_s == pytest.approx(45.0)
    assert config.ws_reconnect_delay_s == pytest.approx(2.0)
    assert config.rest_max_requests_per_min == 30
    assert config.paper_initial_equity_usdc == pytest.approx(250.0)
    assert config.state_db_path == Path("data/live/paper.db")
    assert config.otoco_attach_timeout_s == pytest.approx(2.0)
    assert config.chaser.max_slippage_pct == pytest.approx(0.0004)
    assert config.chaser.max_replace_count == 3
    assert config.chaser.replace_delay_s == pytest.approx(6.0)
    assert config.chaser.timeout_minutes == pytest.approx(25.0)
    assert config.guardrails.liq_warn_pct == pytest.approx(0.12)


def test_missing_section_falls_back_to_safe_defaults(tmp_path):
    config_path = _write_config(tmp_path, "market:\n  symbol: BTC\n")

    config = load_live_config(config_path)
    assert config.ws_ping_interval_s == pytest.approx(60.0)
    assert config.rest_max_requests_per_min == 45
    assert config.chaser.max_slippage_pct == pytest.approx(0.0005)
    assert config.guardrails.margin_block_pct == pytest.approx(0.80)
    assert config.state_db_path == Path("data/live/state.db")


@pytest.mark.parametrize(
    ("key", "bad_value"),
    [
        ("ws_ping_interval_s", "120"),  # ceiling 90
        ("ws_reconnect_delay_s", "10"),  # ceiling 5
        ("rest_max_requests_per_min", "60"),  # ceiling 45
        ("otoco_attach_timeout_s", "5"),  # ceiling 3
    ],
)
def test_safety_ceilings_are_enforced(tmp_path, key, bad_value):
    config_path = _write_config(tmp_path, f"live:\n  {key}: {bad_value}\n")

    with pytest.raises(ValueError, match=key):
        load_live_config(config_path)


@pytest.mark.parametrize(
    ("key", "bad_value"),
    [
        ("max_slippage_pct", "0.001"),  # ceiling 0.0005
        ("max_replace_count", "6"),  # ceiling 5
        ("replace_delay_s", "2"),  # floor 5
    ],
)
def test_chaser_limits_are_enforced(tmp_path, key, bad_value):
    config_path = _write_config(tmp_path, f"live:\n  chaser:\n    {key}: {bad_value}\n")

    with pytest.raises(ValueError, match=key):
        load_live_config(config_path)


def test_guardrail_ordering_is_enforced(tmp_path):
    config_path = _write_config(
        tmp_path,
        "\n".join(
            [
                "live:",
                "  guardrails:",
                "    liq_warn_pct: 0.03",  # warn must be above reduce/close
                "    liq_reduce_pct: 0.05",
                "    liq_close_pct: 0.02",
                "",
            ]
        ),
    )

    with pytest.raises(ValueError, match="ordered"):
        load_live_config(config_path)


def test_resolve_ws_url_derives_from_base_url():
    assert resolve_ws_url("https://testnet.zklighter.elliot.ai") == (
        "wss://testnet.zklighter.elliot.ai/stream"
    )
    assert (
        resolve_ws_url("https://testnet.zklighter.elliot.ai", "wss://api.testnet.lighter.xyz")
        == "wss://api.testnet.lighter.xyz"
    )


def test_resolve_ws_url_requires_base_url_when_unset():
    with pytest.raises(ValueError, match="base_url"):
        resolve_ws_url("", "")
