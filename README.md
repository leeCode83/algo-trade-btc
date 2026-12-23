# algo-trade-btc

An algorithmic trading bot for **BTC perpetual futures** (crypto derivative contracts with no expiry date) designed for the **Lighter** decentralized exchange.

The project is built with a strict **safety-first** and **anti-overfitting** pipeline: every trading rule is tested on historical data using realistic costs, conservative order fills, and out-of-sample validation before any real-money execution is allowed.

---

## Project Status

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Groups 1–5** | Repo setup, Lighter Testnet margin/spec checks, historical data pipeline, honest `T+1` backtester, risk & compounding engine, deterministic 4H regime router, and strategy modules | Complete |
| **Group 6 (6.1–6.6)** | Research validation (`80%` data): Walk-Forward, Monte Carlo (`dd95`), parameter sensitivity, `2x` slippage stress test, and experiment logging | Completed for earlier Long-only candidates; the current LONG+SHORT configuration fails Monte Carlo (6.3) and has no 6.4–6.5 run |
| **Group 6.7** | Blind **Holdout** (`20%` final data) pass/fail check | **Failed** (`4/4` looks used, `0` passed) |
| **Group 7 (7.1–7.6)** | Live execution engine: WebSocket client, bounded Post-Only chaser (`7.2` proven live on Testnet: `0` market orders, slippage cap respected, `5`-replace budget, `>= 5 s` pacing, exact 30-min deadline cancel — `trial-042`–`trial-044`), protected exits, 5 guardrails, SQLite crash recovery, DRY_RUN paper trading | `7.1`/`7.2`/`7.4` done; `7.3`/`7.5`/`7.6` wait on the engine testnet fill path (positions/fills/equity/recovery), then user-run sessions |
| **Groups 8** | 60-day micro-capital Mainnet rollout | Out of scope (blocked by 6.7) |

---

## How the Orchestrator Works (4H Market Regime Router)

Instead of running one strategy blindly in all market conditions, an **orchestrator** (called the **Regime Router**) reads the market "weather" every **4 hours (4H)** using **closed candles only** (preventing *look-ahead bias*, which is the mistake of accidentally using future price data).

### 1. The Four Market Sensors
At every closed 4H candle, [`compute_regime_sensors`](src/algo_trade_btc/router/sensors.py) calculates four indicators:
- **ATR (Average True Range) & ATR Z-Score**: Measures how volatile price swings are right now compared to the previous 50 bars (excluding the current bar so a spike does not skew its own baseline).
- **180-Day Funding Rate Percentile (`funding_pct_180d`)**: *Funding rate* is the periodic fee paid between Long (buyers) and Short (sellers) traders to keep futures prices aligned with spot prices. Extreme percentiles show when one side of the market is overly crowded.
- **ADX (Average Directional Index) + EMAs (`20 / 50 / 200`)**: *ADX* measures trend strength (0–100), while *EMAs (Exponential Moving Averages)* track the average price trend over short, medium, and long windows.
- **Choppiness Index (`chop_14`)**: Measures whether price is moving in a clean direction or bouncing sideways in a range.

### 2. Strict Priority State Machine
[`classify_regime_bar`](src/algo_trade_btc/router/state_machine.py) maps every 4H bar into **exactly one** regime in strict priority order—so two conflicting strategies can never fire at the same time:

1. **`HIGH_VOL_CHAOS`** (`ATR z-score >= 2.0` or `ATR_14 > 1.5x ATR_MA50`) $\rightarrow$ **`NO_TRADE`** (safety pause during extreme volatility).
2. **`FUNDING_EXTREME`** (`funding_pct_180d < 10%` or `> 90%`) $\rightarrow$ **`FUNDING_SQUEEZE`**.
3. **`TRENDING`** (`ADX >= 25` and `EMA20 / EMA50 / EMA200` aligned in the same direction) $\rightarrow$ **`TREND_PULLBACK`**.
4. **`RANGING`** (`ADX < 20` and `Choppiness > 61.8`) $\rightarrow$ **`MEAN_REV`**.
5. **Gray Zone** (`20 <= ADX < 25`) $\rightarrow$ Keeps the previous regime to avoid rapid back-and-forth switching (*whipsaw*).

