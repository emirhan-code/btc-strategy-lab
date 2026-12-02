#!/usr/bin/env python3
"""Backtest: tries ONE strategy on historical Binance data and compares it with buy-and-hold.
Use lab.py to compare the candidates honestly; this tool is for a quick look.

    .venv/bin/python backtest.py --start 2021-01-01
    .venv/bin/python backtest.py --start 2021-01-01 --strategy momentum_28d_stop
    .venv/bin/python backtest.py --start 2023-01-01 --end 2024-12-31
    .venv/bin/python backtest.py --csv data/sample.csv     # offline

Results are written to results/ and shown as charts in the dashboard (streamlit run dashboard.py).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

import pandas as pd

from btclab.backtester import run, summary_text
from btclab.settings import PROJECT, load


def ms(date: str) -> int:
    return int(pd.Timestamp(date, tz="UTC").timestamp() * 1000)


def fetch_data(s, start: str, end: str | None, refresh: bool) -> pd.DataFrame:
    from btclab.data import BinanceData

    name = f"history_{s.symbol.replace('/', '')}_{s.timeframe}_{start}_{end or 'now'}.csv"
    cache = PROJECT / "data" / name
    if cache.exists() and not refresh and end:
        return pd.read_csv(cache)
    d = BinanceData(s.symbol, s.timeframe)
    df = d.history(ms(start), ms(end) if end else None)
    cache.parent.mkdir(exist_ok=True)
    df.to_csv(cache, index=False)
    return df


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Try a strategy on historical data")
    p.add_argument("--start", default="2021-01-01", help="YYYY-MM-DD (default 2021-01-01)")
    p.add_argument("--end", help="YYYY-MM-DD (default: today)")
    p.add_argument("--csv", help="use this CSV file instead of Binance")
    p.add_argument("--refresh", action="store_true", help="ignore the cache and download again")
    p.add_argument("--config", help="settings file (default: config.toml)")
    p.add_argument("--capital", type=float, help="override starting_capital for this run")
    p.add_argument("--capital-mode", choices=["compound", "fixed"], help="override capital_mode for this run")
    p.add_argument("--strategy", help="try this instead of the strategy in the config")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    overrides = {}
    if args.capital:
        overrides["starting_capital"] = args.capital
    if args.capital_mode:
        overrides["capital_mode"] = args.capital_mode
    if args.strategy:
        overrides["strategy"] = args.strategy
    s = load(args.config, **overrides)
    df = pd.read_csv(args.csv) if args.csv else fetch_data(s, args.start, args.end, args.refresh)
    print(f"{s.symbol} {s.timeframe}: {len(df)} candles\n")

    result = run(df, s)
    print(summary_text(result.summary))

    out = PROJECT / "results"
    out.mkdir(exist_ok=True)
    result.equity.to_csv(out / "backtest_equity.csv", index=False)
    result.trades.to_csv(out / "backtest_trades.csv", index=False)
    settings = {k: getattr(s, k) for k in ("strategy", "symbol", "timeframe", "fast_ema", "slow_ema",
                                           "atr_period", "atr_multiplier", "risk_per_trade", "capital_mode",
                                           "starting_capital", "fee_rate", "slippage")}
    (out / "backtest_summary.json").write_text(
        json.dumps({**result.summary, "settings": settings}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nResults: {out}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
