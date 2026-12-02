"""Strategy candidates. Both the live bot and the backtest engine use these classes.

Each strategy looks at the last closed candle and returns a Decision:
    target_share : None -> keep the position as it is
                   0    -> exit completely
                   >0   -> hold BTC worth this share of the bot's capital
    stop         : stop price that should sit on the exchange for an open position (None: no stop)
    stop_distance: if a new position is opened, stop = actual fill price - this distance

Candidates:
    ema_trend         : the original bot (4h EMA20/50 + 2.5×ATR trailing stop)
    ema_trend_sma50   : ema_trend + regime filter: daily close > daily SMA(50)
    ema_trend_ema150  : ema_trend + regime filter: daily close > daily EMA(150)
    momentum_28d      : weekly 28-day time-series momentum, no stop
    momentum_28d_stop : weekly 28-day momentum + 3×daily-ATR catastrophe stop
    breakout_ensemble : ensemble of 9 breakout lengths + 25% volatility target

Parameters come from published research and are deliberately NOT optimized.
"scale" is only used by the lab's plateau test (all lengths ×0.75 / ×1.25).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .strategy import atr, ema

DAY_MS = 86_400_000


@dataclass
class Decision:
    target_share: float | None
    stop: float | None
    reason: str
    stop_distance: float | None = None


@dataclass
class Context:
    i4h: int                        # index of the last closed 4-hour candle
    i1d: int                        # index of the last closed daily candle (-1: none)
    has_position: bool
    position_stop: float            # 0: no stop
    last_exit_candle: int | None    # candle time (ms) of the last full exit


def to_daily(d4: pd.DataFrame) -> pd.DataFrame:
    """UTC daily candles from 4-hour candles (only days with all 6 candles)."""
    day = d4["time"] // DAY_MS * DAY_MS
    g = d4.groupby(day).agg(open=("open", "first"), high=("high", "max"),
                            low=("low", "min"), close=("close", "last"),
                            volume=("volume", "sum"), count=("time", "size"))
    g = g[g["count"] == 6].drop(columns="count")
    return g.rename_axis("time").reset_index()


def daily_index(t4: np.ndarray, dur4: int, td: np.ndarray) -> np.ndarray:
    """For each 4h candle: index of the latest daily candle closed by its close (-1: none)."""
    if len(td) == 0:
        return np.full(len(t4), -1)
    return np.searchsorted(td + DAY_MS, t4 + dur4, side="right") - 1


class Strategy:
    name = ""
    description = ""
    daily_warmup = 0      # minimum daily candles needed for a decision
    daily_candles = 0     # number of daily candles to fetch when live
    uses_stop = True

    def __init__(self, s, scale: float = 1.0):
        self.s = s
        self.scale = scale
        self.warmup_4h = 0
        # Small state carried between live runs (stays empty in backtests).
        self.state: dict = {}
        self.new_state: dict = {}

    def L(self, n: int) -> int:
        return max(2, int(round(n * self.scale)))

    def prepare(self, d4: pd.DataFrame, dd: pd.DataFrame) -> None:
        raise NotImplementedError

    def decide(self, c: Context) -> Decision:
        raise NotImplementedError


class EmaTrend(Strategy):
    name = "ema_trend"
    description = "Original bot: 4h EMA20/50 trend + 2.5×ATR trailing stop"

    def prepare(self, d4, dd):
        s = self.s
        fast, slow, ap = self.L(s.fast_ema), self.L(s.slow_ema), self.L(s.atr_period)
        self.close = d4["close"].to_numpy(float)
        self.ema_f = ema(d4["close"], fast).to_numpy()
        self.ema_s = ema(d4["close"], slow).to_numpy()
        self.atr = atr(d4, ap).to_numpy()
        trend = pd.Series(self.ema_f > self.ema_s)
        group = (trend != trend.shift()).cumsum()
        self.trend = trend.to_numpy()
        self.trend_start = d4["time"].groupby(group.values).transform("first").to_numpy(copy=True)
        self.warmup_4h = slow * 4 + ap
        t = d4["time"].to_numpy()
        # Live, only the last ~166 days of candles are fetched. If a trend has been running since
        # the start of that window, its real start is remembered from earlier runs; otherwise the
        # "stopped out in this trend" rule could wrongly re-enter during long trends.
        st = self.state
        if len(t) and self.trend[0] and st.get("trend") and st.get("trend_start") is not None:
            first_group = int((group.values == group.values[0]).sum())
            if st["trend_start"] < t[0] and t[0] <= st.get("seen", -1) <= t[first_group - 1]:
                self.trend_start[:first_group] = st["trend_start"]
        if len(t):
            self.new_state = {"trend": bool(self.trend[-1]), "trend_start": int(self.trend_start[-1]),
                              "seen": int(t[-1])}

    def entry_allowed(self, c: Context) -> tuple[bool, str]:
        return True, ""

    def decide(self, c):
        s, i = self.s, c.i4h
        distance = s.atr_multiplier * self.atr[i]
        if c.has_position:
            if not self.trend[i]:
                return Decision(0.0, None, "Trend ended (fast EMA crossed below the slow EMA)")
            new = self.close[i] - distance
            if c.position_stop > 0:
                new = max(c.position_stop, new)  # a trailing stop never moves down
            return Decision(None, new, "Trend continues, keeping the position")
        if not self.trend[i]:
            return Decision(None, None, "No trend")
        if c.last_exit_candle is not None and c.last_exit_candle >= self.trend_start[i]:
            return Decision(None, None, "Stopped out in this trend, waiting for a new one")
        allowed, reason = self.entry_allowed(c)
        if not allowed:
            return Decision(None, None, reason)
        if not distance > 0:
            return Decision(None, None, "ATR could not be calculated")
        # Share such that hitting the stop loses risk_per_trade of capital
        share = min(s.risk_per_trade * self.close[i] / distance, s.max_position_fraction)
        return Decision(share, None, "Uptrend", stop_distance=distance)


class EmaTrendFiltered(EmaTrend):
    """ema_trend + daily regime filter: new entries only while the daily close is above a long average."""

    def __init__(self, s, kind: str, scale: float = 1.0):
        super().__init__(s, scale)
        self.kind = kind
        if kind == "sma":
            self.name, self.length = "ema_trend_sma50", self.L(50)
            self.description = "ema_trend + daily SMA(50) regime filter"
            self.daily_warmup, self.daily_candles = self.length + 1, 150
        else:
            self.name, self.length = "ema_trend_ema150", self.L(150)
            self.description = "ema_trend + daily EMA(150) regime filter"
            self.daily_warmup, self.daily_candles = self.length * 2, 700

    def prepare(self, d4, dd):
        super().prepare(d4, dd)
        close = dd["close"]
        avg = close.rolling(self.length).mean() if self.kind == "sma" else ema(close, self.length)
        self.regime = ((close > avg) & avg.notna()).to_numpy(copy=True)
        self.regime[: self.daily_warmup] = False

    def entry_allowed(self, c):
        if c.i1d < 0 or not self.regime[c.i1d]:
            return False, "Regime filter off (daily price below the long average)"
        return True, ""


class Momentum28d(Strategy):
    """Weekly decision: hold BTC if the last 28 days' return is positive, otherwise wait in USDT."""

    def __init__(self, s, with_stop: bool, scale: float = 1.0):
        super().__init__(s, scale)
        self.with_stop = with_stop
        self.uses_stop = with_stop
        self.lookback = self.L(28)
        self.atr_p = self.L(14)
        self.name = "momentum_28d_stop" if with_stop else "momentum_28d"
        self.description = ("Weekly 28-day momentum" +
                            (" + 3×daily-ATR catastrophe stop" if with_stop else ", no stop"))
        self.daily_warmup = self.lookback + self.atr_p + 8
        self.daily_candles = 150

    def prepare(self, d4, dd):
        self.warmup_4h = 10
        close = dd["close"]
        self.r = (close / close.shift(self.lookback) - 1).to_numpy()
        self.atr_d = atr(dd, self.atr_p).to_numpy()
        self.td = dd["time"].to_numpy()
        monday = pd.to_datetime(dd["time"], unit="ms", utc=True).dt.day_of_week.to_numpy() == 0
        # for each day: index of the latest closed Monday candle
        idx = np.where(monday, np.arange(len(dd)), -1)
        self.last_monday = np.maximum.accumulate(idx) if len(idx) else idx

    def decide(self, c):
        if c.i1d < self.daily_warmup:
            return Decision(None, None, "Not enough daily data")
        m = self.last_monday[c.i1d]
        if m < self.daily_warmup or np.isnan(self.r[m]):
            return Decision(None, None, "Not enough daily data")
        positive = self.r[m] > 0
        ret = f"28-day return {self.r[m] * 100:+.1f}%"
        stop = (c.position_stop if c.position_stop > 0 else None)
        if c.has_position:
            if not positive:
                return Decision(0.0, None, f"{ret}, moving to cash")
            return Decision(None, stop, f"{ret}, holding BTC")
        if not positive:
            return Decision(None, None, f"{ret}, waiting in cash")
        decision_time = self.td[m] + DAY_MS  # close of the Monday candle
        if c.last_exit_candle is not None and c.last_exit_candle >= decision_time:
            return Decision(None, None, "Stopped out, waiting for the next weekly decision")
        distance = 3 * self.atr_d[m] if self.with_stop else None
        return Decision(self.s.max_position_fraction, None, f"{ret}, buying BTC", stop_distance=distance)


