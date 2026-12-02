#!/usr/bin/env python3
"""Trading bot: runs once and exits.

On every run:
  1. Fetches the latest 4-hour (and, if needed, daily) candles, including the ones missed while the computer was off.
  2. Checks whether the open position's stop was hit in the meantime.
  3. The selected strategy (config.toml -> strategy) sets a target share and a stop from the last closed candle.
  4. If the target changed it buys / sells / reduces; before buying it asks the risk guard.
  5. Writes everything to data/<mode>.db and a summary to logs/bot.log.

A systemd timer runs it every 4 hours. You can also run it by hand:
    .venv/bin/python bot.py              # normal run
    .venv/bin/python bot.py --status     # summary only
    .venv/bin/python bot.py --close-all
"""
from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler

import ccxt

from btclab.backtester import target_changed
from btclab.exchange import MISSING, Fill, PaperExchange
from btclab.journal import Journal
from btclab.risk import RiskGuard
from btclab.settings import PROJECT, load
from btclab.strategies import Context, Decision, create
from btclab.strategy import trading_capital

log = logging.getLogger("bot")
SAFETY_MARGIN = 0.999  # the stop must be at least 0.1% below the current price


def candle_start(t_ms: int, dur_ms: int) -> int:
    return t_ms - t_ms % dur_ms


def fmt_time(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000).strftime("%m-%d %H:%M")  # local time


