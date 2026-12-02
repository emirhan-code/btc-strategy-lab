"""Candle (price) data. Uses Binance's public data, no keys needed."""
from __future__ import annotations

import logging
import time

import ccxt
import pandas as pd

log = logging.getLogger(__name__)
COLUMNS = ["time", "open", "high", "low", "close", "volume"]


def retry(fn, attempts: int = 12, wait: float = 10):
    """Waits and retries on network errors.

    After the computer wakes from sleep, Wi-Fi reconnects a few seconds late;
    12 × 10 s = waits at most 2 minutes. Only used for reads:
    sending an order is never retried automatically.
    """
    for i in range(1, attempts + 1):
        try:
            return fn()
        except ccxt.NetworkError as e:
            if i == attempts:
                raise
            log.warning("Network error (%d/%d): %s. Retrying in %s s.", i, attempts, e, wait)
            time.sleep(wait)


def candle_table(raw: list, dur_ms: int, now_ms: int) -> pd.DataFrame:
    df = pd.DataFrame(raw, columns=COLUMNS)
    df["time"] = df["time"].astype("int64")
    df = df.drop_duplicates("time").sort_values("time").reset_index(drop=True)
    # The last candle whose time is not up has not "closed" yet; decisions only use closed candles.
    df["closed"] = df["time"] + dur_ms <= now_ms
    return df


class BinanceData:
    def __init__(self, symbol: str, timeframe: str, client=None):
        self.ex = client or ccxt.binance({"enableRateLimit": True})
        self.symbol = symbol
        self.timeframe = timeframe
        self.dur_ms = ccxt.Exchange.parse_timeframe(timeframe) * 1000

    def now_ms(self) -> int:
        return int(time.time() * 1000)

    def candles(self, count: int, timeframe: str | None = None) -> pd.DataFrame:
        timeframe = timeframe or self.timeframe
        dur = ccxt.Exchange.parse_timeframe(timeframe) * 1000
        raw = retry(
            lambda: self.ex.fetch_ohlcv(self.symbol, timeframe, limit=min(count + 1, 1000))
        )
        return candle_table(raw, dur, self.now_ms())

    def price(self) -> float:
        return float(retry(lambda: self.ex.fetch_ticker(self.symbol))["last"])

    def history(self, start_ms: int, end_ms: int | None = None) -> pd.DataFrame:
        """Downloads long-term data for backtests in chunks of 1000 candles."""
        end_ms = end_ms or self.now_ms()
        rows: list = []
        since = start_ms
        while since < end_ms:
            chunk = retry(
                lambda: self.ex.fetch_ohlcv(self.symbol, self.timeframe, since=since, limit=1000)
            )
            if not chunk:
                break
            rows.extend(chunk)
            since = chunk[-1][0] + self.dur_ms
            log.info("Downloaded: %d candles", len(rows))
        df = candle_table(rows, self.dur_ms, self.now_ms())
        df = df[(df["time"] < end_ms) & df["closed"]]
        return df.drop(columns="closed").reset_index(drop=True)


class CsvData:
    """For offline runs and tests: shows the candles in a CSV up to a given 'now'."""

    def __init__(self, df: pd.DataFrame, timeframe: str, now_ms: int):
        self.df = df[COLUMNS].copy()
        self.dur_ms = ccxt.Exchange.parse_timeframe(timeframe) * 1000
        self._now = now_ms

    def now_ms(self) -> int:
        return self._now

    def advance(self, now_ms: int) -> None:
        self._now = now_ms

    def candles(self, count: int, timeframe: str | None = None) -> pd.DataFrame:
        visible = self.df[self.df["time"] <= self._now]
        if timeframe == "1d":
            from .strategies import DAY_MS, to_daily

            d = to_daily(visible)[COLUMNS].tail(count + 1)
            return candle_table(d.values.tolist(), DAY_MS, self._now)
        last = visible.tail(count + 1).copy()
        if len(last) and last["time"].iloc[-1] + self.dur_ms > self._now:
            # Candle not closed yet: to avoid leaking the future only its open price is known.
            for col in ("high", "low", "close"):
                last.iloc[-1, last.columns.get_loc(col)] = last["open"].iloc[-1]
        return candle_table(last.values.tolist(), self.dur_ms, self._now)

    def price(self) -> float:
        # The bot runs ~1 min after a candle opens; the price at that moment ≈ the open price.
        return float(self.df[self.df["time"] <= self._now]["open"].iloc[-1])
