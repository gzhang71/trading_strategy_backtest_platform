# Trading Strategy Backtest Platform

A bias-aware Python platform for equity and options research, reproducible
experiments, HTML reporting, and Interactive Brokers paper/live execution.

The backtest engine observes a completed bar and executes its signals at the
next bar's open by default. It supports short positions, option contract
multipliers, forced-liquidation accounting, commissions, spread, slippage,
limit orders, and rejected-order records.

## Capabilities

- Polygon stock and option ingestion into MySQL, AWS RDS, or local SQLite
- UTC-normalized OHLCV data with quality and provenance records
- Bollinger mean-reversion and rolling gamma-scalping strategies
- Percentage or per-unit commissions, spread, and slippage
- 30+ return, risk, trade, cost, and benchmark metrics
- Interactive Plotly HTML reports
- Parameter sweeps, walk-forward evaluation, and Monte Carlo robustness
- Synchronized multi-symbol backtesting
- SQLite-backed experiment registry and Streamlit comparison dashboard
- IBKR paper/live runner with daily loss stops and broker reconciliation

## Workflow architecture

The platform has one shared strategy contract and two execution paths:
historical research and broker-connected trading. Market data is normalized
before either path consumes it, while portfolio accounting and broker state
remain deliberately separate.

```mermaid
flowchart LR
    subgraph Controls["Controls and interfaces"]
        Config["JSON config / CLI"]
        Dashboard["Streamlit dashboard"]
    end

    subgraph Data["UTC market-data layer"]
        Polygon["Polygon.io"]
        PolygonClient["PolygonClient"]
        DataManager["DataManager"]
        Quality["OHLCV validation"]
        Database[("MySQL / SQLite<br/>prices + provenance")]

        Polygon -->|REST| PolygonClient
        PolygonClient --> DataManager
        DataManager -.->|optional check| Quality
        DataManager <-->|persist / load<br/>+ provenance| Database
    end

    subgraph Shared["Shared strategy contract"]
        Strategy["BaseStrategy<br/>on_start · on_bar · on_end"]
        Positions["Broker-neutral<br/>PositionView"]
        Strategy --- Positions
    end

    subgraph Research["Research and backtesting"]
        Engine["BacktestEngine<br/>next-bar fills"]
        Portfolio["Portfolio + cost models"]
        Metrics["MetricsCalculator"]
        Robustness["Sweeps · walk-forward<br/>Monte Carlo · multi-asset"]
        Reports["Standalone HTML report"]
        Store[("ExperimentStore")]

        Engine --> Portfolio
        Portfolio --> Metrics
        Metrics --> Reports
        Metrics --> Robustness
        Robustness --> Engine
        Robustness --> Store
    end

    subgraph Live["Paper and live execution"]
        Runner["LiveRunner"]
        Risk["RiskMonitor"]
        Broker["IBKRClient"]
        Gateway["TWS / IB Gateway"]

        Runner <-->|equity checks / stop| Risk
        Runner -->|orders| Broker
        Broker <-->|fills + account state| Gateway
    end

    Config --> Strategy
    Config --> Robustness
    DataManager -->|validated bars| Engine
    Strategy <-->|signals + positions| Engine
    Strategy --> Runner
    Positions --> Runner
    Dashboard <-->|launch / compare| Store
```

The critical workflows are:

1. **Ingestion:** Polygon → client → manager → UTC database and provenance
   record. `validate_ohlcv()` is an explicit check that callers can add before
   research runs.
2. **Research:** Configured strategy + stored bars → next-bar simulation →
   portfolio accounting → metrics → report and experiment registry.
3. **Robustness:** Parameter sweeps and walk-forward selection repeatedly call
   the same engine; Monte Carlo consumes its equity curve.
4. **Live:** The same strategy contract receives completed IBKR bars, reconciles
   broker positions, emits orders, and is continuously gated by risk and market
   session checks.

An editable version is available at
[docs/diagrams/workflow-architecture.excalidraw](docs/diagrams/workflow-architecture.excalidraw).

The same strategy interface feeds both branches, but execution differs:
historical signals are queued for the next bar's open by default, while live
signals are submitted after a completed IBKR bar event.

## Installation

Use Python 3.11–3.13. The current `ib_insync` integration is not supported on
Python 3.14.

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

MySQL is the default database. For a zero-setup local database, add this to
`.env`:

```dotenv
DATABASE_URL=sqlite:///trading_backtest.db
```

Create or upgrade the schema:

```bash
alembic upgrade head
```

## Quick start

Fetch market data:

```bash
python scripts/fetch_data.py \
  --ticker AAPL --from 2023-01-01 --to 2024-01-01 \
  --type stock --timespan hour
```

Run a Bollinger backtest with execution costs:

```bash
python scripts/run_bollinger_band.py \
  --ticker AAPL --from 2023-01-01 --to 2024-01-01 \
  --slippage-bps 2 --spread-bps 4
```