class Bot:
    def __init__(self, s, data, exchange, journal: Journal, guard: RiskGuard, strategy=None):
        self.s, self.data, self.exchange, self.journal, self.guard = s, data, exchange, journal, guard
        self.strat = strategy or create(s.strategy, s)

    # ------------------------------------------------------------------ main flow
    def run(self, close_all: bool = False) -> str:
        s, st = self.s, self.strat
        now = self.data.now_ms()
        dur = self.data.dur_ms
        last_processed = int(self.journal.get_state("last_processed_candle", 0))
        pos = self.journal.position()

        # Data: if the bot was off for a long time, the stop check needs every candle since then.
        count = self._candles_to_fetch()
        if last_processed and pos is not None:
            count = max(count, int((now - last_processed) // dur) + 3)
        candles = self.data.candles(min(count, 999))
        if last_processed and pos is not None and candles["time"].min() > last_processed + dur:
            log.warning("The bot has not run for a very long time; some old candles could not be checked for the stop.")
        closed = candles[candles["closed"]].drop(columns="closed").reset_index(drop=True)
        daily = closed.iloc[0:0]
        if st.daily_warmup:
            d = self.data.candles(min(st.daily_candles, 999), "1d")
            daily = d[d["closed"]].drop(columns="closed").reset_index(drop=True)
            if len(daily) < st.daily_warmup + 1:
                raise RuntimeError(f"Not enough daily candles ({len(daily)}/{st.daily_warmup + 1})")
        key = f"strategy_state_{st.name}"
        st.state = json.loads(self.journal.get_state(key) or "{}")
        st.prepare(closed, daily)
        self.journal.set_state(key, json.dumps(st.new_state))
        if len(closed) < st.warmup_4h:
            raise RuntimeError(f"Not enough 4-hour candles ({len(closed)}/{st.warmup_4h})")
        last = closed.iloc[-1]
        price = self.exchange.price()

        # 1) Was the stop hit while the bot was off?
        if pos is not None and pos.stop > 0:
            result = self.exchange.check_stop(pos, candles[candles["time"] > last_processed])
            if result == MISSING:
                pos = self._repair_stop(pos, price, now)
            elif result is not None:
                pnl = self.journal.close_position(result, "stop", candle_start(result.time, dur))
                log.info("STOP was hit (%s): %.5f %s @ %.2f, P&L %+.2f %s",
                         fmt_time(result.time), result.amount, s.base, result.price, pnl, s.quote)
                pos = None
        # The stop triggered but its limit order did not fill in a fast drop: sell at market.
        if pos is not None and pos.stop > 0 and price < pos.stop:
            log.warning("Price (%.2f) is below the stop (%.2f) and the stop did not fill, selling at market.",
                        price, pos.stop)
            self._close(pos, "stop_gapped", candle_start(now, dur), price, now)
            pos = None
        self.journal.set_state("last_processed_candle", int(last.time))

        # 2) Decision
        last_exit = self.journal.get_state("last_exit_candle")
        c = Context(len(closed) - 1, len(daily) - 1, pos is not None,
                    pos.stop if pos else 0.0, int(last_exit) if last_exit else None)
        decision = Decision(0.0, None, "Manual close (--close-all)") if close_all else st.decide(c)

        # 3) Apply
        action, reason = self._apply(decision, price, now, int(last.time), manual=close_all)

        # 4) Record
        self.journal.record_decision(now, int(last.time), float(last.close), action, reason,
                                     st.name, decision.target_share)
        equity = self._equity(price)
        self.journal.record_equity(now, equity, price)
        log.info("[%s/%s] close at %s: %.2f | %s: %s | Equity %.2f %s",
                 s.mode, st.name, fmt_time(int(last.time) + dur), last.close,
                 action, reason, equity, s.quote)
        return action

    def _candles_to_fetch(self) -> int:
        # The most 4h candles one request can fetch (~166 days); more than enough for the averages.
        return 999

    # ------------------------------------------------------------------ applying decisions
    def _apply(self, decision: Decision, price: float, now: int, candle: int, manual: bool = False):
        pos = self.journal.position()
        last_target = float(self.journal.get_state("target", 0) or 0)
        action, reason, target = "HOLD", decision.reason, decision.target_share
        traded = False

        if target is not None and target_changed(target, last_target, pos is not None):
            if target <= 0:
                if pos:
                    self._close(pos, "manual" if manual else "signal", candle, price, now)
                    action = "SELL"
                self.journal.set_state("target", 0)
            else:
                current = pos.amount * price if pos else 0.0
                gap = target * trading_capital(self._equity(price), self.s) - current
                min_value = self.exchange.min_notional()
                if gap >= min_value:
                    action, reason = self._increase(pos, gap, decision, price, now, candle)
                    traded = action in ("BUY", "BUY+SELL")
                elif gap <= -min_value and pos:
                    action, extra = self._reduce(pos, -gap, target, price, now, candle)
                    reason += extra
                    traded = action == "REDUCE"
                else:
                    self.journal.set_state("target", target)

        pos = self.journal.position()
        if pos is not None and not traded and decision.stop is not None and decision.stop > 0:
            reason += self._move_stop(pos, decision.stop, price, now, candle)
        return action, reason

    def _increase(self, pos, gap: float, decision: Decision, price: float, now: int, candle: int):
        s = self.s
        allowed, why = self.guard.entry_allowed(self._equity(price), now)
        if not allowed:
            log.warning("Blocked by the risk guard: %s", why)
            return "BLOCKED", why
        amount = min(gap, self.exchange.free_quote() * 0.98) / price
        amount = self.exchange.round_amount(amount)

        # The exchange's minimum order value applies to the buy and to the stop order.
        dust = self._dust()
        expected = self.exchange.round_amount(amount * (1 - s.fee_rate) + dust)
        total = (pos.amount if pos else 0.0) + expected
        if pos is None and decision.stop_distance:
            stop = price - decision.stop_distance
        else:
            stop = decision.stop or (pos.stop if pos and pos.stop > 0 else None)
        if stop is not None and not 0 < stop < price * SAFETY_MARGIN:
            return "BLOCKED", "Invalid stop distance"
        min_value = self.exchange.min_notional()
        floor = stop * (1 - s.stop_limit_buffer) if stop else price
        if amount * price < min_value or total * floor < min_value * 1.02:
            return "BLOCKED", (f"Budget too small: the order would be {amount * price:.2f} and the stop order "
                               f"{total * floor:.2f} {s.quote}; the exchange minimum is {min_value:.2f} {s.quote}")

        fill = self.exchange.market_buy(amount, now)
        # After the fee, the amount no longer fits the exchange step; the leftover (dust) is added to the next buy.
        net = fill.net_amount + dust
        held = self.exchange.round_amount(net)
        self.journal.set_state("dust", max(0.0, net - held))
        if pos is None:
            stop = fill.price - decision.stop_distance if decision.stop_distance else decision.stop
        else:
            self.exchange.cancel_stop(pos.stop_id)  # remove the old one, a new one covers the total amount
        new_amount = (pos.amount if pos else 0.0) + held
        stop_id = self._place_stop(new_amount, stop) if stop else None
        self.journal.add_to_position(fill, held, stop or 0.0, stop_id, expected=price)
        self.journal.set_state("target", decision.target_share)
        log.info("BOUGHT: %.5f %s @ %.2f (%.2f %s)%s", held, s.base, fill.price, fill.value,
                 s.quote, f", stop {stop:.2f}" if stop else ", no stop")
        if stop and stop_id is None:
            log.error("Could not place the stop, closing the position immediately for safety.")
            self._close(self.journal.position(), "stop_failed", candle, price, now)
            return "BUY+SELL", "Bought, but sold immediately because the stop could not be placed"
        extra = f", stop {stop:.2f}" if stop else ""
        return "BUY", f"{decision.reason} | {held:.5f} {s.base} @ {fill.price:.2f}{extra}"

    def _reduce(self, pos, value: float, target: float, price: float, now: int, candle: int):
        s = self.s
        min_value = self.exchange.min_notional()
        q = self.exchange.round_amount(value / price)
        left = pos.amount - q
        floor = pos.stop * (1 - s.stop_limit_buffer) if pos.stop > 0 else price
        self.journal.set_state("target", target)
        if q * price < min_value or left * price < 2 * min_value or left * floor < min_value * 1.02:
            return "HOLD", " | A partial sale would hit the exchange minimum, keeping the position as it is"
        self.exchange.cancel_stop(pos.stop_id)
        try:
            fill = self.exchange.market_sell(q, now)
        except ccxt.InvalidOrder as e:
            log.error("Partial sale rejected: %s", e)
            if pos.stop > 0:
                sid = self._place_stop(pos.amount, pos.stop)
                self.journal.update_stop(pos.stop, sid)
            return "BLOCKED", f" | Partial sale rejected: {e}"
        pnl = self.journal.reduce_position(fill, "reduce", candle, expected=price)
        extra = f" | sold {q:.5f} {s.base}, P&L {pnl:+.2f}"
        if pos.stop > 0:
            sid = self._place_stop(left, pos.stop)
            if sid is None:
                self._close(self.journal.position(), "stop_failed", candle, price, now)
                return "SELL", extra + ", could not place a stop for the rest, sold everything"
            self.journal.update_stop(pos.stop, sid)
        log.info("REDUCED: %.5f %s @ %.2f, P&L %+.2f", q, s.base, fill.price, pnl)
        return "REDUCE", extra

    # ------------------------------------------------------------------ helpers
    def _equity(self, price: float) -> float:
        """Realized equity + current (after-sale) value of the open position."""
        value = self.journal.realized_equity(self.s.starting_capital)
        pos = self.journal.position()
        if pos:
            value += pos.amount * price * (1 - self.s.fee_rate) - pos.entry_cost
        return value

    def _dust(self) -> float:
        return float(self.journal.get_state("dust", 0) or 0)

    def _place_stop(self, amount: float, stop: float) -> str | None:
        for attempt in (1, 2):
            try:
                return self.exchange.place_stop(amount, stop)
            except Exception as e:  # noqa: BLE001 - same safety behaviour for every error
                log.error("Could not place the stop order (%d/2): %s", attempt, e)
                time.sleep(3)
        return None

    def _close(self, pos, reason: str, candle_time: int, price: float, now: int) -> None:
        s = self.s
        self.exchange.cancel_stop(pos.stop_id)
        free = self.exchange.free_base()
        if free < pos.amount * 0.5:
            # The position is not in the account: the stop may have filled right now.
            result = self.exchange.check_stop(pos, None) if pos.stop_id else None
            if isinstance(result, Fill):
                pnl = self.journal.close_position(result, "stop", candle_start(result.time, self.data.dur_ms))
                log.info("The stop has just filled: P&L %+.2f %s", pnl, s.quote)
                return
            log.error("The account does not hold the position's %s (testnet reset or sold by hand?). "
                      "Removing the position from the journal at the current price.", s.base)
            self.journal.set_state("dust", 0)
            fake = Fill(price, pos.amount, pos.amount, pos.amount * price, 0.0, now)
            self.journal.close_position(fake, "missing", candle_time)
            return
        amount = self.exchange.round_amount(min(pos.amount, free))
        try:
            fill = self.exchange.market_sell(amount, now)
        except ccxt.InvalidOrder as e:
            # e.g. the price fell so much that the position is worth less than the exchange minimum.
            log.error("Sale rejected (%s). The %s stays in the account as a small balance; on Binance you can "
                      "use 'Convert small balances'. Removing it from the journal at the current price.",
                      e, s.base)
            fake = Fill(price, pos.amount, pos.amount, pos.amount * price * (1 - s.fee_rate), 0.0, now)
            self.journal.close_position(fake, "unsellable", candle_time)
            return
        pnl = self.journal.close_position(fill, reason, candle_time, expected=price)
        log.info("SOLD (%s): %.5f %s @ %.2f, P&L %+.2f %s",
                 reason, amount, s.base, fill.price, pnl, s.quote)

    def _repair_stop(self, pos, price: float, now: int):
        """Places the stop again if it is missing on the exchange. Sells for safety if that fails."""
        log.warning("The stop order was not found on the exchange or was cancelled, placing it again.")
        candle = candle_start(now, self.data.dur_ms)
        if pos.stop >= price * SAFETY_MARGIN:
            log.warning("The price has fallen below the stop level, selling at market.")
            self._close(pos, "stop_gapped", candle, price, now)
            return None
        free = self.exchange.free_base()
        if free < pos.amount * 0.5:
            self._close(pos, "missing", candle, price, now)  # no balance -> removed from the journal
            return None
        amount = self.exchange.round_amount(min(pos.amount, free))
        sid = self._place_stop(amount, pos.stop)
        if sid is None:
            self._close(pos, "stop_failed", candle, price, now)
            return None
        self.journal.update_stop(pos.stop, sid, amount)
        return self.journal.position()

    def _move_stop(self, pos, wanted: float, price: float, now: int, candle: int) -> str:
        s = self.s
        if pos.stop > 0 and abs(wanted - pos.stop) <= pos.stop * 0.002:
            return ""  # not worth replacing the order for a tiny change
        if wanted >= price * SAFETY_MARGIN:
            return " | Price is too close to the stop level, stop not changed this round"
        if pos.amount * wanted * (1 - s.stop_limit_buffer) < self.exchange.min_notional() * 1.02:
            return " | The new stop would be below the exchange minimum, keeping the old stop"
        old = pos.stop
        self.exchange.cancel_stop(pos.stop_id)
        sid = self._place_stop(pos.amount, wanted)
        if sid is None:
            if old > 0:
                sid = self._place_stop(pos.amount, old)
            if sid is None:
                self._close(pos, "stop_failed", candle, price, now)
                return " | Could not place a stop, sold for safety"
            self.journal.update_stop(old, sid)
            return " | Could not place the new stop, the old one was restored"
        self.journal.update_stop(wanted, sid)
        return f" | Stop {old:.2f} -> {wanted:.2f}" if old > 0 else f" | Stop {wanted:.2f}"


# ---------------------------------------------------------------------- command line
def setup_logging() -> None:
    (PROJECT / "logs").mkdir(exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    file_handler = RotatingFileHandler(PROJECT / "logs" / "bot.log", maxBytes=2_000_000,
                                       backupCount=3, encoding="utf-8")
    screen = logging.StreamHandler(sys.stdout)
    for h in (file_handler, screen):
        h.setFormatter(fmt)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, screen])


def print_status(s, journal: Journal) -> None:
    print(f"Mode: {s.mode}  Strategy: {s.strategy}  Symbol: {s.symbol}")
    print(f"Realized equity: {journal.realized_equity(s.starting_capital):.2f} {s.quote} "
          f"(start {s.starting_capital:.2f})")
    pos = journal.position()
    if pos:
        stop = f"stop {pos.stop:.2f}" if pos.stop > 0 else "no stop"
        print(f"Open position: {pos.amount:.5f} {s.base} @ {pos.entry_price:.2f}, {stop}, "
              f"opened {fmt_time(pos.opened_at)}")
    else:
        print("No open position")
    last = journal.db.execute(
        "SELECT time, decision, note FROM decisions ORDER BY id DESC LIMIT 5").fetchall()
    for t, d, note in reversed(last):
        print(f"  {fmt_time(t)}  {d:8} {note}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="BTC trading bot (single run)")
    p.add_argument("--config", help="settings file (default: config.toml)")
    p.add_argument("--status", action="store_true", help="only show a summary")
    p.add_argument("--close-all", action="store_true", help="sell the open position and cancel the stop")
    p.add_argument("--reset-peak", action="store_true",
                   help="after the drawdown limit was hit and you reviewed it, start measuring again")
    args = p.parse_args(argv)

    if os.geteuid() == 0:
        print("Do not run the bot with sudo/root: files would belong to root and the timer could not run.",
              file=sys.stderr)
        return 2
    setup_logging()
    try:
        s = load(args.config)
    except ValueError as e:
        log.error("%s", e)
        return 2

    (PROJECT / "data").mkdir(exist_ok=True)
    with open(PROJECT / "data" / "bot.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.warning("The bot is already running, exiting.")
            return 0

        journal = Journal(s.database)
        if args.status:
            print_status(s, journal)
            return 0
        if args.reset_peak:
            journal.set_state("peak_reset", int(time.time() * 1000))
            log.info("Equity peak reset; drawdown is measured from now on.")
            return 0

        from btclab.data import BinanceData

        if s.mode == "live":
            log.warning("LIVE MONEY MODE IS ON")
        previous = journal.get_state("strategy")
        if previous and previous != s.strategy and journal.position() is not None:
            log.warning("Strategy changed %s -> %s while a position is open; the new strategy takes over "
                        "this position. For a clean trial use --close-all first.", previous, s.strategy)
        journal.set_state("strategy", s.strategy)
        try:
            data = BinanceData(s.symbol, s.timeframe)  # signals always come from real market data
            if s.mode == "paper":
                exchange = PaperExchange(s, data)
            else:
                from btclab.exchange import BinanceExchange
                exchange = BinanceExchange(s)
            Bot(s, data, exchange, journal, RiskGuard(s, journal)).run(args.close_all)
        except Exception:  # noqa: BLE001
            log.exception("Run failed")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
