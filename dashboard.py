"""Bot dashboard:  .venv/bin/streamlit run dashboard.py"""
from __future__ import annotations

import json
import sqlite3

import pandas as pd
import streamlit as st

from btclab.settings import PROJECT, load

st.set_page_config(page_title="BTC Strategy Lab", layout="wide")
st.title("BTC Strategy Lab")


def to_dates(series: pd.Series) -> pd.Series:
    """Milliseconds -> UTC timestamps (shown without a time zone)."""
    return pd.to_datetime(series, unit="ms", utc=True).dt.tz_localize(None)


def max_drawdown(series: pd.Series) -> float:
    return float((1 - series / series.cummax()).max()) if len(series) else 0.0


try:
    settings = load()
    start_capital = float(settings.starting_capital)
except Exception as e:  # noqa: BLE001
    settings, start_capital = None, None
    st.warning(f"Could not read config.toml: {e}")

bot_tab, lab_tab, test_tab = st.tabs(["Bot status", "Lab", "Single backtest"])

with bot_tab:
    dbs = sorted((PROJECT / "data").glob("*.db"))
    if not dbs:
        st.info("The bot has not run yet. To start it: `.venv/bin/python bot.py`")
    else:
        names = [d.stem for d in dbs]
        default = names.index(settings.mode) if settings and settings.mode in names else 0
        mode = st.selectbox("Mode", names, index=default)
        con = sqlite3.connect(f"file:{PROJECT / 'data' / (mode + '.db')}?mode=ro", uri=True)
        equity = pd.read_sql("SELECT time, equity, price FROM equity ORDER BY time", con)
        trades = pd.read_sql("SELECT * FROM trades ORDER BY id DESC", con)
        decisions = pd.read_sql("SELECT * FROM decisions ORDER BY id DESC LIMIT 100", con)
        pos = pd.read_sql("SELECT * FROM position", con)
        con.close()

        if equity.empty:
            st.info("No records yet.")
        else:
            first = start_capital or float(equity["equity"].iloc[0])
            now = float(equity["equity"].iloc[-1])
            sells = trades[trades["side"] == "SELL"]
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Equity", f"{now:,.2f}", f"{(now / first - 1) * 100:+.2f}%")
            c2.metric("Max drawdown", f"{max_drawdown(equity['equity']) * 100:.1f}%")
            c3.metric("Closed trades", len(sells))
            win_rate = (sells["pnl"] > 0).mean() * 100 if len(sells) else 0
            c4.metric("Win rate", f"{win_rate:.0f}%")

            if pos.empty:
                st.write("No open position.")
            else:
                p = pos.iloc[0]
                last_price = float(equity["price"].iloc[-1])
                stop = f"stop {p['stop']:,.2f}" if p["stop"] > 0 else "no stop"
                st.success(f"Open position: {p['amount']:.5f} @ {p['entry_price']:,.2f} | "
                           f"{stop} | last price {last_price:,.2f}")

            chart = equity.assign(date=to_dates(equity["time"])).set_index("date")
            st.subheader("Equity (UTC)")
            st.line_chart(chart[["equity"]])

            st.subheader("Trades")
            if trades.empty:
                st.write("No trades yet.")
            else:
                st.dataframe(trades.assign(time=to_dates(trades["time"])).drop(columns="id"),
                             hide_index=True, width="stretch")

            st.subheader("Latest decisions")
            columns = ["time", "candle", "strategy", "close", "decision", "note"]
            st.dataframe(
                decisions.assign(time=to_dates(decisions["time"]), candle=to_dates(decisions["candle_time"]))
                .reindex(columns=columns),
                hide_index=True, width="stretch",
            )