Run gamma scalping. If paired historical option data is unavailable, the
strategy creates a deterministic Black–Scholes pair rather than failing.

```bash
python scripts/run_gamma_scalping.py \
  --ticker SPY --from 2023-01-01 --to 2023-06-30 \
  --target-dte 30 --roll-dte 3
```

Run and persist a JSON-configured experiment:

```bash
python scripts/run_experiment.py examples/experiment.json
```

Launch the experiment dashboard:

```bash
pip install -e ".[dashboard]"
streamlit run dashboard/app.py
```

## Correct execution semantics

`BacktestEngine` defaults to `execution_timing="next_open"`:

1. Pending signals from the prior completed bar are filled.
2. The portfolio is valued using current marks.
3. The strategy observes the current completed bar.
4. New signals are queued for the next bar.
5. Equity is marked at the current close.

At end-of-data, unfillable pending orders are recorded in `rejected_orders`.
Open positions are liquidated and equity is marked again at the same timestamp,
so exit commissions are included in final equity.

For comparison with old results, `execution_timing="same_close"` is available
as an explicit compatibility mode.

```python
engine = BacktestEngine(
    strategy,
    initial_capital=100_000,
    commission_rate=0.001,
    execution_timing="next_open",
    slippage_bps=2,
    bid_ask_spread_bps=4,
)
result = engine.run(price_df)
```

Custom commission models are also supported:

```python
from backtest.costs import PerUnitCommission

engine = BacktestEngine(
    strategy,
    commission_model=PerUnitCommission(
        per_unit=0.005,
        minimum=1.00,
        maximum_pct_notional=0.01,
    ),
)
```

## Gamma-scalping accounting

Calls and puts are ordinary portfolio positions with a multiplier of 100.
Buying a straddle exchanges cash for option assets; it does not create an
immediate premium-sized loss. The strategy:

- requires same-strike, same-expiry call/put pairs;
- marks option positions from timestamp-correct historical rows;
- falls back to Black–Scholes prices and greeks where fields are unavailable;
- derives hedge state from filled portfolio positions;
- can open short stock hedges;
- closes or rolls the pair at `roll_dte`.

`DataManager.get_atm_option_pairs()` returns successive paired expiries for
rolling tests.

## Research workflows

`experiments.runner` contains:

- `parameter_sweep()` for Cartesian parameter grids;
- `walk_forward_optimize()` for repeated train/test selection;
- `monte_carlo_equity()` for seeded bootstrap confidence ranges.

Configured runs can be stored in `experiments.db` using `ExperimentStore`. The
dashboard runs uploaded-CSV Bollinger experiments, shows Monte Carlo output,
and reads recent runs from the same registry.

Cross-sectional strategies can implement `BaseMultiAssetStrategy.on_bars()` and
run through `MultiAssetBacktestEngine`.

## Live and paper trading

Start TWS or IB Gateway with its API enabled. Paper ports are `7497` for TWS
and `4002` for Gateway.

```bash
python scripts/run_live.py \
  --strategy bollinger_band \
  --ticker AAPL \
  --max-loss-dollars 500 \
  --max-loss-pct 2 \
  --dry-run
```

The live runner:

- reconciles strategy state with existing broker positions on startup;
- suppresses duplicate signals;
- checks IBKR liquid hours before submission;
- waits for terminal order status;
- resets the loss baseline on a new trading date;
- polls account equity between bars;
- stops order generation after repeated equity-query failures;
- cancels orders and confirms flattening when a risk stop fires.

Live ports require typing `yes` unless `--dry-run` is used. Test every strategy
on a paper account before using a live port.

## Data handling

Polygon timestamps are interpreted as UTC and stored as naive UTC where the
database requires it. DataFrames returned by `DataManager` use a UTC-aware
`DatetimeIndex`.

`data.validation.validate_ohlcv()` reports duplicates, missing values, invalid
OHLC ranges, unexpected gaps, and large-return corporate-action candidates.
It is an explicit utility rather than an automatic ingestion hook. Successful
non-empty fetches create `data_ingestions` provenance rows.

## Project layout

```text
backtest/       engine, portfolio, costs, strategy contracts, multi-asset engine
strategies/     Bollinger Band and gamma scalping
data/           Polygon client, persistence, validation
database/       SQLAlchemy models and connection
metrics/        performance and benchmark metrics
reporting/      Plotly HTML report generation
experiments/    configs, registry, sweeps, walk-forward, Monte Carlo
dashboard/      Streamlit experiment UI
live/           IBKR client, live runner, risk monitor
alembic/        database migrations
scripts/        ingestion, backtest, experiment, and live CLIs
tests/          deterministic regression suite
```

## Development

```bash
ruff check .
pytest --cov=backtest --cov=strategies --cov=metrics --cov=live
```

CI runs linting and tests on Python 3.11, 3.12, and 3.13. Generated reports,
virtual environments, IDE files, bytecode, local databases, coverage artifacts,
and experiment registries are ignored by Git.