### 3. Three-Bar Hysteresis Lock
To stop the bot from flipping strategies on brief 4-hour noise, [`step_hysteresis`](src/algo_trade_btc/router/hysteresis.py) enforces **hysteresis** (a confirmation delay): a new candidate regime must stay active for **3 consecutive closed 4H candles (12 hours)** before the active regime switches.  
*Exception:* Emergency **Stop-Loss** (automatic loss-cutting order) and **kill-switch** exits bypass hysteresis with **0-bar delay**.

---

## Trading Strategies & Data Consumed

The codebase contains a 6-module strategy registry ([`strategies/registry.py`](src/algo_trade_btc/strategies/registry.py)) and a multi-timeframe (MTF) simulation engine ([`mtf_runner.py`](src/algo_trade_btc/backtest/mtf_runner.py)) configured in [`config/default.yaml`](config/default.yaml).

The current configuration (`mtf_strategy`) trades **Long and Short** (`allow_short: true`). Short entries come only from the 1H Trend Pullback; the 4H Breakout stays Long-only (`breakout_4h.allow_short: false`). This configuration has **not** passed the Holdout gate.

### Active Strategies

| Strategy | When It Activates | Data Consumed to Open a Position | Exit & Risk Rules |
| :--- | :--- | :--- | :--- |
| **1H Trend Pullback** (`Priority 1`) | 4H Regime is `TRENDING`. **Long:** `EMA20 > EMA50 > EMA200` and `close_4H > EMA200_4H`. **Short:** `EMA20 < EMA50 < EMA200` and `close_4H < EMA200_4H` | **4H closed data:** `EMA(20/50/200)`, `close_4H`, `ATR(14)`<br>**1H closed data:** `close` inside pullback band (Long: `0.99 * EMA21` to `1.003 * EMA21`; Short: `0.997 * EMA21` to `1.01 * EMA21`), `RSI(14)` between `40–60` (momentum gauge), `volume >= 20-bar volume MA` | **SL:** `1.5x ATR(14)_4H`<br>**TP (Take-Profit):** `1.5R`<br>**Breakeven:** moves SL to entry at `+1.0R`<br>**Time Stop:** `32` 1H bars<br>**Loss Cooldown:** `8` 1H bars |
| **4H Donchian Breakout** (`Priority 2`, `breakout_4h`, Long-only) | Evaluated once per **4H candle close** (unless `HIGH_VOL_CHAOS`), with `close_4H > EMA200_4H` | **4H closed data:** `close_4H > donchian_high_4h` (highest high of the previous 20 closed 4H bars, shifted by 1 bar), `EMA20_4H >= EMA50_4H`, `ATR(14)_4H` | **SL:** `2.0x ATR(14)_4H`<br>**TP:** `1.5R`<br>**Breakeven:** moves SL to entry at `+1.0R`<br>**Time Stop:** `48` 1H bars |

### Disabled / Discarded Strategies
Two additional strategy families exist in the codebase and config, but are currently **disabled** (`enabled: false`) after failing research validation:
- **1H Mean Reversion (`mean_rev_1h`)**: Looks for oversold/overbought bounces during `RANGING` regimes using 1H `RSI(14)` (`< 30` Long, `> 70` Short) and a `1%` price stretch away from `EMA(21)`. *Discarded after `trial-021` hurt Profit Factor and 2023 returns.*
- **1H Funding Squeeze (`funding_squeeze_1h`)**: Trades against crowded positioning during `FUNDING_EXTREME` regimes (`funding_pct_180d < 10%` or `> 90%`) when 1H price crosses `EMA(20)`/`EMA(21)`. *Discarded after `trial-022` dropped Profit Factor to `1.23` and Win Rate to `45.55%`.*

---

## Current Training & Validation Results

All research tests use historical **Binance Vision `BTCUSDT` perpetual futures** data (`15m`, `1h`, `4h`, plus hourly funding rates) from `2020-09-01` to `2026-11-30`.  
The first `150` 4H bars (`600` hours) are reserved for indicator **warmup** (0 trades allowed). The remaining timeline is split chronologically (no shuffling) into:
- **Research Split (`80%`):** `2020-09-26` to `2025-09-05`
- **Blind Holdout Split (`20%`):** `2025-09-05` to `2026-11-30`

