#!/usr/bin/env python3
"""Strategy lab: races every candidate against buy-and-hold, DCA and the original bot.

    .venv/bin/python lab.py                  # downloads the data (a few minutes the first time) and runs
    .venv/bin/python lab.py --unlock         # AT THE VERY END, once: also evaluate the locked last 12 months
    .venv/bin/python lab.py --csv file.csv   # offline (e.g. the output of tools/synthetic_data.py)

Results are written to results/ and shown in the dashboard's "Lab" tab.
Every run is added to results/trial_log.csv; each time you change the strategy code and try
again the number of trials grows and the "luck" correction gets stricter. That is on purpose.
"""
from __future__ import annotations

import argparse
import logging
import sys

import pandas as pd

from btclab.lab import report_text, run_lab
from btclab.settings import PROJECT, load

BINANCE_BTC_START = "2017-08-17"


def fetch_data(s, end: str | None, refresh: bool) -> pd.DataFrame:
    from btclab.data import BinanceData

    end = end or (pd.Timestamp.now(tz="UTC").normalize()).strftime("%Y-%m-%d")
    name = f"history_{s.symbol.replace('/', '')}_4h_{BINANCE_BTC_START}_{end}.csv"
    path = PROJECT / "data" / name
    if path.exists() and not refresh:
        return pd.read_csv(path)
    print("Downloading 4-hour data from Binance (the first time can take a few minutes)...")
    d = BinanceData(s.symbol, "4h")
    df = d.history(int(pd.Timestamp(BINANCE_BTC_START, tz="UTC").timestamp() * 1000),
                   int(pd.Timestamp(end, tz="UTC").timestamp() * 1000))
    path.parent.mkdir(exist_ok=True)
    df.to_csv(path, index=False)
    return df


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Compare the strategy candidates honestly")
    p.add_argument("--csv", help="use this 4-hour candle file instead of Binance")
    p.add_argument("--end", help="end date of the data YYYY-MM-DD (default: today)")
    p.add_argument("--refresh", action="store_true", help="ignore the cache and download again")
    p.add_argument("--unlock", action="store_true",
                   help="also evaluate the locked final period (only at the end, once, for the finalist)")
    p.add_argument("--wf-start", default="2018-01-01", help="walk-forward start (default 2018-01-01)")
    p.add_argument("--lock-months", type=int, default=12)
    p.add_argument("--train-months", type=int, default=24)
    p.add_argument("--test-months", type=int, default=6)
    p.add_argument("--step-months", type=int, default=6)
    p.add_argument("--config", help="settings file (default: config.toml)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    s = load(args.config)
    df = pd.read_csv(args.csv) if args.csv else fetch_data(s, args.end, args.refresh)
    print(f"{s.symbol}: {len(df)} 4-hour candles. Budget {s.starting_capital:g} {s.quote}, "
          f"fee {s.fee_rate * 100:g}%, slippage {s.slippage * 100:g}%\n")

    summary = PROJECT / "results" / "lab_summary.json"
    if args.unlock and summary.exists():
        import json

        previous = json.loads(summary.read_text(encoding="utf-8"))
        if previous.get("lock", {}).get("opened"):
            print("WARNING: the locked period has been opened before. If you looked at it and changed the "
                  "strategy, this period is no longer 'unseen'; interpret the result accordingly.\n")

    report = run_lab(df, s, wf_start=args.wf_start, lock_months=args.lock_months,
                     train_months=args.train_months, test_months=args.test_months, step_months=args.step_months,
                     unlock=args.unlock)
    print(report_text(report))
    print(f"\nDetails: {PROJECT / 'results'}/lab_summary.json  ·  Dashboard: .venv/bin/streamlit run dashboard.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
