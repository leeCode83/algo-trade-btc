# algo-trade-btc

An algorithmic trading bot for **BTC perpetual futures** (crypto derivative contracts with no expiry date) designed for the **Lighter** decentralized exchange.

The project is built with a strict **safety-first** and **anti-overfitting** pipeline: every trading rule is tested on historical data using realistic costs, conservative order fills, and out-of-sample validation before any real-money execution is allowed.

---

## Project Status

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Groups 1–5** | Repo setup, Lighter Testnet margin/spec checks, historical data pipeline, honest `T+1` backtester, risk & compounding engine, deterministic 4H regime router, and strategy modules | Complete |
| **Group 6 (6.1–6.6)** | Research validation (`80%` data): Walk-Forward, Monte Carlo (`dd95`), parameter sensitivity, `2x` slippage stress test, and experiment logging | Complete |
| **Group 6.7** | Blind **Holdout** (`20%` final data) pass/fail check for the frozen candidate | Pending |
| **Groups 7–8** | Live Lighter execution engine (WebSocket, Post-Only chaser, 5 guardrails, SQLite crash recovery), 30-day Testnet run, and 60-day micro-capital Mainnet rollout | Planned |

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

In the current frozen production candidate (`mtf_strategy`), **Long-only** execution is enabled (`allow_short: false`) because Short variants reduced overall consistency during research.

### Active Strategies

| Strategy | When It Activates | Data Consumed to Open a Position | Exit & Risk Rules |
| :--- | :--- | :--- | :--- |
| **1H Trend Pullback** (`Priority 1`) | 4H Regime is `TRENDING` (uptrend: `EMA20 > EMA50 > EMA200`) and `close_4H > EMA200_4H` | **4H closed data:** `EMA(20/50/200)`, `close_4H`, `ATR(14)`<br>**1H closed data:** `close` inside pullback band (`0.99 * EMA21` to `1.003 * EMA21`), `RSI(14)` between `40–60` (momentum gauge), `volume >= 20-bar volume MA` | **SL:** `1.5x ATR(14)_4H`<br>**TP (Take-Profit):** `1.0R`<br>**Breakeven:** moves SL to entry at `+1.0R`<br>**Time Stop:** `32` 1H bars<br>**Loss Cooldown:** `8` 1H bars |
| **4H Donchian Breakout** (`Priority 2`, `breakout_4h`) | Evaluated once per **4H candle close** (unless `HIGH_VOL_CHAOS`), with `close_4H > EMA200_4H` | **4H closed data:** `close_4H > donchian_high_4h` (highest high of the previous 20 closed 4H bars, shifted by 1 bar), `EMA20_4H >= EMA50_4H`, `ATR(14)_4H` | **SL:** `2.0x ATR(14)_4H`<br>**TP:** `1.0R`<br>**Breakeven:** moves SL to entry at `+1.0R`<br>**Time Stop:** `48` 1H bars |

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
- **Risk Unit (`1R`):** `0.5%` of account capital risked per trade.

### Latest Frozen Candidate Results (`trial-027` – `trial-029`)