### Honest Backtest Assumptions
- **Strict `T+1` Execution:** Signals are calculated on a closed candle and entered on the next bar's `open` using passive **Post-Only** limit-fill simulation (`touch_limit` with a `1 bps` buffer, where `1 bps = 0.01%`).
- **Pessimistic Intra-Bar Rule:** If both Stop-Loss and Take-Profit are touched inside the same candle, the simulator assumes **Stop-Loss hit first**.
- **Costs:** `0.00%` maker/taker fee (matching Lighter Standard), `3 bps` (`0.03%`) taker slippage (price difference between expected and actual fill) on SL/time-stop exits, `300 ms` latency model, and full historical hourly funding payments.
- **Risk Unit (`1R`):** `3.0%` of account capital risked per trade (trials up to `trial-029` used `0.5%`).

### Current Configuration Results (LONG+SHORT, `trial-039` / `trial-040`)

| Validation Check | Key Metrics Observed | Status |
| :--- | :--- | :--- |
| **Full Research 80%** (`trial-039`) | `509` trades (`359` Long, `150` Short), Win Rate **`46.95%`**, Net Return **`+64.57R`**, Gross `+73.75R`, Funding `-4.63R`, Slippage `-4.55R`, Exposure `29.08%`, positive in **`6/6`** years (2020–2025) | **Passed** direction-balance check (6.1) |
| **Compounded equity** (`trial-039`, `100 USDC` start) | Final equity **`347.80 USDC`**, CAGR `28.68%`, Max Drawdown `18.48%` | Informational |
| **Purged Walk-Forward** (`trial-039`, 15 rolling folds: 12m train $\rightarrow$ 3m val, 24h purge gap) | Validation aggregate (`386` trades): **`+44.47R`**, **Expectancy** (average `R` per trade) **`+0.1152R`**, **Profit Factor** (gross wins $\div$ gross losses) **`1.3276`**, **Sharpe Ratio** (risk-adjusted return) **`1.198`**, **Calmar Ratio** (annual return $\div$ max drawdown) **`1.7215`**, **Max Drawdown** (largest peak-to-trough drop) **`20.66%`**, positive folds **`11/15` (`73.33%`)** | **Passed** (7/7 gates) |
| **Monte Carlo (`1,000` shuffles)** (`trial-039`) | 95th-percentile Max Drawdown (**`dd95`**) = **`35.62%`** (limit: `<= 30%`); the run suggests lowering `1R` to about `2.1%` | **Failed** |
| **Parameter Sensitivity and `2x` Slippage Stress Test** | Last run on the Long-only candidate `trial-033` (`trial-036`, `trial-035`), which both passed | **Not run** for LONG+SHORT |
| **Blind Holdout (`20%`)** (`trial-040`) | `129` trades, **`-0.26R`**, Win Rate `41.09%`, Profit Factor `0.9952`, Sharpe `-0.0207`, Max Drawdown `34.26%` | **Failed** |

### Holdout History (`4 / 4` looks used)

| Look | Trial | Candidate | `1R` | Trades | Net | Win Rate | Profit Factor | Max Drawdown | Result |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `trial-014` | LONG+SHORT baseline, TP `3.0R` | `0.5%` | `159` | `-0.31R` | Not logged | `0.9954` | `7.85%` | **Failed** |
| 2 | `trial-037` | Long-only, TP `1.25R` | `3.0%` | `71` | `-5.86R` | `52.11%` | `0.8286` | `26.77%` | **Failed** |
| 3 | `trial-038` | Long-only, TP `1.5R` | `3.0%` | `67` | `-6.41R` | `35.82%` | `0.7903` | `25.25%` | **Failed** |
| 4 | `trial-040` | LONG+SHORT, TP `1.5R` | `3.0%` | `129` | `-0.26R` | `41.09%` | `0.9952` | `34.26%` | **Failed** |

No candidate has passed the Holdout gate, and the approved quota (`max_total_looks = 4`) is exhausted. This Holdout period must not be used to select further candidates.

---

## Live Trading Flow on Lighter (Target Production Architecture)

Once a frozen candidate passes the Holdout gate (Group 6.7) and Groups 7–8 are implemented, live trading on **Lighter** will follow this automated loop:

