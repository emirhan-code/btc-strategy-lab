"""Backtest engine. Runs every strategy candidate with the same rules as the live bot.

To stay realistic:
- The decision is made at the 4-hour candle close; the trade happens at the next candle's open
  (the live bot also runs ~1 min after the candle closes).
- Daily data is built from 4-hour candles by UTC day; only closed days are used.
- Fees and slippage are deducted on every trade (cost_multiplier allows 2×, 3× stress tests).
- The stop is hit if the candle's low touches it; if the price opened below the stop
  we sell at the open. The risk that the limit order never fills in a crash is not modelled.
- Exchange rules: amounts rounded down to the step size, minimum order value (stop orders too).
- The risk guard's daily/drawdown limits are not applied here; only the strategy itself is measured.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .strategies import Context, create, daily_index, to_daily
from .strategy import trading_capital

DUR4 = 4 * 3600 * 1000
SAFETY_MARGIN = 0.999


@dataclass
class Result:
    equity: pd.DataFrame    # time, strategy, buy_hold, in_position, exposure
    trades: pd.DataFrame    # time, side, reason, price, amount, value, pnl
    summary: dict


def max_drawdown(value: pd.Series) -> float:
    return float((1 - value / value.cummax()).max())


def target_changed(target: float, last_target: float, has_position: bool) -> bool:
    return round(target, 6) != round(last_target, 6) or (target > 0) != has_position


def run(raw: pd.DataFrame, s, strategy=None, cost_multiplier: float = 1.0,
        first_decision_ms: int | None = None) -> Result:
    """first_decision_ms: if given, indicators use all the data but the first decision is made at
    this candle (used by the trial check to start in cash at the same moment as the live bot)."""
    strat = strategy or create(s.strategy, s)
    d4 = (raw[["time", "open", "high", "low", "close", "volume"]]
          .sort_values("time").drop_duplicates("time").reset_index(drop=True))
    d4["time"] = d4["time"].astype("int64")
    dd = to_daily(d4)
    strat.prepare(d4, dd)
    T = d4["time"].to_numpy()
    O, H, Lo, C = (d4[col].to_numpy(float) for col in ("open", "high", "low", "close"))
    i1d = daily_index(T, DUR4, dd["time"].to_numpy())

    start = strat.warmup_4h
    if strat.daily_warmup:
        ok = (i1d >= strat.daily_warmup).nonzero()[0]
        if len(ok) == 0:
            raise ValueError("Data too short for this strategy (not enough daily warm-up)")
        start = max(start, int(ok[0]))
    if first_decision_ms is not None:
        start = max(start, int(np.searchsorted(T, first_decision_ms)))
    if len(d4) <= start + 10:
        raise ValueError(f"Data too short: {len(d4)} candles, at least {start + 10} needed")

    fee, slip = s.fee_rate * cost_multiplier, s.slippage * cost_multiplier
    step, min_value, limit_buffer = s.amount_step, s.min_notional, s.stop_limit_buffer

    def round_down(m: float) -> float:
        return round(math.floor(m / step + 1e-9) * step, 12)

    st = {"cash": float(s.starting_capital), "pos": None, "dust": 0.0, "target": 0.0,
          "last_exit": None, "fees": 0.0}
    trades, rows, skipped = [], [], set()

    def equity(P: float) -> float:
        pos = st["pos"]
        return st["cash"] + (pos["amount"] * P * (1 - fee) if pos else 0.0)

    def sell(amount: float, p: float, reason: str, candle: int, t: int) -> None:
        pos = st["pos"]
        gross = amount * p
        f = gross * fee
        st["cash"] += gross - f
        st["fees"] += f
        cost = pos["cost"] * amount / pos["amount"]
        trades.append({"time": t, "side": "SELL", "reason": reason, "price": p, "amount": amount,
                       "value": gross - f, "pnl": gross - f - cost})
        pos["cost"] -= cost
        pos["amount"] = round(pos["amount"] - amount, 12)
        if pos["amount"] <= 1e-12:
            st["pos"], st["last_exit"], st["target"] = None, candle, 0.0

    def apply(decision, P: float, candle: int, t: int) -> None:
        pos, target, opened = st["pos"], decision.target_share, False
        if target is not None and target_changed(target, st["target"], pos is not None):
            if target <= 0:
                if pos:
                    sell(pos["amount"], P * (1 - slip), "signal", candle, t)
                st["target"] = 0.0
            else:
                current = pos["amount"] * P if pos else 0.0
                gap = target * trading_capital(equity(P), s) - current
                if gap >= min_value:
                    amount = round_down(gap / P)
                    expected = round_down(amount * (1 - fee) + st["dust"])
                    total = (pos["amount"] if pos else 0.0) + expected
                    if pos is None and decision.stop_distance:
                        stop = P - decision.stop_distance
                    else:
                        stop = decision.stop or (pos["stop"] if pos and pos["stop"] > 0 else None)
                    floor = stop * (1 - limit_buffer) if stop else P
                    if (stop is not None and not 0 < stop < P * SAFETY_MARGIN) \
                            or amount * P < min_value or total * floor < min_value * 1.02:
                        skipped.add(candle)
                        return
                    fill = P * (1 + slip)
                    cost = amount * fill
                    st["cash"] -= cost
                    st["fees"] += amount * fee * fill
                    net = amount * (1 - fee) + st["dust"]
                    held = round_down(net)
                    st["dust"] = max(0.0, net - held)
                    if pos is None:
                        stop = fill - decision.stop_distance if decision.stop_distance else (decision.stop or 0.0)
                        st["pos"] = pos = {"amount": held, "cost": cost, "stop": stop, "time": t}
                    else:
                        pos["amount"] += held
                        pos["cost"] += cost
                        if decision.stop:
                            pos["stop"] = decision.stop
                    trades.append({"time": t, "side": "BUY", "reason": "signal", "price": fill,
                                   "amount": held, "value": cost, "pnl": float("nan")})
                    st["target"], opened = target, True
                elif gap <= -min_value and pos:
                    q = round_down(-gap / P)
                    left = pos["amount"] - q
                    floor = pos["stop"] * (1 - limit_buffer) if pos["stop"] > 0 else P
                    if not (q * P < min_value or left * P < 2 * min_value or left * floor < min_value * 1.02):
                        sell(q, P * (1 - slip), "reduce", candle, t)
                    st["target"] = target
                else:
                    st["target"] = target
        pos = st["pos"]
        if pos is not None and not opened and decision.stop is not None and decision.stop > 0:
            wanted = decision.stop
            same = pos["stop"] > 0 and abs(wanted - pos["stop"]) <= pos["stop"] * 0.002
            if not same and wanted < P * SAFETY_MARGIN and pos["amount"] * wanted * (1 - limit_buffer) >= min_value * 1.02:
                pos["stop"] = wanted

    pending = None
    for i in range(start, len(d4)):
        t = int(T[i])
        # 1) Apply the decision made at the previous close at this candle's open
        if pending is not None:
            apply(pending[0], O[i], pending[1], t)
            pending = None
        # 2) Was the stop hit inside this candle?
        pos = st["pos"]
        if pos is not None and pos["stop"] > 0 and Lo[i] <= pos["stop"]:
            sell(pos["amount"], min(O[i], pos["stop"]) * (1 - slip), "stop", t, t)
        # 3) Decision at the candle close
        pos = st["pos"]
        c = Context(i, int(i1d[i]), pos is not None, pos["stop"] if pos else 0.0, st["last_exit"])
        pending = (strat.decide(c), t)
        value = equity(C[i])
        btc = pos["amount"] * C[i] * (1 - fee) if pos else 0.0
        rows.append((t, value, pos is not None, btc / value if value > 0 else 0.0, C[i]))

    eq = pd.DataFrame(rows, columns=["time", "strategy", "in_position", "exposure", "close"])
    first = O[start] * (1 + slip)
    eq["buy_hold"] = s.starting_capital / first * (1 - fee) * eq["close"] * (1 - fee)
    eq = eq.drop(columns="close")
    tr = pd.DataFrame(trades, columns=["time", "side", "reason", "price", "amount", "value", "pnl"])
    summary = summarize(eq, tr, s, st["fees"], st["pos"] is not None)
    summary["skipped_small_budget"] = len(skipped)
    summary["strategy_name"] = strat.name
    summary["strategy_description"] = strat.description
    return Result(eq, tr, summary)


def summarize(eq: pd.DataFrame, tr: pd.DataFrame, s, fees: float, open_at_end: bool) -> dict:
    b = float(s.starting_capital)
    mid = len(eq) // 2

    def ret(series, i, j):
        return float(series.iloc[j] / series.iloc[i] - 1)

    sells = tr[tr["side"] == "SELL"]
    winners = sells[sells["pnl"] > 0]
    losers = sells[sells["pnl"] <= 0]
    net = float(sells["pnl"].sum())
    date = lambda ms: pd.to_datetime(ms, unit="ms", utc=True).strftime("%Y-%m-%d")  # noqa: E731
    return {
        "start": date(eq["time"].iloc[0]),
        "end": date(eq["time"].iloc[-1]),
        "candles": int(len(eq)),
        "starting_capital": b,
        "final_equity": round(float(eq["strategy"].iloc[-1]), 2),
        "strategy_return": round(float(eq["strategy"].iloc[-1] / b - 1), 4),
        "buy_hold_return": round(float(eq["buy_hold"].iloc[-1] / b - 1), 4),
        "strategy_max_drawdown": round(max_drawdown(eq["strategy"]), 4),
        "buy_hold_max_drawdown": round(max_drawdown(eq["buy_hold"]), 4),
        "trades": int(len(sells)),
        "win_rate": round(float(len(winners) / len(sells)), 4) if len(sells) else 0.0,
        "avg_win": round(float(winners["pnl"].mean()), 2) if len(winners) else 0.0,
        "avg_loss": round(float(losers["pnl"].mean()), 2) if len(losers) else 0.0,
        "stop_exits": int((sells["reason"] == "stop").sum()),
        "best_trade_share": round(float(sells["pnl"].max() / net), 4) if net > 0 else None,
        "total_fees": round(fees, 2),
        "time_in_market": round(float(eq["in_position"].mean()), 4),
        "first_half_strategy": round(ret(eq["strategy"], 0, mid), 4),
        "first_half_buy_hold": round(ret(eq["buy_hold"], 0, mid), 4),
        "second_half_strategy": round(ret(eq["strategy"], mid, -1), 4),
        "second_half_buy_hold": round(ret(eq["buy_hold"], mid, -1), 4),
        "open_at_end": bool(open_at_end),
        "capital_mode": s.capital_mode,
    }


def summary_text(o: dict) -> str:
    pct = lambda x: f"{x * 100:+.1f}%"  # noqa: E731
    lines = [
        f"Strategy: {o.get('strategy_name', '?')} ({o.get('strategy_description', '')})",
        f"Period: {o['start']} -> {o['end']} ({o['candles']} candles)",
        "",
        f"{'':28}{'Strategy':>12}{'Buy & hold':>12}",
        f"{'Total return':28}{pct(o['strategy_return']):>12}{pct(o['buy_hold_return']):>12}",
        f"{'Max drawdown':28}{format(o['strategy_max_drawdown'] * 100, '.1f') + '%':>12}"
        f"{format(o['buy_hold_max_drawdown'] * 100, '.1f') + '%':>12}",
        f"{'First-half return':28}{pct(o['first_half_strategy']):>12}{pct(o['first_half_buy_hold']):>12}",
        f"{'Second-half return':28}{pct(o['second_half_strategy']):>12}{pct(o['second_half_buy_hold']):>12}",
        "",
        f"Final equity: {o['final_equity']:.2f} (start {o['starting_capital']:.2f})",
        f"Sell trades: {o['trades']}  (stop exits: {o['stop_exits']})",
        f"Win rate: {o['win_rate'] * 100:.1f}%",
        f"Average win / loss: {o['avg_win']:+.2f} / {o['avg_loss']:+.2f}",
        f"Fees paid: {o['total_fees']:.2f}",
        f"Time in market: {o['time_in_market'] * 100:.1f}%",
    ]
    if o.get("skipped_small_budget"):
        lines.append(f"Buy decisions skipped because the budget is small: {o['skipped_small_budget']} "
                     "(due to the exchange's minimum order value)")
    if o["open_at_end"]:
        lines.append("Note: a position is open at the end of the period, valued at the last price.")
    return "\n".join(lines)
