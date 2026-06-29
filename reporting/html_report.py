"""
HTML report generator for backtest results.

Produces a self-contained HTML file with Plotly.js charts:
  1. Price + signals (candlestick, buy/sell markers, optional overlays)
  2. Equity curve vs buy-and-hold
  3. Drawdown chart
  4. Monthly returns heatmap
  5. Metrics summary table
  6. Trade log table
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def generate_report(
    result: dict,
    strategy_name: str,
    ticker: str,
    output_path: str,
    extra_overlays: dict[str, pd.DataFrame] = None,
    benchmark_prices: "pd.Series | None" = None,
    benchmark_label: str = "SPY",
) -> str:
    """
    Parameters
    ----------
    result           : dict returned by BacktestEngine.run()
    strategy_name    : displayed in the report header
    ticker           : underlying symbol
    output_path      : full path for the output .html file
    extra_overlays   : optional dict of named Series to overlay on the price chart
                       e.g. {"BB Upper": band_df["upper"], "BB Lower": band_df["lower"]}
    benchmark_prices : optional Series of benchmark closing prices indexed by timestamp;
                       defaults to SPY when provided via the demo scripts
    benchmark_label  : legend label for the benchmark line (default "SPY")

    Returns
    -------
    Absolute path to the written HTML file.
    """
    price_data: pd.DataFrame = result["price_data"]
    equity_curve: pd.DataFrame = result["equity_curve"]
    signals: list[dict] = result["signals"]
    trades = result["trades"]
    metrics: dict = result["metrics"]
    metrics_result = result.get("metrics_result")   # rich MetricsResult if present

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    # ── enrich with benchmark metrics ──────────────────────────────────────
    if metrics_result is not None and benchmark_prices is not None:
        metrics_result = metrics_result.with_benchmark(benchmark_prices, benchmark_label)

    # ── individual figures ──────────────────────────────────────────────────
    fig_price = _price_chart(price_data, signals, extra_overlays or {}, ticker)
    fig_equity = _equity_chart(
        equity_curve, price_data, metrics["initial_capital"],
        benchmark_prices, benchmark_label,
    )
    fig_dd = _drawdown_chart(equity_curve, benchmark_prices, benchmark_label)
    fig_monthly = _monthly_returns_chart(equity_curve)

    # ── assemble HTML ───────────────────────────────────────────────────────
    date_range = (
        f"{price_data.index[0].strftime('%Y-%m-%d')} → "
        f"{price_data.index[-1].strftime('%Y-%m-%d')}"
    )

    html = _build_html(
        strategy_name=strategy_name,
        ticker=ticker,
        date_range=date_range,
        metrics=metrics,
        metrics_result=metrics_result,
        fig_price=fig_price,
        fig_equity=fig_equity,
        fig_dd=fig_dd,
        fig_monthly=fig_monthly,
        trades=trades,
        benchmark_label=benchmark_label if benchmark_prices is not None else None,
    )

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"Report written → {os.path.abspath(output_path)}")
    return os.path.abspath(output_path)


# ---------------------------------------------------------------------------
# Chart builders
# ---------------------------------------------------------------------------

def _price_chart(
    price_data: pd.DataFrame,
    signals: list[dict],
    overlays: dict,
    ticker: str,
) -> go.Figure:
    fig = go.Figure()

    fig.add_trace(
        go.Candlestick(
            x=price_data.index,
            open=price_data["open"],
            high=price_data["high"],
            low=price_data["low"],
            close=price_data["close"],
            name=ticker,
            increasing_line_color="#26a69a",
            decreasing_line_color="#ef5350",
        )
    )

    for label, series in overlays.items():
        if isinstance(series, pd.Series) and not series.empty:
            fig.add_trace(
                go.Scatter(
                    x=series.index,
                    y=series.values,
                    mode="lines",
                    name=label,
                    line=dict(width=1.5, dash="dot"),
                )
            )

    buys = [s for s in signals if s["action"] == "BUY"]
    sells = [s for s in signals if s["action"] == "SELL"]

    if buys:
        fig.add_trace(
            go.Scatter(
                x=[s["timestamp"] for s in buys],
                y=[s["fill_price"] for s in buys],
                mode="markers",
                name="Buy",
                marker=dict(symbol="triangle-up", size=12, color="#00e676"),
            )
        )
    if sells:
        fig.add_trace(
            go.Scatter(
                x=[s["timestamp"] for s in sells],
                y=[s["fill_price"] for s in sells],
                mode="markers",
                name="Sell",
                marker=dict(symbol="triangle-down", size=12, color="#ff1744"),
            )
        )

    fig.update_layout(
        title=f"{ticker} — Price & Signals",
        xaxis_title="Date",
        yaxis_title="Price ($)",
        xaxis_rangeslider_visible=False,
        template="plotly_dark",
        height=500,
    )
    return fig


def _equity_chart(
    equity_curve: pd.DataFrame,
    price_data: pd.DataFrame,
    initial_capital: float,
    benchmark_prices: "pd.Series | None" = None,
    benchmark_label: str = "SPY",
) -> go.Figure:
    fig = go.Figure()

    fig.add_trace(
        go.Scatter(
            x=equity_curve.index,
            y=equity_curve["equity"],
            mode="lines",
            name="Strategy",
            line=dict(color="#42a5f5", width=2),
        )
    )

    # Underlying buy-and-hold baseline
    bah = price_data["close"] / price_data["close"].iloc[0] * initial_capital
    fig.add_trace(
        go.Scatter(
            x=bah.index,
            y=bah.values,
            mode="lines",
            name=f"Buy & Hold ({price_data.columns.name or 'underlying'})",
            line=dict(color="#bdbdbd", width=1.5, dash="dot"),
        )
    )

    # Optional benchmark
    if benchmark_prices is not None and not benchmark_prices.empty:
        # Align benchmark to the equity curve's date range
        bmark = benchmark_prices.reindex(equity_curve.index, method="ffill").dropna()
        if not bmark.empty:
            bmark_scaled = bmark / bmark.iloc[0] * initial_capital
            fig.add_trace(
                go.Scatter(
                    x=bmark_scaled.index,
                    y=bmark_scaled.values,
                    mode="lines",
                    name=benchmark_label,
                    line=dict(color="#ffa726", width=1.5, dash="dash"),
                )
            )

    title = "Portfolio Equity vs Buy & Hold"
    if benchmark_prices is not None:
        title += f" vs {benchmark_label}"

    fig.update_layout(
        title=title,
        xaxis_title="Date",
        yaxis_title="Portfolio Value ($)",
        template="plotly_dark",
        height=400,
        legend=dict(orientation="h", y=-0.2),
    )
    return fig


def _drawdown_chart(
    equity_curve: pd.DataFrame,
    benchmark_prices: "pd.Series | None" = None,
    benchmark_label: str = "SPY",
) -> go.Figure:
    eq = equity_curve["equity"]
    rolling_max = eq.cummax()
    drawdown = (eq - rolling_max) / rolling_max * 100

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=equity_curve.index,
            y=drawdown.values,
            fill="tozeroy",
            mode="lines",
            name="Strategy",
            line=dict(color="#ef5350"),
            fillcolor="rgba(239,83,80,0.20)",
        )
    )

    if benchmark_prices is not None and not benchmark_prices.empty:
        bmark = benchmark_prices.reindex(equity_curve.index, method="ffill").dropna()
        if not bmark.empty:
            bm_max = bmark.cummax()
            bm_dd = (bmark - bm_max) / bm_max * 100
            fig.add_trace(
                go.Scatter(
                    x=bm_dd.index,
                    y=bm_dd.values,
                    mode="lines",
                    name=benchmark_label,
                    line=dict(color="#ffa726", width=1.5, dash="dash"),
                )
            )

    fig.update_layout(
        title="Drawdown from Peak (%)",
        xaxis_title="Date",
        yaxis_title="Drawdown (%)",
        template="plotly_dark",
        height=300,
        legend=dict(orientation="h", y=-0.3),
    )
    return fig


def _benchmark_return(benchmark_prices: "pd.Series | None") -> "float | None":
    if benchmark_prices is None or benchmark_prices.empty:
        return None
    clean = benchmark_prices.dropna()
    if len(clean) < 2:
        return None
    return (clean.iloc[-1] / clean.iloc[0] - 1) * 100


def _monthly_returns_chart(equity_curve: pd.DataFrame) -> go.Figure:
    eq = equity_curve["equity"].resample("ME").last()
    monthly_ret = eq.pct_change().dropna() * 100

    if monthly_ret.empty:
        return go.Figure()

    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    years = sorted(monthly_ret.index.year.unique())

    z = []
    text = []
    for year in years:
        row_z = []
        row_t = []
        for m in range(1, 13):
            mask = (monthly_ret.index.year == year) & (monthly_ret.index.month == m)
            val = monthly_ret[mask].values
            if len(val):
                row_z.append(val[0])
                row_t.append(f"{val[0]:.2f}%")
            else:
                row_z.append(None)
                row_t.append("")
        z.append(row_z)
        text.append(row_t)

    fig = go.Figure(
        go.Heatmap(
            z=z,
            x=months,
            y=[str(y) for y in years],
            text=text,
            texttemplate="%{text}",
            colorscale="RdYlGn",
            zmid=0,
            showscale=True,
        )
    )
    fig.update_layout(
        title="Monthly Returns (%)",
        template="plotly_dark",
        height=max(200, 80 * len(years)),
    )
    return fig


# ---------------------------------------------------------------------------
# HTML assembler
# ---------------------------------------------------------------------------

def _fig_to_div(fig: go.Figure) -> str:
    if fig is None or (hasattr(fig, "data") and len(fig.data) == 0):
        return ""
    return fig.to_html(full_html=False, include_plotlyjs=False)


def _metrics_dashboard(
    metrics: dict,
    metrics_result=None,   # MetricsResult | None
    benchmark_label: "str | None" = None,
) -> str:
    """
    Render the full metrics dashboard.
    When a MetricsResult is available, produces grouped cards with colour-coded
    values.  Falls back to a simple table when only the flat dict is present.
    """
    if metrics_result is not None:
        groups = metrics_result.to_groups()
        cards = []
        for group_name, rows in groups.items():
            row_html = "".join(
                f"<tr>"
                f"<td class='mlabel'>{label}</td>"
                f"<td class='mval {css}'>{value}</td>"
                f"</tr>"
                for label, value, css in rows
            )
            cards.append(
                f"<div class='mcard'>"
                f"<div class='mcard-head'>{group_name}</div>"
                f"<table class='mcard-tbl'><tbody>{row_html}</tbody></table>"
                f"</div>"
            )
        return f"<div class='mdash'>{''.join(cards)}</div>"

    # ── fallback: minimal table from flat dict ──────────────────────────────
    strat_ret = metrics.get("total_return_pct", 0)
    rows_fb = [
        ("Initial Capital",  f"${metrics.get('initial_capital', 0):,.0f}"),
        ("Final Equity",     f"${metrics.get('final_equity', 0):,.2f}"),
        ("Total Return",     f"{strat_ret:.2f}%"),
        ("Annual Return",    f"{metrics.get('annual_return_pct', 0):.2f}%"),
        ("Sharpe Ratio",     f"{metrics.get('sharpe_ratio', 0):.3f}"),
        ("Max Drawdown",     f"{metrics.get('max_drawdown_pct', 0):.2f}%"),
        ("Win Rate",         f"{metrics.get('win_rate_pct', 0):.1f}%"),
        ("Total Trades",     str(metrics.get("total_trades", 0))),
        ("Total P&L",        f"${metrics.get('total_pnl', 0):,.2f}"),
        ("Total Commission", f"${metrics.get('total_commission', 0):,.2f}"),
    ]
    body = "".join(
        f"<tr><td>{k}</td><td class='val'>{v}</td></tr>" for k, v in rows_fb
    )
    return f"<table class='metrics'><tbody>{body}</tbody></table>"


def _trade_table(trades: list) -> str:
    if not trades:
        return "<p>No completed trades.</p>"
    headers = ["Time", "Ticker", "Action", "Qty", "Price", "Commission", "P&L"]
    rows_html = "".join(
        f"<tr>"
        f"<td>{t.timestamp.strftime('%Y-%m-%d %H:%M')}</td>"
        f"<td>{t.ticker}</td>"
        f"<td class='{'buy' if t.action=='BUY' else 'sell'}'>{t.action}</td>"
        f"<td>{t.quantity:,.0f}</td>"
        f"<td>${t.fill_price:,.4f}</td>"
        f"<td>${t.commission:,.2f}</td>"
        f"<td class='{'pos' if t.pnl >= 0 else 'neg'}'>${t.pnl:,.2f}</td>"
        f"</tr>"
        for t in trades
    )
    head = "".join(f"<th>{h}</th>" for h in headers)
    return f"<table class='trades'><thead><tr>{head}</tr></thead><tbody>{rows_html}</tbody></table>"


def _build_html(
    strategy_name: str,
    ticker: str,
    date_range: str,
    metrics: dict,
    fig_price: go.Figure,
    fig_equity: go.Figure,
    fig_dd: go.Figure,
    fig_monthly: go.Figure,
    trades: list,
    metrics_result=None,         # MetricsResult | None
    benchmark_label: "str | None" = None,
) -> str:
    import plotly

    plotlyjs = f'<script src="https://cdn.plot.ly/plotly-{plotly.__version__}.min.js"></script>'

    price_div = _fig_to_div(fig_price)
    equity_div = _fig_to_div(fig_equity)
    dd_div = _fig_to_div(fig_dd)
    monthly_div = _fig_to_div(fig_monthly)
    metrics_html = _metrics_dashboard(metrics, metrics_result, benchmark_label)
    trades_html = _trade_table(trades)
    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>{strategy_name} Backtest — {ticker}</title>
{plotlyjs}
<style>
  :root {{
    --bg: #121212; --surface: #1e1e1e; --accent: #42a5f5;
    --text: #e0e0e0; --muted: #9e9e9e; --pos: #66bb6a; --neg: #ef5350;
    --buy: #00e676; --sell: #ff1744;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: var(--bg); color: var(--text); font-family: 'Segoe UI', sans-serif; padding: 24px; }}
  h1 {{ color: var(--accent); font-size: 1.8rem; margin-bottom: 4px; }}
  h2 {{ color: var(--accent); font-size: 1.2rem; margin: 28px 0 12px; }}
  .subtitle {{ color: var(--muted); font-size: 0.95rem; margin-bottom: 20px; }}
  .generated {{ color: var(--muted); font-size: 0.8rem; margin-top: 40px; text-align: right; }}
  /* ── Metrics dashboard ─────────────────────────────────────── */
  .mdash {{
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
    gap: 16px;
    margin-bottom: 8px;
  }}
  .mcard {{
    background: var(--surface);
    border-radius: 8px;
    overflow: hidden;
  }}
  .mcard-head {{
    background: #252525;
    color: var(--accent);
    font-size: 0.78rem;
    font-weight: 700;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    padding: 8px 14px;
    border-bottom: 1px solid #333;
  }}
  table.mcard-tbl {{ border-collapse: collapse; width: 100%; }}
  table.mcard-tbl td {{ padding: 6px 14px; border-bottom: 1px solid #2a2a2a; font-size: 0.88rem; }}
  table.mcard-tbl tr:last-child td {{ border-bottom: none; }}
  .mlabel {{ color: var(--muted); }}
  .mval {{ text-align: right; font-weight: 600; color: var(--text); }}
  .mval.pos {{ color: var(--pos); }}
  .mval.neg {{ color: var(--neg); }}

  /* ── Fallback legacy metrics table ────────────────────────── */
  table.metrics {{ border-collapse: collapse; width: 100%; max-width: 560px; }}
  table.metrics th {{ padding: 8px 12px; color: var(--muted); font-weight: 500; text-align: right; border-bottom: 1px solid #444; }}
  table.metrics th:first-child {{ text-align: left; }}
  table.metrics td {{ padding: 8px 12px; border-bottom: 1px solid #333; }}
  table.metrics .val {{ text-align: right; font-weight: 600; color: var(--accent); }}
  table.metrics .bmark {{ text-align: right; font-weight: 600; color: #ffa726; }}

  table.trades {{ border-collapse: collapse; width: 100%; font-size: 0.85rem; margin-top: 8px; }}
  table.trades th {{ background: #2a2a2a; padding: 8px 10px; text-align: left; color: var(--muted); }}
  table.trades td {{ padding: 6px 10px; border-bottom: 1px solid #2a2a2a; }}
  table.trades .buy {{ color: var(--buy); font-weight: 600; }}
  table.trades .sell {{ color: var(--sell); font-weight: 600; }}
  table.trades .pos {{ color: var(--pos); }}
  table.trades .neg {{ color: var(--neg); }}

  .chart-wrap {{ background: var(--surface); border-radius: 8px; padding: 12px; margin-bottom: 20px; }}
  .overflow {{ overflow-x: auto; }}
</style>
</head>
<body>
<h1>{strategy_name} Backtest</h1>
<p class="subtitle">{ticker} &nbsp;|&nbsp; {date_range}</p>

<h2>Performance Metrics</h2>
{metrics_html}

<h2>Price Chart &amp; Trade Signals</h2>
<div class="chart-wrap">{price_div}</div>

<h2>Equity Curve vs Buy &amp; Hold{f' vs {benchmark_label}' if benchmark_label else ''}</h2>
<div class="chart-wrap">{equity_div}</div>

<h2>Drawdown</h2>
<div class="chart-wrap">{dd_div}</div>

<h2>Monthly Returns</h2>
<div class="chart-wrap">{monthly_div}</div>

<h2>Trade Log</h2>
<div class="overflow">{trades_html}</div>

<p class="generated">Generated {generated}</p>
</body>
</html>"""