| Validation Check | Key Metrics Observed | Status |
| :--- | :--- | :--- |
| **Full Research 80%** (`trial-027`) | `401` trades (`401` Long, `0` Short), Win Rate **`57.86%`**, Net Return **`+49.16R`** (**`+24.58%`** at `0.5%` risk), Gross `+57.17R`, Funding `-5.39R`, Slippage `-2.63R`, Exposure `21.31%`, Positive in **`6/6`** years (2020–2025) | Note: `todo_6_1` direction-balance check is flagged `false` because Short trades are intentionally disabled (`allow_short: false`) |
| **Purged Walk-Forward** (`trial-027`, 15 rolling folds: 12m train $\rightarrow$ 3m val, 24h purge gap) | Validation aggregate (`293` trades): **`+35.56R`**, **Expectancy** (average `R` per trade) **`+0.1214R`**, **Profit Factor** (gross wins $\div$ gross losses) **`1.3555`**, **Sharpe Ratio** (risk-adjusted return) **`1.2366`**, **Calmar Ratio** (annual return $\div$ max drawdown) **`1.2531`**, **Max Drawdown** (largest peak-to-trough drop) **`3.78%`**, Positive folds **`10/15` (`66.67%`)** | **Passed** (7/7 gates) |
| **Monte Carlo (`1,000` shuffles)** (`trial-027`) | 95th-percentile Max Drawdown (**`dd95`**) = **`6.12%`** (limit: `<= 25%` / `30%`) | **Passed** |
| **Parameter Sensitivity** (`trial-028`, `±10%` and `±20%` shifts) | **`32 / 32` (`100%`)** parameter variants remained profitable (`Expectancy > 0R`, `PF >= 1.10`) | **Passed** |
| **Pessimistic `2x` Slippage Stress Test** (`trial-029`, `10 bps` per side + full funding) | Full Research Net **`+23.75R`** (`+11.87%`, `410` trades); Validation Expectancy **`+0.0518R`**, Profit Factor **`1.1419`** | **Passed** |
| **Blind Holdout (`20%`)** | Baseline bidirectional `trial-014` failed (`-0.31R` / `-0.15%`). Per written override (`2026-12-21`), up to `3` post-revision Holdout checks (`M1–M3`) are permitted for frozen candidates passing Research gates. | **Pending** |

---

## Live Trading Flow on Lighter (Target Production Architecture)

Once the frozen candidate passes the Holdout gate (Group 6.7) and Groups 7–8 are implemented, live trading on **Lighter** will follow this automated loop:

```mermaid
flowchart TD
    S["Startup & Safety Read-Back (.env, market specs, Isolated Margin <= 3x/5x, SQLite state)"]
    W["WebSocket Stream (live candles + market_stats, ping <= 90s, REST <= 45 req/min)"]
    R["4H Regime Router (4 sensors -> priority state machine -> 3-bar hysteresis lock)"]
    ST["Strategy Evaluation (1H Trend Pullback or 4H Donchian Breakout)"]
    RK["Risk & Capital Gate (1R = 0.5%, <= 50% margin share, liq buffer >= 2x SL, daily limits, HWM ratchet, drawdown throttle)"]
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

1. **Startup & Account Guardrails**: Reads API keys strictly from `.env`, fetches live BTC market decimals from `/api/v1/orderBookDetails`, and verifies via API read-back that the dedicated bot sub-account is locked to **Isolated Margin** (`marginMode = 1`, meaning only the margin assigned to that trade is at risk) with leverage capped at `<= 3x` (Long) and `<= 5x` (Short).
2. **Real-Time Data (`WsClient`)**: Streams live candles and `market_stats` over WebSocket with automatic reconnect (`<= 5s`) and REST rate-limit protection (`<= 45 req/min`, safely below Lighter Standard's `60 req/min` limit).
3. **Signal & Risk Sizing**: On each closed bar, the Regime Router and active strategies check for an entry. Before any order is sent, the risk engine enforces `1R` position sizing (`0.5%` capital), max `50%` free-balance margin usage, liquidation distance `>= 2.0x` SL distance, daily trade/loss limits (`5` trades/24h, `3%` daily loss cooldown), **HWM (High-Water Mark) Ratchet** compounding (`40%` profit reserved above peak), and a **Drawdown Throttle** that halts new trades at `>= 15%` drawdown.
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
│   └── todo-dev-algo-trade.md # Quantitative Go/No-Go checklist (Groups 1–8)
├── experiments/
│   └── log.jsonl             # Persistent audit log of all backtest & validation trials
├── src/algo_trade_btc/
│   ├── data/                 # Binance Vision ingestion, quality audit, warmup, splits
│   ├── router/               # 4H market sensors, deterministic state machine, 3-bar hysteresis
│   ├── strategies/           # 6-module strategy specs & signal evaluator
│   ├── risk/                 # 1R sizing, leverage/margin limits, daily guard, HWM & DD throttle
│   ├── execution/            # Lighter market specs, integer scaling, isolated margin guard
│   └── backtest/             # T+1 simulator, MTF runner, Walk-Forward, Monte Carlo, stress tests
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
