"""Trend-following building blocks. Pure functions: the live bot and the backtest use the same code.

Rule:
- An uptrend means the fast EMA is above the slow EMA.
- If there is a trend and we have not been stopped out during this trend yet: BUY.
- Stop: entry price - atr_multiplier × ATR. As the price rises the stop moves up, never down.
- When the trend ends: SELL. Long only (spot), no short selling and no leverage.
"""
from __future__ import annotations

import pandas as pd

BUY, SELL, HOLD = "BUY", "SELL", "HOLD"


def ema(series: pd.Series, period: int) -> pd.Series:
    """Exponential moving average: an average that gives more weight to recent prices."""
    return series.ewm(span=period, adjust=False).mean()


def atr(df: pd.DataFrame, period: int) -> pd.Series:
    """Average true range: how much a candle typically moves (in price units)."""
    prev = df["close"].shift(1)
    true_range = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1 / period, adjust=False).mean()


def warmup_candles(s) -> int:
    """Number of candles needed before the averages settle."""
    return s.slow_ema * 4 + s.atr_period


def prepare(df: pd.DataFrame, s) -> pd.DataFrame:
    df = df.copy().reset_index(drop=True)
    df["ema_fast"] = ema(df["close"], s.fast_ema)
    df["ema_slow"] = ema(df["close"], s.slow_ema)
    df["atr"] = atr(df, s.atr_period)
    df["trend"] = df["ema_fast"] > df["ema_slow"]
    # Time of the candle where the current trend (or no-trend period) started
    group = (df["trend"] != df["trend"].shift()).cumsum()
    df["trend_start"] = df.groupby(group)["time"].transform("first")
    return df


def decide(last, has_position: bool, last_exit_candle: int | None) -> tuple[str, str]:
    """What to do based on the last closed candle, with a short reason."""
    if has_position:
        if not last.trend:
            return SELL, "Trend ended (fast EMA crossed below the slow EMA)"
        return HOLD, "Trend continues, keeping the position"
    if not last.trend:
        return HOLD, "No trend"
    if last_exit_candle is not None and last_exit_candle >= last.trend_start:
        return HOLD, "Stopped out in this trend, waiting for a new one"
    return BUY, "Uptrend"


def initial_stop(entry: float, atr_value: float, s) -> float:
    return entry - s.atr_multiplier * atr_value


def update_stop(old_stop: float, close: float, atr_value: float, s) -> float:
    """Trailing stop: only moves up."""
    return max(old_stop, close - s.atr_multiplier * atr_value)


def position_size(capital: float, entry: float, stop: float, s) -> float:
    """Amount such that hitting the stop loses capital × risk_per_trade.

    Example: 1000 USDT, 1% risk -> at most 10 USDT lost at the stop.
    Entry 60000, stop 58000 -> risk per unit 2000 -> 10/2000 = 0.005 BTC.
    """
    unit_risk = entry - stop
    if unit_risk <= 0 or entry <= 0:
        return 0.0
    amount = capital * s.risk_per_trade / unit_risk
    cap = capital * s.max_position_fraction / entry
    return max(0.0, min(amount, cap))


def trading_capital(capital: float, s) -> float:
    """Capital used for position sizing. In "fixed" mode profits are not traded."""
    if s.capital_mode == "fixed":
        return min(capital, s.starting_capital)
    return capital
