# Trading Strategy Backtest Platform

A Python backtesting platform for equity and options strategies. Prices are fetched from [Polygon.io](https://polygon.io) and persisted in a MySQL database (AWS RDS compatible). Strategies consume historical bars bar-by-bar and emit buy/sell signals; a rich metrics evaluation module scores the results; everything is rendered as a self-contained interactive HTML report. Strategies can also be deployed live via the Interactive Brokers API.

---

## Table of Contents

- [Architecture](#architecture)
- [Project Structure](#project-structure)
- [Module Reference](#module-reference)
- [Database Schema](#database-schema)
- [Data Pipeline](#data-pipeline)
- [Backtesting Pipeline](#backtesting-pipeline)
- [Metrics Evaluation](#metrics-evaluation)
- [Live Trading](#live-trading)
- [Included Strategies](#included-strategies)
- [HTML Report](#html-report)
- [Setup](#setup)
- [Usage](#usage)
- [Adding a New Strategy](#adding-a-new-strategy)

---

## Architecture

```
┌─────────────────┐     REST API      ┌──────────────────────┐
│  Polygon.io     │ ─────────────────▶│  PolygonClient       │
│  (market data)  │                   │  data/polygon_client │
└─────────────────┘                   └──────────┬───────────┘
                                                 │ fetch & persist
                                                 ▼
                                      ┌──────────────────────┐
                                      │  DataManager         │
                                      │  data/data_manager   │
                                      └──────────┬───────────┘
                                                 │ SQLAlchemy ORM
                                                 ▼
                                      ┌──────────────────────┐
                                      │  MySQL / AWS RDS     │
                                      │  tickers             │
                                      │  stock_prices        │
                                      │  option_contracts    │
                                      │  option_prices       │
                                      └──────────┬───────────┘
                                                 │ load DataFrame
                                                 ▼
┌─────────────────┐   list[Signal]    ┌──────────────────────┐
│  Strategy       │ ◀────────────────▶│  BacktestEngine      │
│  strategies/    │    on_bar()       │  backtest/engine     │
└─────────────────┘                   └──────────┬───────────┘
                                                 │ result dict
                                                 ▼
                                      ┌──────────────────────┐
                                      │  MetricsCalculator   │
                                      │  metrics/calculator  │
                                      └──────────┬───────────┘
                                                 │ MetricsResult
                                                 ▼
                                      ┌──────────────────────┐
                                      │  HTML Report         │
                                      │  reporting/html_     │
                                      │  report              │
                                      └──────────────────────┘

                         ── live trading path ──

┌─────────────────┐   list[Signal]    ┌──────────────────────┐
│  Strategy       │ ◀────────────────▶│  LiveRunner          │
│  (same class)   │    on_bar()       │  live/live_runner    │
└─────────────────┘                   └──────────┬───────────┘
                                                 │ orders
                                      ┌──────────┴───────────┐
                                      │  IBKRClient          │
                                      │  live/ibkr_client    │
                                      └──────────┬───────────┘
                                                 │ TWS / IB Gateway API
                                                 ▼
                                      ┌──────────────────────┐
                                      │  RiskMonitor         │
                                      │  live/risk_monitor   │
                                      │  (daily loss stop)   │
                                      └──────────────────────┘
```

---

## Project Structure

```
trading_strategy_backtest_platform/
│
├── config/
│   └── settings.py              # env-var loading: DB credentials, API key, defaults
│
├── database/
│   ├── connection.py            # SQLAlchemy engine, session factory, init_db()
│   └── models.py                # ORM models: Ticker, StockPrice, OptionContract, OptionPrice
│
├── data/
│   ├── polygon_client.py        # Thin REST wrapper around Polygon v2/v3 endpoints
│   └── data_manager.py          # Fetch-and-persist + query-to-DataFrame helpers
│
├── backtest/
│   ├── strategy.py              # Signal dataclass + BaseStrategy ABC
│   ├── portfolio.py             # Position/Trade tracking, mark-to-market, metrics
│   └── engine.py                # Bar-by-bar feed loop, signal execution, equity curve
│
├── metrics/
│   └── calculator.py            # MetricsCalculator + MetricsResult (30+ performance metrics)
│
├── strategies/
│   ├── bollinger_band.py        # Mean-reversion on Bollinger Band breakouts
│   └── gamma_scalping.py        # Long straddle + continuous delta hedging
│
├── live/
│   ├── ibkr_client.py           # Interactive Brokers API wrapper (ib_insync)
│   ├── live_runner.py           # Real-time bar feed → strategy → order execution loop
│   └── risk_monitor.py          # Daily loss stop: dollar floor + % of equity
│
├── reporting/
│   └── html_report.py           # Plotly-based standalone HTML report generator
│
├── scripts/
│   ├── fetch_data.py            # CLI: pull and store stock/option prices by ticker
│   ├── run_bollinger_band.py    # Demo: AAPL Bollinger Band backtest
│   ├── run_gamma_scalping.py    # Demo: SPY Gamma Scalping backtest
│   └── run_live.py              # Launch any strategy live via Interactive Brokers
│
├── reports/                     # Generated HTML reports land here
├── requirements.txt
└── .env.example
```

---

## Module Reference

### `config/settings.py`

Loads environment variables from `.env` and exposes them as module-level constants. Builds `DATABASE_URL` (mysql+pymysql scheme) used by SQLAlchemy.

Key exports: `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`, `POLYGON_API_KEY`, `DATABASE_URL`, `INITIAL_CAPITAL`, `COMMISSION_RATE`.

---

### `database/connection.py`

SQLAlchemy 2.0 setup with a `DeclarativeBase`, an `Engine`, and a `SessionLocal` factory.

| Symbol | Description |
|---|---|
| `Base` | Declarative base for all ORM models |
| `get_session()` | Context manager: `yield session`, auto-commit, auto-rollback |
| `init_db()` | `Base.metadata.create_all()` — idempotent table creation |

### `database/models.py`

| Model | Table | Key columns |
|---|---|---|
| `Ticker` | `tickers` | `symbol`, `name`, `asset_type` |
| `StockPrice` | `stock_prices` | `ticker_id FK`, `timestamp`, `timespan`, OHLCV, `vwap` |
| `OptionContract` | `option_contracts` | `ticker_id FK`, `option_ticker`, `strike_price`, `expiration_date`, `option_type` |
| `OptionPrice` | `option_prices` | `contract_id FK`, `timestamp`, OHLCV, `implied_volatility`, `delta`, `gamma`, `theta`, `vega` |

---

### `data/polygon_client.py`

Thin wrapper around the Polygon.io REST API.

| Method | Endpoint | Description |
|---|---|---|
| `get_stock_aggregates()` | `/v2/aggs/ticker/…` | OHLCV bars for a stock |
| `get_option_contracts()` | `/v3/reference/options/…` | Option contract listing with filters |
| `get_option_aggregates()` | `/v2/aggs/ticker/O:…/…` | OHLCV bars for an option |
| `get_option_snapshot()` | `/v3/snapshot/options/…` | Current greeks snapshot |
| `get_ticker_details()` | `/v3/reference/tickers/…` | Ticker metadata |

Pagination follows `next_url` with 120 ms sleep between pages (rate-limit safe).

### `data/data_manager.py`

Orchestrates fetch → persist → query operations.

| Method | Description |
|---|---|
| `fetch_and_store_stock_prices()` | Pull OHLCV from Polygon, upsert into `stock_prices` |
| `fetch_and_store_option_prices()` | Pull ATM option contracts + prices, upsert into DB |
| `get_stock_prices()` | Query DB → `pd.DataFrame` indexed by timestamp |
| `get_option_prices()` | Query DB for a specific option type → `pd.DataFrame` |
| `get_or_fetch_stock_prices()` | DB first; falls back to live Polygon (no DB write) — used for benchmark loading |
| `get_atm_options()` | Find nearest ATM call + put at a target DTE → `(call_df, put_df)` |

---

### `backtest/strategy.py`

Core abstractions for writing strategies.

```python
@dataclass
class Signal:
    timestamp: datetime
    ticker: str
    action: str          # 'BUY' | 'SELL' | 'HOLD'
    quantity: float
    asset_type: str      # 'STOCK' | 'OPTION'
    order_type: str      # 'MARKET' | 'LIMIT'
    limit_price: float | None
    metadata: dict       # 'adjust_cash' key → direct portfolio cash deduction

class BaseStrategy(ABC):
    def on_start(self, data, portfolio_value): ...
    def on_bar(self, timestamp, current_bar, historical_data, portfolio_value, positions) -> list[Signal]: ...
    def on_end(self, portfolio_value, positions): ...
    def get_supplemental_equity(self, bar, timestamp) -> float: ...  # non-stock P&L hook
```

### `backtest/portfolio.py`

Tracks cash, positions, and the trade log bar-by-bar.

| Method | Description |
|---|---|
| `execute_signal(signal, fill_price)` | Apply a signal: update cash, open/close position, log trade |
| `adjust_cash(amount)` | Direct cash credit or debit (e.g. option premium) |
| `mark_to_market(prices, ts, supplemental)` | Append one equity curve point |
| `get_metrics_result()` | Return a full `MetricsResult` object from the metrics module |
| `get_metrics()` | Return flat `dict` (backward-compatible with all callers) |

### `backtest/engine.py`

Bar-by-bar simulation driver.

```
BacktestEngine(strategy, portfolio).run(price_df)
  → {
       "metrics":        dict,            # flat metrics dict
       "metrics_result": MetricsResult,   # rich typed object
       "equity_curve":   pd.DataFrame,
       "trades":         list[Trade],
       "signals":        list[dict],
       "price_data":     pd.DataFrame,
    }
```

Order fill rules:
- `MARKET` → filled at `bar["close"]`
- `LIMIT BUY` → filled when `bar["low"] <= limit_price`
- `LIMIT SELL` → filled when `bar["high"] >= limit_price`
- `metadata["adjust_cash"]` applied before the HOLD check
- All open positions liquidated at the final bar close

---

### `metrics/calculator.py`

Standalone, stateless metrics evaluation. Called automatically by `Portfolio.get_metrics_result()` after every backtest.

**`MetricsCalculator.compute(equity_series, trades, initial_capital, bars_per_year=252*6.5)`**

Returns a `MetricsResult` dataclass with all metrics pre-computed. Call `.with_benchmark(prices, label)` to add benchmark-relative stats.

**Metric groups and definitions:**

| Group | Metric | Description |
|---|---|---|
| Returns | Total Return | `(final / initial − 1) × 100` |
| Returns | Annualized Return | CAGR over the backtest period |
| Returns | Total P&L | Sum of all closed-trade P&L |
| Returns | Total Revenue | Gross sell proceeds (qty × fill price) |
| Risk | Annualized Volatility | Std dev of bar returns × √bars_per_year |
| Risk | Max Drawdown | Largest peak-to-trough decline |
| Risk | Avg Drawdown | Mean of all below-peak observations |
| Risk | Max DD Duration | Longest run of bars below a prior peak |
| Risk | Ulcer Index | RMS of % drawdowns (depth + duration) |
| Risk | VaR 95% / 99% | Historical single-bar value-at-risk |
| Risk | CVaR 95% | Expected shortfall beyond the 95% VaR |
| Risk-Adjusted | Sharpe Ratio | Mean return / std dev × √bars_per_year |
| Risk-Adjusted | Sortino Ratio | Mean return / downside deviation × √bars_per_year |
| Risk-Adjusted | Calmar Ratio | CAGR / \|max drawdown\| |
| Risk-Adjusted | Recovery Factor | Total return / \|max drawdown\| |
| Trade Stats | Win Rate | Winning trades / total trades |
| Trade Stats | Profit Factor | Gross profit / gross loss |
| Trade Stats | Avg Win / Avg Loss | Mean P&L of winning and losing trades |
| Trade Stats | Largest Win / Loss | Best and worst single-trade P&L |
| Trade Stats | Max Consecutive Wins/Losses | Longest winning and losing streaks |
| Costs | Total Commission | Sum of all commissions paid |
| vs Benchmark | Alpha (annual) | Jensen's alpha vs benchmark |
| vs Benchmark | Beta | Portfolio beta vs benchmark |
| vs Benchmark | Correlation | Return correlation with benchmark |
| vs Benchmark | Information Ratio | Excess return / tracking error × √bars_per_year |

**Usage:**

```python
from metrics.calculator import MetricsCalculator

result = MetricsCalculator.compute(equity_series, trades, initial_capital=100_000)
result = result.with_benchmark(spy_series, label="SPY")

print(result.sharpe_ratio)
print(result.sortino_ratio)
print(result.to_dict())      # flat dict, backward-compatible
print(result.to_groups())    # grouped for the HTML report cards
```

---

### `live/risk_monitor.py`

Daily loss stop evaluated on every bar and in a background polling thread.

```python
monitor = RiskMonitor(max_loss_dollars=500, max_loss_pct=2.0)
monitor.initialize(start_equity)

stop = monitor.check(current_equity)
if stop.triggered:
    print(stop.reason)       # "Daily loss $523.10 exceeded limit $500.00"
    print(stop.daily_pnl)
    print(stop.daily_pnl_pct)
```

The stop is **frozen** on first trigger — subsequent `check()` calls return the same `StopResult` even if equity recovers.

### `live/ibkr_client.py`

Wrapper around `ib_insync` (itself a wrapper around the IBKR TWS API). All `ib_insync` imports are deferred inside method bodies so the module loads safely without the library installed.

| Method | Description |
|---|---|
| `connect()` / `disconnect()` | Establish / tear down TWS connection |
| `qualify_stock(symbol)` | Resolve and cache an IBKR Stock contract |
| `qualify_option(symbol, expiry, strike, right)` | Resolve and cache an IBKR Option contract |
| `get_net_liquidation()` | Account net liquidation value (base currency) |
| `get_positions()` | `{symbol: net_quantity}` for all open positions |
| `place_market_order(contract, action, qty)` | Submit a market order |
| `place_limit_order(contract, action, qty, price)` | Submit a limit order |
| `cancel_all_orders()` | Cancel every pending order |
| `flatten_all_positions()` | Market sell/buy-back all open positions |
| `request_bars(contract, duration, bar_size, keep_up_to_date)` | Historical + live bar subscription |
| `bars_to_dataframe(bars)` | Convert `ib_insync.BarDataList` to timestamp-indexed `pd.DataFrame` |

**TWS port reference:**

| Port | Mode |
|---|---|
| 7497 | TWS paper trading (default) |
| 7496 | TWS live trading |
| 4002 | IB Gateway paper |
| 4001 | IB Gateway live |

### `live/live_runner.py`

Real-time strategy execution loop. Feeds completed IBKR bars into a `BaseStrategy` and converts signals into live orders.

```
LiveRunner.run()
  1. Initialize RiskMonitor with current account equity
  2. Qualify the stock contract
  3. Request warm-up history + subscribe to live bars (keepUpToDate=True)
  4. Call strategy.on_start(warmup_df, equity)
  5. On each completed bar (bars[-2]):
       a. Risk check → trigger stop if limit hit
       b. strategy.on_bar(…) → list[Signal]
       c. Execute signals (or log if dry_run=True)
       d. Post-trade risk check
  6. Background thread polls account equity every poll_interval_s seconds
  7. On SIGINT: cancel orders, strategy.on_end(), disconnect
```

| Parameter | Default | Description |
|---|---|---|
| `bar_size` | `"1 hour"` | IBKR bar size string |
| `warmup_duration` | `"5 D"` | Initial history to seed the strategy |
| `liquidate_on_stop` | `True` | Flatten all positions when risk stop fires |
| `dry_run` | `False` | Log signals without placing orders |
| `poll_interval_s` | `60` | Background equity check interval |

---

### `reporting/html_report.py`

Generates a self-contained HTML file (Plotly.js via CDN, dark theme, no external dependencies).

```python
from reporting.html_report import generate_report

generate_report(
    result           = engine.run(price_df),   # dict from BacktestEngine
    strategy_name    = "Bollinger Band",
    ticker           = "AAPL",
    output_path      = "reports/bb_AAPL.html",
    extra_overlays   = {"BB Upper": upper_series, "BB Lower": lower_series},
    benchmark_prices = spy_close_series,        # pd.Series (optional)
    benchmark_label  = "SPY",
)
```

When `result["metrics_result"]` is present (always the case after a `BacktestEngine.run()`), benchmark-relative metrics (alpha, beta, correlation, information ratio) are computed and added automatically.

---

## Database Schema

Four tables created automatically by `init_db()`:

```
tickers
  id, symbol, name, asset_type, created_at

stock_prices
  id, ticker_id → tickers.id
  timestamp, timespan  (minute / hour / day)
  open, high, low, close, volume, vwap
  UNIQUE (ticker_id, timestamp, timespan)

option_contracts
  id, ticker_id → tickers.id
  option_ticker   (Polygon format, e.g. O:SPY230120C00400000)
  strike_price, expiration_date, option_type  (call / put)
  shares_per_contract
  UNIQUE (option_ticker)

option_prices
  id, contract_id → option_contracts.id
  timestamp
  open, high, low, close, volume, open_interest
  implied_volatility, delta, gamma, theta, vega
  UNIQUE (contract_id, timestamp)
```

---

## Data Pipeline

```
Polygon.io API
      │
      │  GET /v2/aggs/ticker/{t}/range/{m}/{span}/{from}/{to}   ← stock OHLCV
      │  GET /v3/reference/options/{underlying}                  ← contract listing
      │  GET /v2/aggs/ticker/{O:...}/range/...                  ← option OHLCV
      │
      ▼
PolygonClient                         (data/polygon_client.py)
  • Authenticated session (Bearer token)
  • Auto-pagination via next_url
  • 120 ms sleep between pages (rate-limit safe)
      │
      ▼
DataManager                           (data/data_manager.py)
  fetch_and_store_stock_prices()
    1. GET /v3/reference/tickers/{t}  → upsert Ticker row
    2. GET aggregates for date range  → insert missing StockPrice rows
       (unique constraint prevents duplicates on re-runs)

  fetch_and_store_option_prices()
    1. GET reference/options filtered by expiry window + ATM strike band
    2. For each contract → upsert OptionContract row
    3. GET daily aggregates per contract → insert missing OptionPrice rows

  get_stock_prices() / get_option_prices()
    → SQLAlchemy query → pd.DataFrame indexed by timestamp

  get_or_fetch_stock_prices()
    → DB first; falls back to live Polygon call (no DB write)
    → used for benchmark loading

  get_atm_options(underlying, ref_date, target_dte)
    → finds call + put contracts nearest to ATM price and target expiry
    → returns (call_df, put_df) indexed by timestamp
      │
      ▼
MySQL / AWS RDS
  (idempotent — safe to re-run for the same date range)
```

**Fetch commands:**

```bash
# Hourly stock bars (default timespan)
python scripts/fetch_data.py --ticker AAPL --from 2023-01-01 --to 2024-01-01 --type stock

# Daily bars
python scripts/fetch_data.py --ticker SPY --from 2022-01-01 --to 2024-01-01 --type stock --timespan day

# ATM options within ±10% of spot, expiries in range (requires Polygon Options Starter plan)
python scripts/fetch_data.py --ticker SPY --from 2023-01-01 --to 2023-06-30 --type options --strike-range 0.10
```

---

## Backtesting Pipeline

```
pd.DataFrame (OHLCV, indexed by timestamp)
      │
      ▼
BacktestEngine.run(data)              (backtest/engine.py)
  │
  ├─ strategy.on_start(data, cash)    ← one-time initialisation
  │
  ├─ for each bar i:
  │     current_bar  = data.iloc[i]
  │     historical   = data.iloc[:i+1]   ← grows with each bar
  │     │
  │     ├─ strategy.on_bar(             ← YOUR LOGIC HERE
  │     │     timestamp,
  │     │     current_bar,
  │     │     historical_data,
  │     │     portfolio_value,
  │     │     positions
  │     │  ) → list[Signal]
  │     │
  │     ├─ for each Signal:
  │     │     if metadata["adjust_cash"] → portfolio.adjust_cash()  (e.g. option premium)
  │     │     MARKET order  → fill at bar close
  │     │     LIMIT order   → fill if bar range contains limit_price
  │     │     portfolio.execute_signal(signal, fill_price)
  │     │       → update cash, positions, trade log
  │     │
  │     └─ strategy.get_supplemental_equity(bar, ts)   ← options / non-stock P&L
  │           portfolio.mark_to_market(prices, ts, supplemental)
  │             → append to equity_curve
  │
  ├─ Liquidate all open positions at final bar close
  ├─ strategy.on_end(portfolio_value, positions)
  │
  └─ portfolio.get_metrics_result()   ← MetricsCalculator.compute(equity, trades, …)
       │
       ▼
  return {
     "metrics":        dict,            ← flat dict (backward-compatible)
     "metrics_result": MetricsResult,   ← rich typed object with 30+ metrics
     "equity_curve":   pd.DataFrame,
     "trades":         list[Trade],
     "signals":        list[dict],
     "price_data":     pd.DataFrame,
  }
      │
      ▼
generate_report(result, …)
  → reports/strategy_ticker_date.html
```

**Signal fields:**

| Field | Type | Description |
|---|---|---|
| `ticker` | str | Symbol to trade |
| `action` | str | `BUY`, `SELL`, or `HOLD` |
| `quantity` | float | Number of shares / contracts |
| `order_type` | str | `MARKET` (fills at close) or `LIMIT` |
| `limit_price` | float | Required when `order_type="LIMIT"` |
| `asset_type` | str | `STOCK` or `OPTION` |
| `metadata` | dict | `adjust_cash` key triggers direct cash adjustment |

---

## Metrics Evaluation

The `metrics/` module is a self-contained evaluation layer independent of the backtesting engine. It can be called on any equity series and trade list.

```python
from metrics.calculator import MetricsCalculator

# Compute from equity curve + trade list
result = MetricsCalculator.compute(
    equity_series  = equity_df["equity"],   # pd.Series indexed by datetime
    trades         = portfolio.trades,
    initial_capital = 100_000,
    bars_per_year  = 252 * 6.5,             # hourly bars (default)
)

# Add benchmark-relative metrics
result = result.with_benchmark(spy_series, label="SPY")

# Use in code
print(result.sharpe_ratio, result.sortino_ratio, result.calmar_ratio)
print(result.profit_factor, result.max_consecutive_losses)
print(result.alpha_annual_pct, result.beta, result.information_ratio)

# Flat dict — backward-compatible with old portfolio.get_metrics()
metrics_dict = result.to_dict()

# Grouped for display — used by the HTML report card layout
groups = result.to_groups()   # {group_name: [(label, value, css_class), ...]}
```

**bars_per_year reference:**

| Timespan | Value |
|---|---|
| Hourly | `252 × 6.5 = 1638` (default) |
| Daily | `252` |
| Minute | `252 × 390 = 98 280` |

---

## Live Trading

Live trading reuses the exact same `BaseStrategy` subclasses used in backtesting.

```
TWS / IB Gateway  ──►  IBKRClient  ──►  LiveRunner  ──►  Strategy
                                              │
                                         RiskMonitor
                                     (daily loss stop)
```

**Prerequisites:**

1. Install TWS or IB Gateway from [interactivebrokers.com](https://www.interactivebrokers.com).
2. Enable the API: `File → Global Configuration → API → Settings → Enable Socket Clients`.
3. Set socket port to `7497` (paper) or `7496` (live). Allow connections from `127.0.0.1`.
4. Log in and leave TWS / Gateway running.

**Risk stop — `live/risk_monitor.py`:**

The runner stops (cancels all orders, optionally flattens positions) when **either** limit is hit:

- Daily loss ≥ `--max-loss-dollars` (absolute USD)
- Daily loss ≥ `--max-loss-pct`% of start-of-day equity

The stop is checked on every completed bar and in a background thread every `--poll-interval` seconds (default 60).

**Run examples:**

```bash
# Bollinger Band — paper trading (default port 7497)
python scripts/run_live.py \
  --strategy bollinger_band \
  --ticker AAPL \
  --max-loss-dollars 500 \
  --max-loss-pct 2.0

# Gamma Scalping — dry run (log signals, no orders)
python scripts/run_live.py \
  --strategy gamma_scalping \
  --ticker SPY \
  --target-dte 30 \
  --max-loss-dollars 1000 \
  --max-loss-pct 3.0 \
  --dry-run

# Live trading (requires typing "yes" at the confirmation prompt)
python scripts/run_live.py \
  --strategy bollinger_band \
  --ticker AAPL \
  --port 7496 \
  --max-loss-dollars 2000 \
  --max-loss-pct 5.0
```

**`run_live.py` flags:**

| Flag | Default | Description |
|---|---|---|
| `--strategy` | required | `bollinger_band` or `gamma_scalping` |
| `--ticker` | required | Underlying symbol |
| `--port` | 7497 | API port (see table above) |
| `--max-loss-dollars` | required | Stop when daily loss exceeds this USD amount |
| `--max-loss-pct` | required | Stop when daily loss exceeds this % of equity |
| `--bar-size` | `"1 hour"` | IBKR bar size string |
| `--warmup` | `"10 D"` | History duration for strategy warm-up |
| `--poll-interval` | 60 | Background equity poll interval (seconds) |
| `--dry-run` | off | Log signals without placing orders |
| `--no-liquidate` | off | Skip position flattening on risk stop |

---

## Included Strategies

### Bollinger Band (`strategies/bollinger_band.py`)

Mean-reversion strategy on hourly bars.

```
Upper band = SMA(window) + num_std × σ(window)
Lower band = SMA(window) − num_std × σ(window)

Entry : close crosses below lower band → BUY (size = portfolio × position_size_pct)
Exit  : close crosses above upper band → SELL all
        OR close < entry_price × (1 − stop_loss_pct) → SELL all  (optional stop)
```

| Parameter | Default | Description |
|---|---|---|
| `window` | 20 | SMA / std dev lookback |
| `num_std` | 2.0 | Band width in standard deviations |
| `position_size_pct` | 0.95 | Fraction of portfolio to deploy |
| `stop_loss_pct` | None | Optional trailing stop |
| `ticker` | — | Symbol to trade |

### Gamma Scalping (`strategies/gamma_scalping.py`)

Long ATM straddle + continuous delta hedging. Profits when realised volatility exceeds implied volatility.

```
Setup   : Buy 1 ATM call + 1 ATM put, expiry ≈ target_dte days out.
          Premium deducted from cash on bar 1.

Each bar:
  1. Look up stored option prices (or compute via Black-Scholes fallback).
  2. net_delta = call_delta + put_delta + stock_hedge_shares / (contracts × 100)
  3. If abs(net_delta) > hedge_threshold:
       trade underlying to bring net_delta → 0

P&L = gamma scalp profits from underlying moves
    − theta decay on the options position

get_supplemental_equity() → (current_option_value − initial_premium)
  added to portfolio equity each bar by the engine.
```

| Parameter | Default | Description |
|---|---|---|
| `target_dte` | 30 | Days to expiry for the straddle |
| `hedge_threshold` | 0.05 | Rehedge when abs(net delta) exceeds this |
| `contracts` | 1 | Number of straddle contracts |
| `risk_free_rate` | 0.05 | Used in Black-Scholes fallback |
| `default_iv` | 0.20 | Assumed IV when not available in DB |

> **Note:** Real options data requires a Polygon **Options Starter** plan or higher. When options data is absent from the DB, greeks and prices are computed via Black-Scholes using the stored (or default) implied volatility.

---

## HTML Report

`reporting/html_report.py` produces a self-contained HTML file (Plotly.js via CDN, dark theme) with the following sections:

| Section | Content |
|---|---|
| Performance Metrics | Grouped metric cards (Returns, Risk, Risk-Adjusted, Trade Statistics, Costs, vs Benchmark) |
| Price & Signals | Candlestick chart with buy (▲ green) / sell (▼ red) markers and optional overlays (e.g. BB bands) |
| Equity Curve | Portfolio value vs underlying buy-and-hold vs benchmark (orange dashed, default SPY) |
| Drawdown | Rolling drawdown from peak; benchmark drawdown overlaid |
| Monthly Returns | Month × year heatmap (red → green) |
| Trade Log | Full table of every executed trade with per-trade P&L |

Gamma Scalping reports append two extra sections: **Net Portfolio Delta** over time and **Option Position P&L** vs premium paid.

The metrics section uses a responsive CSS card grid. Each card covers one metric group, with values colour-coded green (positive), red (negative), or neutral.

---

## Setup

**Requirements:** Python 3.11+, a MySQL server (local or AWS RDS), a Polygon.io API key.

```bash
# 1. Clone and install dependencies
git clone <repo-url>
cd trading_strategy_backtest_platform
pip install -r requirements.txt

# 2. Configure environment
cp .env.example .env
# Edit .env — fill in DB credentials and POLYGON_API_KEY
```

**.env fields:**

```ini
# AWS RDS MySQL (or any MySQL instance)
DB_HOST=your-rds-endpoint.region.rds.amazonaws.com
DB_PORT=3306
DB_USER=admin
DB_PASSWORD=your_password
DB_NAME=trading_backtest

# Polygon.io (Stocks plan for stock data; Options Starter for options greeks)
POLYGON_API_KEY=your_polygon_api_key

# Backtest defaults (overridable via CLI flags)
INITIAL_CAPITAL=100000
COMMISSION_RATE=0.001
```

---

## Usage

### 1 — Fetch and store data

```bash
# Stock prices (hourly bars, default)
python scripts/fetch_data.py --ticker AAPL --from 2023-01-01 --to 2024-01-01 --type stock

# Options data — ATM ±10% strike range, expiries within the date window
python scripts/fetch_data.py --ticker SPY --from 2023-01-01 --to 2023-06-30 --type options
```

### 2 — Run the Bollinger Band backtest

```bash
python scripts/run_bollinger_band.py \
  --ticker AAPL \
  --from 2023-01-01 \
  --to 2024-01-01 \
  --window 20 \
  --std 2.0 \
  --benchmark SPY
```

Opens `reports/bollinger_band_AAPL_2023-01-01_2024-01-01.html` in the default browser.

### 3 — Run the Gamma Scalping backtest

```bash
# Fetch options data first
python scripts/fetch_data.py --ticker SPY --from 2023-01-01 --to 2023-06-30 --type options

python scripts/run_gamma_scalping.py \
  --ticker SPY \
  --from 2023-01-01 \
  --to 2023-06-30 \
  --target-dte 30 \
  --hedge-threshold 0.05
```

### 4 — Run a strategy live via Interactive Brokers

```bash
python scripts/run_live.py \
  --strategy bollinger_band \
  --ticker AAPL \
  --max-loss-dollars 500 \
  --max-loss-pct 2.0 \
  --dry-run
```

**Common backtest script flags:**

| Flag | Description |
|---|---|
| `--ticker` | Underlying symbol |
| `--from`, `--to` | Backtest date range (YYYY-MM-DD) |
| `--timespan` | Bar size: `minute`, `hour` (default), `day` |
| `--capital` | Starting capital in USD (default 100,000) |
| `--commission` | Commission rate as a fraction (default 0.001 = 0.1%) |
| `--benchmark` | Benchmark ticker for report overlay (default `SPY`; `none` to disable) |
| `--no-fetch` | Skip Polygon fetch, load from DB only |
| `--no-open` | Write report but don't open browser |

---

## Adding a New Strategy

1. Create `strategies/my_strategy.py` and subclass `BaseStrategy`:

```python
from backtest.strategy import BaseStrategy, Signal

class MyStrategy(BaseStrategy):
    def on_start(self, data, portfolio_value):
        pass  # one-time setup

    def on_bar(self, timestamp, current_bar, historical_data, portfolio_value, positions):
        signals = []
        if some_condition:
            qty = int(portfolio_value * 0.95 / current_bar["close"])
            signals.append(Signal(
                timestamp=timestamp,
                ticker=self.params["ticker"],
                action="BUY",
                quantity=qty,
            ))
        return signals

    # Optional — for non-stock P&L (options, futures, etc.)
    def get_supplemental_equity(self, bar, timestamp):
        return self._current_option_value - self._initial_premium
```

2. Write a script in `scripts/` that loads price data, instantiates the strategy, runs the engine, and calls `generate_report()`.

3. Populate the DB and run your script:

```bash
python scripts/fetch_data.py --ticker AAPL --from 2023-01-01 --to 2024-01-01 --type stock
python scripts/my_script.py --ticker AAPL --from 2023-01-01 --to 2024-01-01
```
