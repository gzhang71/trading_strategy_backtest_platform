"""
Trading performance metrics calculator.

All metrics are computed from two inputs:
  • equity_series : pd.Series of portfolio value indexed by datetime
  • trades        : list of Trade objects (from backtest.portfolio)

The result is a MetricsResult dataclass whose to_dict() is backward-compatible
with the old Portfolio.get_metrics() return value, and whose to_groups() drives
the grouped card layout in the HTML report.

Metric catalogue
----------------
Returns
  total_return_pct        Total % return over the period
  annual_return_pct       CAGR (compound annual growth rate)
  total_pnl               Net P&L summed across all closed trades
  total_revenue           Gross sell proceeds (qty × fill_price, pre-commission)
  initial_capital         Starting portfolio value
  final_equity            Ending portfolio value

Risk
  volatility_annual_pct   Annualised std dev of bar returns (%)
  max_drawdown_pct        Largest peak-to-trough decline (%)
  avg_drawdown_pct        Mean of all drawdown observations below zero (%)
  max_drawdown_duration   Longest run of bars spent below a previous peak
  ulcer_index             RMS of % drawdowns (penalises depth AND duration)
  var_95_pct              Historical 95% Value-at-Risk (single-bar, %)
  var_99_pct              Historical 99% Value-at-Risk (single-bar, %)
  cvar_95_pct             Conditional VaR / Expected Shortfall at 95% (%)

Risk-Adjusted
  sharpe_ratio            Annualised Sharpe (rf = 0)
  sortino_ratio           Annualised Sortino (downside deviation denominator)
  calmar_ratio            CAGR / |max drawdown|
  recovery_factor         Total return / |max drawdown|

Trade Statistics
  total_trades            Number of round-trip (sell) trades
  winning_trades          Trades with pnl > 0
  losing_trades           Trades with pnl <= 0
  win_rate_pct            winning / total × 100
  profit_factor           gross_profit / |gross_loss|
  avg_win                 Mean P&L of winning trades
  avg_loss                Mean P&L of losing trades  (negative)
  largest_win             Best single trade P&L
  largest_loss            Worst single trade P&L  (negative)
  max_consecutive_wins    Longest winning streak
  max_consecutive_losses  Longest losing streak

Costs
  total_commission        Sum of all commissions paid
  commission_per_trade    total_commission / total_trades

Benchmark-relative  (populated by with_benchmark(); None if no benchmark)
  benchmark_return_pct    Benchmark total return over the same period
  alpha_annual_pct        Jensen's alpha (annualised, %)
  beta                    Portfolio beta vs benchmark
  correlation             Return correlation vs benchmark
  information_ratio       Excess return / tracking error (annualised)
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class MetricsResult:
    # Returns
    initial_capital: float
    final_equity: float
    total_return_pct: float
    annual_return_pct: float
    total_pnl: float
    total_revenue: float

    # Risk
    volatility_annual_pct: float
    max_drawdown_pct: float
    avg_drawdown_pct: float
    max_drawdown_duration: int          # bars
    ulcer_index: float
    var_95_pct: float
    var_99_pct: float
    cvar_95_pct: float

    # Risk-adjusted
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float
    recovery_factor: float

    # Trade stats
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate_pct: float
    profit_factor: float                # float('inf') when no losing trades
    avg_win: float
    avg_loss: float
    largest_win: float
    largest_loss: float
    max_consecutive_wins: int
    max_consecutive_losses: int

    # Costs
    total_commission: float
    commission_per_trade: float

    # Benchmark (None until with_benchmark() is called)
    benchmark_label: str = ""
    benchmark_return_pct: float | None = None
    alpha_annual_pct: float | None = None
    beta: float | None = None
    correlation: float | None = None
    information_ratio: float | None = None

    # Internal: keep the equity series for with_benchmark()
    _equity: pd.Series = field(default=None, repr=False, compare=False)
    _bars_per_year: float = field(default=252 * 6.5, repr=False, compare=False)

    # ------------------------------------------------------------------
    # Benchmark enrichment
    # ------------------------------------------------------------------

    def with_benchmark(
        self,
        benchmark_prices: pd.Series,
        label: str = "SPY",
    ) -> MetricsResult:
        """
        Return a copy of self with benchmark-relative metrics filled in.
        benchmark_prices must be a pd.Series indexed by the same timestamp
        type as the equity series.
        """
        result = copy.copy(self)
        result.benchmark_label = label

        clean = benchmark_prices.dropna()
        if clean.empty or len(clean) < 2:
            return result

        result.benchmark_return_pct = round(
            (clean.iloc[-1] / clean.iloc[0] - 1) * 100, 2
        )

        if self._equity is None or len(self._equity) < 2:
            return result

        # Align benchmark to equity timestamps
        bm = clean.reindex(self._equity.index, method="ffill").dropna()
        eq_aligned = self._equity.reindex(bm.index)

        strat_r = eq_aligned.pct_change().dropna()
        bm_r = bm.pct_change().dropna()
        both = pd.concat([strat_r, bm_r], axis=1).dropna()
        if len(both) < 2:
            return result

        sr = both.iloc[:, 0]
        br = both.iloc[:, 1]

        bm_var = br.var()
        result.beta = round(sr.cov(br) / bm_var, 4) if bm_var > 0 else None
        alpha_per_bar = sr.mean() - (result.beta or 0) * br.mean()
        result.alpha_annual_pct = round(alpha_per_bar * self._bars_per_year * 100, 3)
        result.correlation = round(sr.corr(br), 4)

        excess = sr - br
        tracking_err = excess.std()
        result.information_ratio = (
            round(excess.mean() / tracking_err * math.sqrt(self._bars_per_year), 3)
            if tracking_err > 0
            else None
        )
        return result

    # ------------------------------------------------------------------
    # Export helpers
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        """
        Flat dict that is a superset of the old Portfolio.get_metrics() format.
        All original keys are preserved so existing callers keep working.
        """
        d = {
            # --- original keys (backward compat) ---
            "initial_capital":     self.initial_capital,
            "final_equity":        self.final_equity,
            "total_return_pct":    self.total_return_pct,
            "annual_return_pct":   self.annual_return_pct,
            "total_pnl":           self.total_pnl,
            "total_commission":    self.total_commission,
            "sharpe_ratio":        self.sharpe_ratio,
            "max_drawdown_pct":    self.max_drawdown_pct,
            "win_rate_pct":        self.win_rate_pct,
            "total_trades":        self.total_trades,
            "winning_trades":      self.winning_trades,
            # --- new keys ---
            "total_revenue":           self.total_revenue,
            "volatility_annual_pct":   self.volatility_annual_pct,
            "avg_drawdown_pct":        self.avg_drawdown_pct,
            "max_drawdown_duration":   self.max_drawdown_duration,
            "ulcer_index":             self.ulcer_index,
            "var_95_pct":              self.var_95_pct,
            "var_99_pct":              self.var_99_pct,
            "cvar_95_pct":             self.cvar_95_pct,
            "sortino_ratio":           self.sortino_ratio,
            "calmar_ratio":            self.calmar_ratio,
            "recovery_factor":         self.recovery_factor,
            "losing_trades":           self.losing_trades,
            "profit_factor":           self.profit_factor,
            "avg_win":                 self.avg_win,
            "avg_loss":                self.avg_loss,
            "largest_win":             self.largest_win,
            "largest_loss":            self.largest_loss,
            "max_consecutive_wins":    self.max_consecutive_wins,
            "max_consecutive_losses":  self.max_consecutive_losses,
            "commission_per_trade":    self.commission_per_trade,
            "benchmark_label":         self.benchmark_label,
            "benchmark_return_pct":    self.benchmark_return_pct,
            "alpha_annual_pct":        self.alpha_annual_pct,
            "beta":                    self.beta,
            "correlation":             self.correlation,
            "information_ratio":       self.information_ratio,
        }
        return d

    def to_groups(self) -> dict[str, list[tuple[str, str, str]]]:
        """
        Return metrics organised into display groups.
        Each value is a tuple: (label, formatted_value, css_class).
        css_class is one of: 'pos', 'neg', '' (neutral).
        """
        def _s(v: float) -> str:
            return "pos" if v > 0 else ("neg" if v < 0 else "")

        pf = (
            f"{self.profit_factor:.2f}×"
            if self.profit_factor != float("inf")
            else "∞"
        )

        groups: dict[str, list[tuple[str, str, str]]] = {}

        groups["Returns"] = [
            ("Initial Capital",        f"${self.initial_capital:,.0f}",          ""),
            ("Final Equity",           f"${self.final_equity:,.2f}",             _s(self.final_equity - self.initial_capital)),
            ("Total Return",           f"{self.total_return_pct:+.2f}%",         _s(self.total_return_pct)),
            ("Annualized Return",      f"{self.annual_return_pct:+.2f}%",        _s(self.annual_return_pct)),
            ("Total P&L",              f"${self.total_pnl:+,.2f}",               _s(self.total_pnl)),
            ("Total Revenue",          f"${self.total_revenue:,.2f}",            ""),
        ]

        groups["Risk"] = [
            ("Annualized Volatility",  f"{self.volatility_annual_pct:.2f}%",     ""),
            ("Max Drawdown",           f"{self.max_drawdown_pct:.2f}%",          "neg"),
            ("Avg Drawdown",           f"{self.avg_drawdown_pct:.2f}%",          "neg" if self.avg_drawdown_pct < 0 else ""),
            ("Max DD Duration",        f"{self.max_drawdown_duration} bars",     ""),
            ("Ulcer Index",            f"{self.ulcer_index:.4f}",                ""),
            ("VaR 95%  (1 bar)",       f"{self.var_95_pct:.2f}%",               "neg"),
            ("VaR 99%  (1 bar)",       f"{self.var_99_pct:.2f}%",               "neg"),
            ("CVaR 95%  (1 bar)",      f"{self.cvar_95_pct:.2f}%",              "neg"),
        ]

        groups["Risk-Adjusted"] = [
            ("Sharpe Ratio",           f"{self.sharpe_ratio:.3f}",               _s(self.sharpe_ratio)),
            ("Sortino Ratio",          f"{self.sortino_ratio:.3f}",              _s(self.sortino_ratio)),
            ("Calmar Ratio",           f"{self.calmar_ratio:.3f}",               _s(self.calmar_ratio)),
            ("Recovery Factor",        f"{self.recovery_factor:.3f}",            _s(self.recovery_factor)),
        ]

        groups["Trade Statistics"] = [
            ("Total Trades",           str(self.total_trades),                   ""),
            ("Winning / Losing",       f"{self.winning_trades} / {self.losing_trades}", ""),
            ("Win Rate",               f"{self.win_rate_pct:.1f}%",              _s(self.win_rate_pct - 50)),
            ("Profit Factor",          pf,                                        _s(self.profit_factor - 1 if self.profit_factor != float("inf") else 1)),
            ("Avg Win",                f"${self.avg_win:,.2f}",                  "pos"),
            ("Avg Loss",               f"${self.avg_loss:,.2f}",                 "neg" if self.avg_loss < 0 else ""),
            ("Largest Win",            f"${self.largest_win:,.2f}",              "pos"),
            ("Largest Loss",           f"${self.largest_loss:,.2f}",             "neg" if self.largest_loss < 0 else ""),
            ("Max Consec. Wins",       str(self.max_consecutive_wins),           ""),
            ("Max Consec. Losses",     str(self.max_consecutive_losses),         ""),
        ]

        groups["Costs"] = [
            ("Total Commission",       f"${self.total_commission:,.2f}",         "neg" if self.total_commission > 0 else ""),
            ("Commission / Trade",     f"${self.commission_per_trade:,.2f}",     ""),
        ]

        if self.benchmark_label:
            rows: list[tuple[str, str, str]] = []
            if self.benchmark_return_pct is not None:
                rows.append(("Total Return", f"{self.benchmark_return_pct:+.2f}%", _s(self.benchmark_return_pct)))
            if self.alpha_annual_pct is not None:
                rows.append(("Alpha (annual)", f"{self.alpha_annual_pct:+.3f}%", _s(self.alpha_annual_pct)))
            if self.beta is not None:
                rows.append(("Beta", f"{self.beta:.4f}", ""))
            if self.correlation is not None:
                rows.append(("Correlation", f"{self.correlation:.4f}", ""))
            if self.information_ratio is not None:
                rows.append(("Information Ratio", f"{self.information_ratio:.3f}", _s(self.information_ratio)))
            if rows:
                groups[f"vs {self.benchmark_label}"] = rows

        return groups


# ---------------------------------------------------------------------------
# Calculator
# ---------------------------------------------------------------------------

class MetricsCalculator:
    """
    Stateless: call MetricsCalculator.compute(...) directly.
    """

    @staticmethod
    def compute(
        equity_series: pd.Series,
        trades: list,
        initial_capital: float,
        bars_per_year: float = 252 * 6.5,
    ) -> MetricsResult:
        """
        Parameters
        ----------
        equity_series : pd.Series
            Portfolio value indexed by datetime.  One entry per bar.
        trades        : list[Trade]
            All trades recorded by Portfolio (both BUY and SELL).
        initial_capital : float
        bars_per_year : float
            252 × 6.5 for hourly US equity bars (default).
            Use 252 for daily bars, 252 × 390 for minute bars.
        """
        eq = equity_series.dropna()
        if eq.empty or len(eq) < 2:
            return MetricsCalculator._empty(initial_capital)

        returns = eq.pct_change().dropna()
        close_trades = [
            t for t in trades if getattr(t, "realized_quantity", 0) > 0
        ]

        # ── Returns ────────────────────────────────────────────────────
        total_return_pct = (eq.iloc[-1] / initial_capital - 1) * 100
        n_bars = len(eq)
        years = n_bars / bars_per_year
        annual_return_pct = (
            (eq.iloc[-1] / initial_capital) ** (1 / max(years, 1 / 252)) - 1
        ) * 100
        total_pnl = sum(t.pnl for t in close_trades)
        total_revenue = sum(
            t.realized_quantity * t.fill_price * getattr(t, "contract_multiplier", 1)
            for t in close_trades
        )

        # ── Risk ───────────────────────────────────────────────────────
        vol_annual_pct = returns.std() * math.sqrt(bars_per_year) * 100

        rolling_max = eq.cummax()
        dd_pct = (eq - rolling_max) / rolling_max * 100
        max_dd_pct = float(dd_pct.min())
        neg_dd = dd_pct[dd_pct < 0]
        avg_dd_pct = float(neg_dd.mean()) if not neg_dd.empty else 0.0
        max_dd_dur = MetricsCalculator._max_dd_duration(dd_pct)
        ulcer = math.sqrt((dd_pct ** 2).mean())

        r_arr = returns.values
        var_95 = float(np.percentile(r_arr, 5) * 100)
        var_99 = float(np.percentile(r_arr, 1) * 100)
        threshold_95 = np.percentile(r_arr, 5)
        tail = r_arr[r_arr <= threshold_95]
        cvar_95 = float(tail.mean() * 100) if len(tail) > 0 else var_95

        # ── Risk-adjusted ──────────────────────────────────────────────
        mean_r = returns.mean()
        std_r = returns.std()
        sharpe = float(mean_r / std_r * math.sqrt(bars_per_year)) if std_r > 0 else 0.0

        down = returns[returns < 0]
        down_std = math.sqrt((down ** 2).mean()) if not down.empty else 0.0
        sortino = float(mean_r / down_std * math.sqrt(bars_per_year)) if down_std > 0 else 0.0

        calmar = (
            annual_return_pct / abs(max_dd_pct) if max_dd_pct != 0 else 0.0
        )
        recovery = (
            total_return_pct / abs(max_dd_pct) if max_dd_pct != 0 else 0.0
        )

        # ── Trade stats ────────────────────────────────────────────────
        n_trades = len(close_trades)
        wins = [t for t in close_trades if t.pnl > 0]
        losses = [t for t in close_trades if t.pnl <= 0]
        n_wins = len(wins)
        n_losses = len(losses)
        win_rate = n_wins / n_trades * 100 if n_trades > 0 else 0.0

        gross_profit = sum(t.pnl for t in wins)
        gross_loss = abs(sum(t.pnl for t in losses))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float("inf")

        avg_win = gross_profit / n_wins if n_wins > 0 else 0.0
        avg_loss = sum(t.pnl for t in losses) / n_losses if n_losses > 0 else 0.0
        largest_win = max((t.pnl for t in wins), default=0.0)
        largest_loss = min((t.pnl for t in losses), default=0.0)

        outcomes = [t.pnl > 0 for t in close_trades]
        max_c_wins = MetricsCalculator._max_streak(outcomes, True)
        max_c_losses = MetricsCalculator._max_streak(outcomes, False)

        # ── Costs ──────────────────────────────────────────────────────
        total_comm = sum(t.commission for t in trades)
        comm_per_trade = total_comm / n_trades if n_trades > 0 else 0.0

        return MetricsResult(
            initial_capital=round(initial_capital, 2),
            final_equity=round(float(eq.iloc[-1]), 2),
            total_return_pct=round(total_return_pct, 2),
            annual_return_pct=round(annual_return_pct, 2),
            total_pnl=round(total_pnl, 2),
            total_revenue=round(total_revenue, 2),
            volatility_annual_pct=round(vol_annual_pct, 2),
            max_drawdown_pct=round(max_dd_pct, 2),
            avg_drawdown_pct=round(avg_dd_pct, 2),
            max_drawdown_duration=max_dd_dur,
            ulcer_index=round(ulcer, 4),
            var_95_pct=round(var_95, 3),
            var_99_pct=round(var_99, 3),
            cvar_95_pct=round(cvar_95, 3),
            sharpe_ratio=round(sharpe, 3),
            sortino_ratio=round(sortino, 3),
            calmar_ratio=round(calmar, 3),
            recovery_factor=round(recovery, 3),
            total_trades=n_trades,
            winning_trades=n_wins,
            losing_trades=n_losses,
            win_rate_pct=round(win_rate, 1),
            profit_factor=round(profit_factor, 3) if profit_factor != float("inf") else float("inf"),
            avg_win=round(avg_win, 2),
            avg_loss=round(avg_loss, 2),
            largest_win=round(largest_win, 2),
            largest_loss=round(largest_loss, 2),
            max_consecutive_wins=max_c_wins,
            max_consecutive_losses=max_c_losses,
            total_commission=round(total_comm, 2),
            commission_per_trade=round(comm_per_trade, 2),
            _equity=eq,
            _bars_per_year=bars_per_year,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _max_dd_duration(dd_pct: pd.Series) -> int:
        max_dur = 0
        cur = 0
        for v in dd_pct:
            if v < 0:
                cur += 1
                max_dur = max(max_dur, cur)
            else:
                cur = 0
        return max_dur

    @staticmethod
    def _max_streak(outcomes: list[bool], value: bool) -> int:
        max_run = 0
        cur = 0
        for o in outcomes:
            if o == value:
                cur += 1
                max_run = max(max_run, cur)
            else:
                cur = 0
        return max_run

    @staticmethod
    def _empty(initial_capital: float) -> MetricsResult:
        return MetricsResult(
            initial_capital=initial_capital, final_equity=initial_capital,
            total_return_pct=0.0, annual_return_pct=0.0,
            total_pnl=0.0, total_revenue=0.0,
            volatility_annual_pct=0.0, max_drawdown_pct=0.0,
            avg_drawdown_pct=0.0, max_drawdown_duration=0,
            ulcer_index=0.0, var_95_pct=0.0, var_99_pct=0.0, cvar_95_pct=0.0,
            sharpe_ratio=0.0, sortino_ratio=0.0, calmar_ratio=0.0, recovery_factor=0.0,
            total_trades=0, winning_trades=0, losing_trades=0,
            win_rate_pct=0.0, profit_factor=0.0,
            avg_win=0.0, avg_loss=0.0, largest_win=0.0, largest_loss=0.0,
            max_consecutive_wins=0, max_consecutive_losses=0,
            total_commission=0.0, commission_per_trade=0.0,
        )