with lab_tab:
    path = PROJECT / "results" / "lab_summary.json"
    if not path.exists():
        st.info("The lab has not run yet. To run it: `.venv/bin/python lab.py`")
    else:
        r = json.loads(path.read_text(encoding="utf-8"))
        wf = r["walk_forward"]
        st.caption(f"{r['date']} · data {r['data']['start']} -> {r['data']['end']} · unseen period "
                   f"{wf['oos_start']} -> {wf['oos_end']} ({wf['n_windows']} windows) · lock "
                   f"{'OPENED' if r['lock']['opened'] else 'closed'} (after {r['lock']['start']})")
        st.info(r["recommendation"])

        def pct(x):
            return "—" if x is None else f"{x * 100:+.1f}%"

        def num(x):
            return "—" if x is None else f"{x:.2f}"

        rows = []
        for name in ["buy_hold", "dca", "trend", "trend_filter", "momentum", "breakout"]:
            m = r["metrics"][name]
            rows.append({"": name, "CAGR": pct(m["cagr"]), "Max drawdown": pct(-(m["max_dd"] or 0)),
                         "Sharpe": num(m["sharpe"]), "Calmar": num(m["calmar"]),
                         "Avg BTC share": "—" if "exposure" not in m else f"{m['exposure'] * 100:.0f}%",
                         "Sells": str(m.get("trades", "—")),
                         "Verdict": r["scorecards"].get(name, {}).get("verdict", "benchmark")})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

        e = pd.read_csv(PROJECT / "results" / "lab_curves.csv", index_col="date", parse_dates=True)
        st.subheader("Equity in the unseen test periods (1 = start)")
        st.line_chart(e)

        family = st.selectbox("Scorecard details", ["trend_filter", "momentum", "breakout", "trend"])
        t = r["scorecards"][family]
        st.write(f"**{t['verdict']}** · chosen variants: {', '.join(r['selections'][family])}")
        st.dataframe(pd.DataFrame([{"#": row["no"], "Criterion": row["criterion"],
                                    "Status": {True: "✓", False: "✗", None: "·"}[row["passed"]],
                                    "Details": row["detail"]} for row in t["rows"]]),
                     hide_index=True, width="stretch")
        st.caption(f"Trials in the trial log: {r['n_trials']}. Best Sharpe expected by luck ≈ "
                   f"{num(r['expected_best_sharpe_by_luck'])}. Educational tool, not financial advice.")

with test_tab:
    path = PROJECT / "results"
    if not (path / "backtest_equity.csv").exists():
        st.info("No backtest yet. To run one: `.venv/bin/python backtest.py --start 2021-01-01`")
    else:
        summary = json.loads((path / "backtest_summary.json").read_text(encoding="utf-8"))
        eq = pd.read_csv(path / "backtest_equity.csv")
        st.caption(f"{summary.get('strategy_name', '')} · {summary['start']} -> {summary['end']} · "
                   f"{summary['candles']} candles")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Strategy return", f"{summary['strategy_return'] * 100:+.1f}%")
        c2.metric("Buy & hold return", f"{summary['buy_hold_return'] * 100:+.1f}%")
        c3.metric("Strategy max drawdown", f"{summary['strategy_max_drawdown'] * 100:.1f}%")
        c4.metric("Buy & hold max drawdown", f"{summary['buy_hold_max_drawdown'] * 100:.1f}%")

        st.line_chart(eq.assign(date=to_dates(eq["time"])).set_index("date")[["strategy", "buy_hold"]])

        halves = pd.DataFrame({
            "": ["First half", "Second half"],
            "Strategy": [f"{summary['first_half_strategy'] * 100:+.1f}%",
                         f"{summary['second_half_strategy'] * 100:+.1f}%"],
            "Buy & hold": [f"{summary['first_half_buy_hold'] * 100:+.1f}%",
                           f"{summary['second_half_buy_hold'] * 100:+.1f}%"],
        })
        st.subheader("The two halves of the period")
        st.caption("If the strategy only works in one half, it may be luck or specific to that period.")
        st.dataframe(halves, hide_index=True)

        st.write(f"Trades: {summary['trades']} · Win rate: {summary['win_rate'] * 100:.0f}% · "
                 f"Fees: {summary['total_fees']:.2f} · Time in market: {summary['time_in_market'] * 100:.0f}%")
        tr = pd.read_csv(path / "backtest_trades.csv")
        if not tr.empty:
            st.subheader("Trades")
            st.dataframe(tr.assign(time=to_dates(tr["time"])), hide_index=True, width="stretch")
