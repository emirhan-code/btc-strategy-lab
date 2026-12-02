"""Order layer. Paper (simulated) and Binance (demo / testnet / live) share the same interface.

The bot only uses these methods:
    price, free_quote, free_base, min_notional, round_amount,
    market_buy, market_sell, place_stop, cancel_stop, check_stop
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass

import ccxt

from .data import retry

log = logging.getLogger(__name__)

MISSING = "missing"  # the stop order is not on the exchange or was cancelled


@dataclass
class Fill:
    price: float       # average fill price
    amount: float      # base amount filled by the order (BTC)
    net_amount: float  # on buys: BTC left after the fee is deducted
    value: float       # buy: total USDT paid / sell: USDT received (after fees)
    fee: float         # approximate fee in USDT
    time: int          # ms


class PaperExchange:
    """Simulated trades at real prices. Fees and slippage are included.

    The stop order is kept here, not on the exchange: on every run the lows of the
    candles that passed while the bot was off are checked to see whether it was hit.
    """

    def __init__(self, s, data):
        self.s = s
        self.data = data

    def price(self) -> float:
        return self.data.price()

    def free_quote(self) -> float:
        return math.inf  # capital is tracked by the journal

    def free_base(self) -> float:
        return math.inf

    def min_notional(self) -> float:
        return self.s.min_notional

    def round_amount(self, amount: float) -> float:
        step = self.s.amount_step
        return round(math.floor(amount / step + 1e-9) * step, 12)  # always rounds down

    def market_buy(self, amount: float, now: int) -> Fill:
        p = self.price() * (1 + self.s.slippage)
        fee_base = amount * self.s.fee_rate  # Binance takes the buy fee in BTC
        return Fill(p, amount, amount - fee_base, amount * p, fee_base * p, now)

    def market_sell(self, amount: float, now: int) -> Fill:
        return self._sell(self.price() * (1 - self.s.slippage), amount, now)

    def _sell(self, p: float, amount: float, t: int) -> Fill:
        gross = amount * p
        fee = gross * self.s.fee_rate
        return Fill(p, amount, amount, gross - fee, fee, t)

    def place_stop(self, amount: float, stop: float) -> str:
        return "paper-stop"

    def cancel_stop(self, stop_id: str | None) -> None:
        pass

    def check_stop(self, pos, candles):
        for c in candles.sort_values("time").itertuples():
            if c.low <= pos.stop:
                # If the candle opened below the stop (a sudden drop), we sell at the open price.
                p = min(c.open, pos.stop) * (1 - self.s.slippage)
                return self._sell(p, pos.amount, int(c.time))
        return None


class BinanceExchange:
    """Binance spot. The environment comes from s.mode: "demo" (Demo Mode), "testnet" or "live"."""

    def __init__(self, s, client=None):
        self.s = s
        if client is None:
            from .settings import api_keys

            key, secret = api_keys(s.mode)
            client = ccxt.binance({
                "apiKey": key, "secret": secret, "enableRateLimit": True,
                "options": {"defaultType": "spot"},
            })
            if s.mode == "testnet":
                client.set_sandbox_mode(True)
            elif s.mode == "demo":
                client.enable_demo_trading(True)
        self.ex = client
        retry(self.ex.load_markets)
        self.market = self.ex.market(s.symbol)

    # --- reading ---
    def price(self) -> float:
        return float(retry(lambda: self.ex.fetch_ticker(self.s.symbol))["last"])

    def _balance(self, currency: str) -> float:
        b = retry(self.ex.fetch_balance)
        return float((b.get(currency) or {}).get("free") or 0.0)

    def free_quote(self) -> float:
        return self._balance(self.s.quote)

    def free_base(self) -> float:
        return self._balance(self.s.base)

    def min_notional(self) -> float:
        limits = self.market.get("limits") or {}
        return float((limits.get("cost") or {}).get("min") or 5.0)

    def round_amount(self, amount: float) -> float:
        try:
            return float(self.ex.amount_to_precision(self.s.symbol, amount))  # rounds down
        except ccxt.BaseError:
            return 0.0

    # --- orders ---
    def _order(self, kind: str, side: str, amount: float, price=None, extra: dict | None = None) -> dict:
        """Sends the order ONCE.

        Resending the same order after a network error could buy twice. Instead, the order
        is looked up on the exchange by the client ID we gave it: found means it was sent.
        """
        client_id = f"btclab{int(time.time() * 1000)}{side[0]}"
        params = {"newClientOrderId": client_id, **(extra or {})}
        try:
            return self.ex.create_order(self.s.symbol, kind, side, amount, price, params)
        except ccxt.NetworkError as e:
            log.error("Network error while sending the order: %s. Looking it up on the exchange...", e)
            time.sleep(5)
            return retry(
                lambda: self.ex.fetch_order(None, self.s.symbol, {"clientOrderId": client_id})
            )

    def _fee(self, o: dict, currency: str) -> float:
        fees = o.get("fees") or ([o["fee"]] if o.get("fee") else [])
        total = 0.0
        for f in fees:
            if not f or not f.get("cost"):
                continue
            if f.get("currency") == currency:
                total += float(f["cost"])
            elif f.get("currency") not in (self.s.base, self.s.quote):
                log.warning("Fee paid in %s, not included in the P&L.", f.get("currency"))
        return total

    def _fill(self, o: dict, side: str, now: int) -> Fill:
        if o.get("status") != "closed" or not o.get("filled"):
            o = retry(lambda: self.ex.fetch_order(o["id"], self.s.symbol))
        filled = float(o.get("filled") or 0.0)
        if filled <= 0:
            raise RuntimeError(f"Order not filled: {o.get('id')} status={o.get('status')}")
        price = float(o.get("average") or o.get("price"))
        gross = float(o.get("cost") or filled * price)
        fb, fq = self._fee(o, self.s.base), self._fee(o, self.s.quote)
        # Fill time. "timestamp" is when the order was created, which is wrong for stops.
        t = int(o.get("lastTradeTimestamp") or o.get("lastUpdateTimestamp") or now)
        if side == "buy":
            return Fill(price, filled, filled - fb, gross + fq, fb * price + fq, t)
        return Fill(price, filled, filled, gross - fq - fb * price, fb * price + fq, t)

    def market_buy(self, amount: float, now: int) -> Fill:
        return self._fill(self._order("market", "buy", amount), "buy", now)

    def market_sell(self, amount: float, now: int) -> Fill:
        return self._fill(self._order("market", "sell", amount), "sell", now)

    def place_stop(self, amount: float, stop: float) -> str:
        """A stop order waiting on the exchange: it works even while the computer is off.

        When the price touches the stop, a limit sell order is placed slightly below it.
        """
        sym = self.s.symbol
        limit = float(self.ex.price_to_precision(sym, stop * (1 - self.s.stop_limit_buffer)))
        trigger = float(self.ex.price_to_precision(sym, stop))
        o = self._order("STOP_LOSS_LIMIT", "sell", amount, limit,
                        {"stopPrice": trigger, "timeInForce": "GTC"})
        return str(o["id"])

    def cancel_stop(self, stop_id: str | None) -> None:
        if not stop_id:
            return
        try:
            self.ex.cancel_order(stop_id, self.s.symbol)
        except ccxt.OrderNotFound:
            pass  # already filled or cancelled

    def check_stop(self, pos, candles=None):
        if not pos.stop_id:
            return MISSING
        try:
            o = retry(lambda: self.ex.fetch_order(pos.stop_id, self.s.symbol))
        except ccxt.OrderNotFound:
            return MISSING
        status = o.get("status")
        if status == "closed":
            return self._fill(o, "sell", int(time.time() * 1000))
        if status in ("canceled", "expired", "rejected"):
            if o.get("filled"):
                log.warning("Stop order was partly filled and then cancelled (%s). "
                            "A new stop will be placed for the rest.", o.get("filled"))
            return MISSING
        return None  # still waiting
