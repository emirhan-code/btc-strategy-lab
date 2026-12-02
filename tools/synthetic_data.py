#!/usr/bin/env python3
"""Generates fake 4-hour candle data for offline runs.

    python tools/synthetic_data.py data/sample.csv

The price switches randomly between uptrend, downtrend and sideways periods.
It does not replace the real market; it only shows that the code works.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

DUR_MS = 4 * 3600 * 1000


def generate(n_candles: int = 4000, seed: int = 7, start_price: float = 30000.0,
             start_ms: int = 1_640_995_200_000) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    regimes = np.array([0.0012, -0.0010, 0.0])  # up, down, sideways (average return per candle)
    regime, returns = 2, []
    for _ in range(n_candles):
        if rng.random() < 0.01:
            regime = int(rng.integers(0, 3))
        returns.append(regimes[regime] + rng.normal(0, 0.012))
    close = start_price * np.exp(np.cumsum(returns))
    open_ = np.concatenate([[start_price], close[:-1]]) * (1 + rng.normal(0, 0.001, n_candles))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n_candles)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n_candles)))
    time = start_ms + np.arange(n_candles, dtype=np.int64) * DUR_MS  # default 2022-01-01 UTC
    return pd.DataFrame({"time": time, "open": open_, "high": high, "low": low,
                         "close": close, "volume": rng.uniform(100, 1000, n_candles)})


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "data/sample.csv"
    generate().to_csv(out, index=False)
    print(f"Written: {out}")
