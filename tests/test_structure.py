"""Verify baseline repository structure and secret hygiene for todo 1.1."""

import importlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_MODULES = ("data", "router", "strategies", "risk", "execution")


def test_required_modules_exist_and_import() -> None:
    for name in REQUIRED_MODULES:
        module = importlib.import_module(f"algo_trade_btc.{name}")
        assert module.__file__ is not None


def test_gitignore_blocks_env_files() -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in lines
    assert "!.env.example" in lines


def test_env_example_contains_no_private_key() -> None:
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    key_lines = [line for line in env_example if line.startswith("LIGHTER_API_PRIVATE_KEY=")]
    assert len(key_lines) == 1
    assert key_lines[0] == "LIGHTER_API_PRIVATE_KEY="
