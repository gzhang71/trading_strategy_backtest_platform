from __future__ import annotations

import pandas as pd

from backtest.engine import BacktestEngine
from experiments.runner import monte_carlo_equity
from experiments.store import ExperimentStore
from strategies.bollinger_band import BollingerBandStrategy


def _load_csv(upload) -> pd.DataFrame:
    data = pd.read_csv(upload)
    timestamp = "timestamp" if "timestamp" in data else data.columns[0]
    data[timestamp] = pd.to_datetime(data[timestamp], utc=True)
    return data.set_index(timestamp).sort_index()


def main() -> None:
    try:
        import streamlit as st
    except ImportError as exc:
        raise SystemExit(
            "Install the dashboard extra: pip install -e '.[dashboard]'"
        ) from exc

    st.set_page_config(page_title="Backtest Lab", layout="wide")
    st.title("Backtest Lab")
    st.caption("Run, compare, and stress-test reproducible strategy experiments.")
    upload = st.file_uploader("Upload an OHLCV CSV", type=["csv"])
    left, middle, right = st.columns(3)
    window = left.number_input("Bollinger window", 2, 250, 20)
    std = middle.number_input("Band standard deviations", 0.1, 10.0, 2.0)
    capital = right.number_input("Initial capital", 1_000, 10_000_000, 100_000)

    if upload and st.button("Run backtest", type="primary"):
        data = _load_csv(upload)
        ticker = upload.name.rsplit(".", 1)[0].upper()
        strategy = BollingerBandStrategy(
            {"ticker": ticker, "window": int(window), "num_std": float(std)}
        )
        result = BacktestEngine(strategy, initial_capital=float(capital)).run(data)
        st.session_state["last_result"] = result
        st.session_state["last_ticker"] = ticker
        ExperimentStore().save(
            f"Bollinger {ticker}",
            {
                "ticker": ticker,
                "window": int(window),
                "num_std": float(std),
            },
            result["metrics"],
        )

    result = st.session_state.get("last_result")
    if result:
        metrics = result["metrics"]
        cols = st.columns(4)
        cols[0].metric("Total return", f"{metrics['total_return_pct']:.2f}%")
        cols[1].metric("Sharpe", f"{metrics['sharpe_ratio']:.3f}")
        cols[2].metric("Max drawdown", f"{metrics['max_drawdown_pct']:.2f}%")
        cols[3].metric("Trades", metrics["total_trades"])
        st.line_chart(result["equity_curve"]["equity"])
        with st.expander("Monte Carlo robustness"):
            simulation = monte_carlo_equity(result["equity_curve"]["equity"])
            st.json(simulation)

    st.subheader("Recent experiments")
    runs = ExperimentStore().list_runs()
    if runs:
        rows = [
            {
                "created_at": run["created_at"],
                "name": run["name"],
                "return_pct": run["metrics"].get("total_return_pct"),
                "sharpe": run["metrics"].get("sharpe_ratio"),
                "max_drawdown_pct": run["metrics"].get("max_drawdown_pct"),
                "status": run["status"],
            }
            for run in runs
        ]
        st.dataframe(pd.DataFrame(rows), use_container_width=True)
    else:
        st.info("No saved experiments yet.")


if __name__ == "__main__":
    main()
