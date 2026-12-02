#!/usr/bin/env python3
"""Pass/fail check for a 2-3 month trial (paper / demo / testnet).

    .venv/bin/python trial_check.py                 # fetches data from Binance and replays the trial
    .venv/bin/python trial_check.py --csv file.csv  # offline replay

The trial does not measure profitability; it measures whether the code, the orders, the stop and
the sleep schedule work correctly. Making money does NOT mean "pass" and losing does NOT mean "fail".
Even a good strategy often loses money over 2-3 months.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

import pandas as pd

from btclab.backtester import DUR4, run
from btclab.settings import PROJECT, load
from btclab.strategies import FAMILIES, create

DELAY_TOLERANCE = 6  # a decision made up to 6 candles (24 h) late because of sleep still counts as matching


def family_of(name: str) -> str:
    return next(k for k, v in FAMILIES.items() if name in v)


def replay(s, strategy: str, first_candle: int, csv: str | None, df: pd.DataFrame | None = None):
    if df is not None:
        pass
    elif csv:
        df = pd.read_csv(csv)
    else:
        from btclab.data import BinanceData

        d = BinanceData(s.symbol, "4h")
        df = d.history(first_candle - 1000 * 86_400_000)  # ~1000 days earlier so the indicators warm up
    return run(df, s, create(strategy, s), first_decision_ms=first_candle)


def check(s, db, csv: str | None = None, df: pd.DataFrame | None = None,
          log_path=None, lab_path=None) -> tuple[list[dict], dict]:
    log_path = log_path or PROJECT / "logs" / "bot.log"
    lab_path = lab_path or PROJECT / "results" / "lab_summary.json"
    decisions = pd.read_sql("SELECT * FROM decisions ORDER BY id", db)
    trades = pd.read_sql("SELECT * FROM trades ORDER BY id", db)
    equity = pd.read_sql("SELECT * FROM equity ORDER BY time", db)
    if decisions.empty:
        raise SystemExit("No decisions recorded yet; run the bot for a while first.")
    strategies = decisions["strategy"].dropna().unique().tolist()
    strategy = strategies[-1] if strategies else s.strategy
    info = {"strategy": strategy, "mode": s.mode,
            "start": pd.to_datetime(decisions["time"].iloc[0], unit="ms", utc=True),
            "end": pd.to_datetime(decisions["time"].iloc[-1], unit="ms", utc=True),
            "runs": len(decisions), "warnings": []}
    if len(strategies) > 1:
        info["warnings"].append(f"The strategy changed during the trial ({', '.join(strategies)}); "
                                "the trial should be restarted (from scratch, with a new database).")
    rows = []

    def add(name, status, detail):
        rows.append({"check": name, "status": status, "detail": detail})

    # 1) Signal match: compare with a backtest replayed on the same candles
    first_candle = int(decisions["candle_time"].iloc[0])
    bt = replay(s, strategy, first_candle, csv, df)
    last_candle = int(decisions["candle_time"].iloc[-1])
    engine = []
    for r in bt.trades.itertuples():
        decision_candle = r.time if r.reason == "stop" else r.time - DUR4
        if decision_candle <= last_candle:
            side = r.side if r.reason != "reduce" else "REDUCE"
            engine.append((decision_candle, "STOP" if r.reason == "stop" else side))
    live = [(int(r.candle_time), r.decision if r.decision != "BUY+SELL" else "BUY")
            for r in decisions.itertuples() if r.decision in ("BUY", "SELL", "REDUCE", "BUY+SELL")]
    live += [(int(t) - int(t) % DUR4, "STOP") for t in trades.loc[
        trades["reason"].isin(["stop", "stop_gapped"]), "time"]]
    unmatched_engine, used = [], set()
    for e_candle, e_side in engine:
        match = [i for i, (l_candle, l_side) in enumerate(live) if i not in used and l_side == e_side
                 and e_candle <= l_candle <= e_candle + DELAY_TOLERANCE * DUR4]
        if match:
            used.add(match[0])
        else:
            unmatched_engine.append((e_candle, e_side))
    unmatched_live = [x for i, x in enumerate(live) if i not in used]
    t = lambda ms: pd.to_datetime(ms, unit="ms", utc=True).strftime("%m-%d %H:%M")  # noqa: E731
    if not engine and not live:
        add("Signal match", "INFO", "No trade signals during the trial (normal for slow strategies)")
    else:
        details = []
        if unmatched_engine:
            details.append("in the backtest but not live: " +
                           ", ".join(f"{side} {t(c)}" for c, side in unmatched_engine[:5]))
        if unmatched_live:
            details.append("live but not in the backtest: " +
                           ", ".join(f"{side} {t(c)}" for c, side in unmatched_live[:5]))
        add("Signal match", "PASS" if not details else "FAIL",
            f"{len(engine)} backtest events, {len(live)} live events" +
            (" — all the same (or at most 24 h late)" if not details else " | " + " | ".join(details)))

    # 2) Execution quality: slippage and fees
    measured = trades.dropna(subset=["expected_price"])
    if s.mode == "paper":
        add("Execution quality", "INFO", "In paper mode slippage is an assumption; measuring it needs demo/testnet")
    elif measured.empty:
        add("Execution quality", "INFO", "No trades to measure")
    else:
        slip = measured.apply(lambda r: r.price / r.expected_price - 1 if r.side == "BUY"
                              else 1 - r.price / r.expected_price, axis=1)
        fee = (measured["fee"] / measured["value"]).mean()
        ok = slip.median() <= s.slippage and slip.quantile(0.9) <= 2 * s.slippage and fee <= s.fee_rate * 1.1
        add("Execution quality", "PASS" if ok else "FAIL",
            f"slippage median {slip.median() * 100:.3f}%, 90th percentile {slip.quantile(0.9) * 100:.3f}% "
            f"(assumed {s.slippage * 100:.3f}%), average fee {fee * 100:.3f}%")

    # 3) Operations: positions without a stop, run intervals, errors
    uses_stop = create(strategy, s).uses_stop
    no_stop = int(((decisions["position"] == 1) & (decisions["has_stop"] == 0)).sum()) if uses_stop else 0
    gaps = decisions["time"].diff().dropna() / 3_600_000
    missed = int((gaps > 4.5).sum())
    longest = float(gaps.max()) if len(gaps) else 0.0
    failures = 0
    if log_path.exists():
        failures = sum("Run failed" in line for line in log_path.read_text(encoding="utf-8").splitlines())
    add("Operations", "FAIL" if no_stop else "PASS",
        f"runs with an open position but no stop: {no_stop}; gaps longer than 4 hours: {missed} "
        f"(longest {longest:.0f} h); failed runs (in the log): {failures}")

    # 4) Exchange rules
    problem = trades["reason"].isin(["unsellable", "stop_failed", "missing"]).sum()
    rejected = 0
    if log_path.exists():
        rejected = sum(("rejected" in line or "Could not place the stop order" in line)
                       for line in log_path.read_text(encoding="utf-8").splitlines())
    add("Exchange rules", "PASS" if problem == 0 and rejected == 0 else "FAIL",
        f"problem closes: {problem}, rejected orders/stops (in the log): {rejected}")

    # 5) Tracking error: live P&L vs the replayed backtest
    live_pnl = float(equity["equity"].iloc[-1] - s.starting_capital) if len(equity) else 0.0
    e = bt.equity[bt.equity["time"] <= last_candle]
    engine_pnl = float(e["strategy"].iloc[-1] - s.starting_capital) if len(e) else 0.0
    budget = float(trades["value"].abs().sum()) * (s.fee_rate + s.slippage) + 0.005 * s.starting_capital
    diff = abs(live_pnl - engine_pnl)
    add("Tracking error", "PASS" if diff <= budget else "FAIL",
        f"live {live_pnl:+.2f}, backtest {engine_pnl:+.2f}, difference {diff:.2f} (budget {budget:.2f} {s.quote})")

    # 6) Sanity bound: inside the lab's expected band?
    ret = live_pnl / s.starting_capital
    value = equity["equity"]
    dd = float((1 - value / value.cummax()).max()) if len(value) else 0.0
    if not lab_path.exists():
        add("Sanity bound", "INFO", "No lab result (run lab.py first)")
    else:
        band = json.loads(lab_path.read_text(encoding="utf-8"))["bootstrap"].get(family_of(strategy), {}).get("90")
        if not band:
            add("Sanity bound", "INFO", "No band was calculated for this strategy")
        else:
            inside = band["return_p5"] <= ret <= band["return_p95"] and dd <= band["dd_p95"]
            other_failure = any(x["status"] == "FAIL" for x in rows)
            status = "PASS" if inside else ("FAIL" if other_failure else "INFO")
            add("Sanity bound", status,
                f"return {ret * 100:+.1f}% (90-day expected band {band['return_p5'] * 100:+.1f}% – "
                f"{band['return_p95'] * 100:+.1f}%), drawdown {dd * 100:.1f}% (band top {band['dd_p95'] * 100:.1f}%)")
    return rows, info


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Pass/fail check for the trial period")
    p.add_argument("--csv", help="4-hour candle file for the replay (offline)")
    p.add_argument("--config", help="settings file (default: config.toml)")
    args = p.parse_args(argv)
    s = load(args.config)
    if not s.database.exists():
        print(f"No journal found: {s.database}")
        return 1
    db = sqlite3.connect(f"file:{s.database}?mode=ro", uri=True)
    rows, info = check(s, db, args.csv)
    days = (info["end"] - info["start"]).days
    print(f"Trial: {info['mode']} mode, strategy {info['strategy']}, "
          f"{info['start']:%Y-%m-%d} -> {info['end']:%Y-%m-%d} ({days} days, {info['runs']} runs)\n")
    for w in info["warnings"]:
        print("WARNING:", w)
    for r in rows:
        print(f"  [{r['status']:4}] {r['check']}: {r['detail']}")
    failed = [r for r in rows if r["status"] == "FAIL"]
    print()
    if failed:
        print("RESULT: FAILED. Find and fix the cause of the FAIL lines above; after the fix the trial starts again.")
    elif days < 60:
        print(f"RESULT: No problems so far, but the trial is only {days} days old. Complete at least 60-90 days.")
    else:
        print("RESULT: PASSED. The code, orders and stops work as expected. Next step: a few weeks live with the "
              "smallest amount (e.g. 25 USD) to measure real slippage.")
    print("Reminder: making money does not mean 'pass' and losing money does not mean 'fail'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