```mermaid
flowchart TD
    S["Startup & Safety Read-Back (.env, market specs, Isolated Margin 5x default / <= 8x cap, SQLite state)"]
    W["WebSocket Stream (live candles + market_stats, ping <= 90s, REST <= 45 req/min)"]
    R["4H Regime Router (4 sensors -> priority state machine -> 3-bar hysteresis lock)"]
    ST["Strategy Evaluation (1H Trend Pullback or 4H Donchian Breakout)"]
    RK["Risk & Capital Gate (1R = 3.0%, <= 50% margin share, liq buffer >= 2x SL, daily limits, HWM ratchet, drawdown throttle)"]
    EX["Bounded Post-Only Chaser (maker limit entry, max 5 replaces, 0 market entries)"]
    OT["Grouped OTOCO Orders (Stop-Loss on markPrice + Take-Profit, both reduceOnly=True)"]
    GR["5 Continuous Position Guardrails + SQLite Persistence + Telegram Alerts"]

    S --> W
    W -->|"On every closed 1H / 4H bar"| R
    R --> ST
    ST --> RK
    RK -->|"Approved"| EX
    EX -->|"Within <= 3s of fill"| OT
    OT --> GR
```

1. **Startup & Account Guardrails**: Reads API keys strictly from `.env`, fetches live BTC market decimals from `/api/v1/orderBookDetails`, and verifies via API read-back that the dedicated bot sub-account is locked to **Isolated Margin** (`marginMode = 1`, meaning only the margin assigned to that trade is at risk) with leverage at `5x` by default (Long and Short) and dynamic `L_optimal` hard-capped at `<= 8x`.
2. **Real-Time Data (`WsClient`)**: Streams live candles and `market_stats` over WebSocket with automatic reconnect (`<= 5s`) and REST rate-limit protection (`<= 45 req/min`, safely below Lighter Standard's `60 req/min` limit).
3. **Signal & Risk Sizing**: On each closed bar, the Regime Router and active strategies check for an entry. Before any order is sent, the risk engine enforces `1R` position sizing (`3.0%` capital), max `50%` free-balance margin usage, liquidation distance `>= 2.0x` SL distance, daily trade/loss limits (`5` trades/24h, `6%` daily loss cooldown), **HWM (High-Water Mark) Ratchet** compounding (`40%` profit reserved above peak), and a **Drawdown Throttle** that cuts risk from `10%` drawdown and halts new trades at `>= 30%`.
4. **Maker Entry & Protected Exits**: Enters exclusively with **Post-Only** limit orders (so the bot acts as a *maker* and pays `0%` fee, never a market order), chasing price safely with strict limits (`<= 0.05%` max slippage, `<= 5` replaces, `2` x `15m` bar timeout). Upon fill, it attaches `reduceOnly = True` Stop-Loss (`markPrice` trigger) and Take-Profit orders within `<= 3` seconds.
5. **Five Position Guardrails & Crash Recovery**: Monitors `liq_proximity` (reduce/close near liquidation), `no_tpsl` (60s scan to ensure SL/TP exist), `margin_usage` (`> 80%` block), `funding_bleed` (trim if funding exceeds `33%` of `1R`), and `stale_order` cleanup. State is saved in **SQLite** for `<= 10s` crash recovery, with **Telegram** notifications.
6. **Staged Rollout**: **30+ days** on Lighter Testnet (`>= 20` trades, `>= 70%` maker fill rate) $\rightarrow$ **60+ days** on Mainnet with micro-capital (`<= 5%` of risk capital) $\rightarrow$ gradual scaling (`+25%` to `+50%` per stage) protected by an automatic circuit breaker.

---

## Repository Structure

```text
├── config/
│   ├── default.yaml          # Mode (DRY_RUN), risk caps, backtest costs, strategy & router params
│   └── splits.yaml           # Locked 80/20 Research/Holdout dates & 15 Walk-Forward folds
├── docs/
│   ├── laporan-riset-bot-btc-lighter.md
│   ├── todo-dev-algo-trade.md # Quantitative Go/No-Go checklist (Groups 1–8)
│   └── todo-optimasi.md       # Optimization checklist (3% 1R, dynamic leverage, Holdout checks)
├── experiments/
│   └── log.jsonl             # Persistent audit log of all backtest & validation trials
├── src/algo_trade_btc/
│   ├── data/                 # Binance Vision ingestion, quality audit, warmup, splits
│   ├── router/               # 4H market sensors, deterministic state machine, 3-bar hysteresis
│   ├── strategies/           # 6-module strategy specs & signal evaluator
│   ├── risk/                 # 1R sizing, leverage/margin limits, daily guard, HWM & DD throttle
│   ├── execution/            # Lighter market specs, integer scaling, isolated margin guard
│   ├── backtest/             # T+1 simulator, MTF runner, Walk-Forward, Monte Carlo, stress tests
│   └── live/                 # WS stream, paper/testnet brokers, engine, guardrails, runner
└── tests/                    # Automated pytest suite
```

---

## Quick Start

Requires **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/).