class BreakoutEnsemble(Strategy):
    """Vote of breakout signals at nine lengths, target share scaled down by volatility."""

    LENGTHS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
    TARGET_VOL = 0.25

    def __init__(self, s, scale: float = 1.0):
        super().__init__(s, scale)
        self.name = "breakout_ensemble"
        self.description = "Ensemble of 9 breakout lengths + 25% volatility target"
        self.lengths = [self.L(x) for x in self.LENGTHS]
        self.vol_p = self.L(90)
        self.daily_warmup = max(self.lengths) + self.vol_p
        self.daily_candles = 999
        n = getattr(s, "breakout_levels", 3)
        self.levels = np.array([j / n for j in range(n + 1)])

    def prepare(self, d4, dd):
        self.warmup_4h = 10
        c = dd["close"].to_numpy(float)
        n = len(c)
        count = np.zeros(n, int)
        lowest_stop = np.full(n, np.nan)
        for L in self.lengths:
            ser = pd.Series(c)
            high = ser.rolling(L).max().to_numpy()
            low = ser.rolling(L).min().to_numpy()
            prev_high = ser.rolling(L).max().shift(1).to_numpy()
            active, stop = False, np.nan
            for t in range(n):
                mid = (high[t] + low[t]) / 2
                if active:
                    if c[t] < stop:
                        active, stop = False, np.nan
                    else:
                        stop = max(stop, mid)
                if not active and not np.isnan(prev_high[t]) and c[t] > prev_high[t]:
                    active, stop = True, mid
                if active:
                    count[t] += 1
                    lowest_stop[t] = stop if np.isnan(lowest_stop[t]) else min(lowest_stop[t], stop)
        returns = pd.Series(c).pct_change()
        sigma = (returns.rolling(self.vol_p).std() * math.sqrt(365)).to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            k = np.minimum(1.0, self.TARGET_VOL / sigma)
        raw = count / len(self.lengths) * k
        self.count, self.stop, self.td = count, lowest_stop, dd["time"].to_numpy()
        self.raw = raw
        self.target = np.array([self.round_level(x) for x in raw])

    def round_level(self, x: float) -> float:
        if np.isnan(x):
            return 0.0
        diff = np.abs(self.levels - x)
        return float(self.levels[np.flatnonzero(diff <= diff.min() + 1e-12)[0]])  # ties: the smaller one

    def decide(self, c):
        j = c.i1d
        if j < self.daily_warmup:
            return Decision(None, None, "Not enough daily data")
        target = self.target[j]
        stop = float(self.stop[j]) if self.count[j] > 0 else None
        note = f"{self.count[j]}/9 breakouts active, level {target:.2f}"
        share = target * self.s.max_position_fraction
        if c.has_position:
            if target == 0:
                return Decision(0.0, None, note + ", exiting")
            return Decision(share, stop, note)
        if target == 0:
            return Decision(None, None, note)
        if c.last_exit_candle is not None and c.last_exit_candle >= self.td[j] + DAY_MS:
            return Decision(None, None, "Stopped out, waiting for the next daily decision")
        return Decision(share, stop, note + ", buying")


STRATEGIES = {
    "ema_trend": lambda s, k=1.0: EmaTrend(s, k),
    "ema_trend_sma50": lambda s, k=1.0: EmaTrendFiltered(s, "sma", k),
    "ema_trend_ema150": lambda s, k=1.0: EmaTrendFiltered(s, "ema", k),
    "momentum_28d": lambda s, k=1.0: Momentum28d(s, False, k),
    "momentum_28d_stop": lambda s, k=1.0: Momentum28d(s, True, k),
    "breakout_ensemble": lambda s, k=1.0: BreakoutEnsemble(s, k),
}

# Families: the lab picks one variant per family on each training window.
FAMILIES = {"trend": ["ema_trend"], "trend_filter": ["ema_trend_sma50", "ema_trend_ema150"],
            "momentum": ["momentum_28d", "momentum_28d_stop"], "breakout": ["breakout_ensemble"]}


def create(name: str, s, scale: float = 1.0) -> Strategy:
    if name not in STRATEGIES:
        raise ValueError(f"Unknown strategy: {name}. Options: {', '.join(STRATEGIES)}")
    return STRATEGIES[name](s, scale)
