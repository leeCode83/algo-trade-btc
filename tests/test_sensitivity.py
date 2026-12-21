"""Offline unit tests for todo 6.4 parameter sensitivity builder and gate."""

from dataclasses import asdict

import pytest

from algo_trade_btc.backtest.mtf_runner import load_mtf_strategy_config
from algo_trade_btc.backtest.sensitivity import (
    build_sensitivity_variants,
    evaluate_sensitivity_summary,
)


def test_build_sensitivity_variants_generates_32_oat_variants() -> None:
    base = load_mtf_strategy_config()
    base_dict = asdict(base)
    variants = build_sensitivity_variants(base)

    assert len(variants) == 32
    for v in variants:
        v_dict = asdict(v.config)
        if v.param_name.startswith("breakout_4h."):
            sub_key = v.param_name.split(".", maxsplit=1)[1]
            # Top-level parameters remain unchanged
            for k, val in base_dict.items():
                if k != "breakout_4h":
                    assert v_dict[k] == val
            # Only the single targeted breakout_4h field changes
            for k, val in base_dict["breakout_4h"].items():
                if k != sub_key:
                    assert v_dict["breakout_4h"][k] == val
            assert (
                v_dict["breakout_4h"][sub_key] != base_dict["breakout_4h"][sub_key]
                or v.perturbed_value == v.base_value
            )
        else:
            assert v_dict["breakout_4h"] == base_dict["breakout_4h"]
            for k, val in base_dict.items():
                if k not in ("breakout_4h", v.param_name):
                    assert v_dict[k] == val


def test_evaluate_sensitivity_summary_enforces_75_pct_threshold() -> None:
    pass_rows = [{"passed": True}] * 24 + [{"passed": False}] * 8
    s_pass = evaluate_sensitivity_summary(pass_rows)
    assert s_pass["passed"] is True
    assert s_pass["pass_rate_pct"] == pytest.approx(75.0)

    fail_rows = [{"passed": True}] * 23 + [{"passed": False}] * 9
    s_fail = evaluate_sensitivity_summary(fail_rows)
    assert s_fail["passed"] is False
    assert s_fail["pass_rate_pct"] == pytest.approx(71.88)