```bash
# 1. Install dependencies
uv sync

# 2. Configure environment variables (copy template and fill in your Lighter keys)
cp .env.example .env

# 3. Run the test suite and linter
uv run pytest
uv run ruff check
```

### Running the Bot (todo 7.6)

The execution mode comes from `EXECUTION_MODE` in `.env`:

| Mode | Behavior | Status |
| :--- | :--- | :--- |
| `DRY_RUN` (default) | **Paper trade**: live Testnet market data over WebSocket, orders simulated locally against a virtual balance | **Available now** — no private keys used, nothing is sent to the exchange |
| `TESTNET` | Real orders on Testnet through the bounded Post-Only chaser and reduceOnly SL/TP | Broker wiring complete (`live/signer.py`, `live/order_tracker.py`, `build_testnet_broker`); the engine's testnet fill path is not wired yet, so sessions still refuse at startup |
| `MAINNET` | Real money on Mainnet | **Refused at startup** — requires the Kelompok 6 Holdout gate and the Kelompok 8 micro-capital rollout |

#### 1. Paper trade (`DRY_RUN`)

Prerequisites:

- `.env` with `EXECUTION_MODE=DRY_RUN` (the default) and `LIGHTER_BASE_URL` pointing at Testnet.
- The historical seed candles under `data/processed/` (`btcusdt_perp_1h.parquet`,
  `btcusdt_perp_4h.parquet`, `btcusdt_perp_funding_1h.parquet`) from the Kelompok 2 pipeline.
- Optional: `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` in `.env` for entry/exit/guardrail alerts.

Start and stop the session whenever you like — every state change is persisted to
SQLite, so restarting resumes exactly where the previous session stopped:

```bash
uv run python -m algo_trade_btc.live.runner   # start; press Ctrl+C (or kill) to stop
```

What you will see and where things live:

- Startup prints the market spec, seed/backfill bar counts, and the current market regime.
- Virtual equity starts at `live.paper_initial_equity_usdc` (100 USDC in `config/default.yaml`).
- Session state: `data/live/state.db` (positions, orders, trades, regime/hysteresis, equity).
- Session summary: appended to `experiments/log.jsonl` with `holdout_access_count: 0`
  (paper sessions never touch the Holdout split).

#### 2. Real trading (Testnet / Mainnet)

Not runnable yet. Two gates must clear first:

1. **Engineering**: wire the engine's testnet fill path (position/fill handling,
   guardrail actions, equity read-back). The broker side is done: `build_testnet_broker`
   in `live/runner.py` assembles the Testnet-only signer, the client-order-index
   tracker, and the chaser, and passes offline integration tests. Until the engine
   path lands, setting `EXECUTION_MODE=TESTNET` fails at startup with an explicit
   message.
2. **Research**: the Holdout gate (todo 6.7) has failed `4/4` approved looks, so no
   frozen candidate is cleared for real money. Kelompok 8 (`MAINNET`, 60-day
   micro-capital rollout with `1R = 0.5%`, leverage caps, and the circuit breaker)
   stays blocked until a candidate passes.

Once both gates clear, real trading uses the same command with
`EXECUTION_MODE=TESTNET` (30+ day Testnet validation first), then
`EXECUTION_MODE=MAINNET` under the Kelompok 8 caps. Paper-trade results are
engineering validation only — they are **not** evidence of profitability.
