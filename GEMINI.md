# Project Guide: `algo-trade-btc`

BTC perpetual futures algorithmic trading bot (Long & Short) targeting **Lighter**. Keep this file authoritative, concise, and free of duplicated specs.

## Context Pointers

Load these project files on demand rather than restating them here:
- `docs/todo-dev-algo-trade.md` — Read when choosing the next task, checking numeric Go/No-Go targets, or marking a phase item `[x]`.
- `docs/laporan-riset-bot-btc-lighter.md` — Read when implementing Lighter API/SDK details, risk/compounding formulas, the deterministic regime router, strategy blueprints, or validation rules.

## Communication with the User

- Reply and ask questions in **simple, beginner-friendly Indonesian** understandable by someone who only knows the surface level of this project or trading.
- Keep each prose explanation to **at most 3 sentences**, or use **bullet points** instead.
- Briefly define any trading or engineering term in plain words on first use.
- When facing an important design choice or trade-off, state a clear recommendation first and present clickable choices (`ask_question`) instead of guessing silently.

## Autonomy & Approval Gates

- **Proceed autonomously**: edit code/config/docs, run local tests and linters, and create local `git commit`s.
- **Stop and ask approval first**: `git push`, deleting files, or any call to live Lighter APIs (both Testnet and Mainnet).

## Workflow & Experiment Discipline

- Follow the phase order in `docs/todo-dev-algo-trade.md` (Groups 1–8) as the primary roadmap; skip ahead only when the user explicitly asks for a quick experiment.
- Mark a todo item `[x]` only after running a check that proves its exact numeric target is met.
- Append every backtest run (trial ID, timestamp, data split, parameter set, and core metrics) to a persistent experiment log so every trial stays auditable.

## Toolchain & Code Craft

- **Stack**: Python `3.11+`, managed and run with **`uv`**, tested with **`pytest`**, and checked/formatted with **`ruff`**.
- **KISS / SRP / DRY sweet spot**: favor clear, straightforward code over clever abstractions; give each module and function one clear responsibility; extract shared helpers only when logic genuinely repeats without hurting readability.
- **Externalized config**: keep all tunable values (risk fractions, leverage caps, indicator periods, regime thresholds, split dates) in YAML/JSON config files rather than hardcoding them in logic.
- **Purposeful comments**: add brief "why" comments on trading, risk, or accounting formulas to explain the domain reason; omit comments that only repeat what the code says.
- **Diagnostic error handling**: fail loudly with clear context (module/function, operation, key inputs/state, and root cause) and structured logs so every failure points directly to its location and reason; never silence errors with bare `except: pass`.

## Non-Negotiable Trading Safety Guardrails

Apply these invariants unless the user gives an explicit written override:
- **Safe default mode**: default execution mode to `DRY_RUN` (or `TESTNET` during explicit testing); enable `MAINNET` only via explicit config plus user confirmation.
- **Margin & leverage caps**: enforce Isolated Margin (`marginMode = 1`) and leverage ceilings (`5x` default for Long and Short; dynamic `L_optimal` hard-capped at `<= 8x`) in code, verified by API read-back before opening positions.
- **Exit protection**: set `reduceOnly = True` on all Stop-Loss and Take-Profit orders; execute Stop-Loss and kill-switch checks immediately (`0` hysteresis).
- **Honest simulation**: every backtest enforces `T+1` execution (`0` look-ahead), conservative intra-bar ordering (SL before TP when ambiguous), hourly funding payments, and realistic slippage.
- **Holdout integrity**: keep the final `20%` Holdout split isolated from parameter selection; per explicit written user override (2026-12-21), allow up to `3` post-revision Holdout checks (`M1–M3`, `max_total_looks = 4` including baseline `trial-014`) strictly as pass/fail gates for frozen candidates that already pass Research targets (`P1–P5`).
- **Secret hygiene**: load API private keys and tokens exclusively from `.env` (listed in `.gitignore`); confirm `0` secrets are staged before committing.

## Git & Commit Protocol

- Commit every completed change as an **atomic commit**: strictly **1 topic per commit**.
- Before every commit (once Python code exists), verify `uv run pytest` (`0` failures) and `uv run ruff check` (`0` errors).
- Write every commit message in **English** with this exact structure:

```text
<One clear imperative summary sentence for this single topic>

- <Concrete change detail 1>
- <Concrete change detail 2>
```
