"""Shared test tools: settings, fake data and a fake Binance."""
from __future__ import annotations

import itertools
import math
import sys
from pathlib import Path

import ccxt

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from btclab.settings import load  # noqa: E402
from synthetic_data import DUR_MS, generate  # noqa: E402,F401


def settings(**overrides):
    base = {"mode": "paper", "starting_capital": 1000.0}
    base.update(overrides)
    return load(ROOT / "config.toml", **base)


class FakeBinance:
    """Imitates the part of ccxt.binance the bot uses (no internet needed)."""

    def __init__(self, price=60000.0, usdt=10000.0, btc=1.0, fee=0.001):
        self.price = price
        self.fee = fee
        self.balance = {"USDT": {"free": usdt, "used": 0.0}, "BTC": {"free": btc, "used": 0.0}}
        self.orders: dict[str, dict] = {}
        self._counter = itertools.count(1)
        self.network_error_on_next_order = False
        self.orders_sent = 0
        self.clock = 0  # the test's "now" (ms)

    # reading
    def load_markets(self):
        return {}

    def market(self, symbol):
        return {"limits": {"cost": {"min": 5.0}}}

    def fetch_ticker(self, symbol):
        return {"last": self.price}

    def fetch_balance(self):
        return {k: dict(v) for k, v in self.balance.items()}

    def amount_to_precision(self, symbol, m):
        return str(math.floor(m * 1e5 + 1e-9) / 1e5)

    def price_to_precision(self, symbol, p):
        return f"{p:.2f}"

    # orders
    def create_order(self, symbol, kind, side, amount, price=None, params=None):
        params = params or {}
        value = amount * (price if price else self.price)
        if value < 5.0:
            raise ccxt.InvalidOrder("Filter failure: NOTIONAL")
        self.orders_sent += 1
        oid = str(next(self._counter))
        o = {"id": oid, "clientOrderId": params.get("newClientOrderId"), "type": kind, "side": side,
             "amount": amount, "filled": 0.0, "status": "open", "price": price,
             "stopPrice": params.get("stopPrice"), "fees": [], "timestamp": self.clock,
             "lastTradeTimestamp": None}
        b = self.balance
        if kind == "market":
            f = self.price
            if side == "buy":
                cost = amount * f
                assert b["USDT"]["free"] >= cost, "not enough USDT"
                b["USDT"]["free"] -= cost
                b["BTC"]["free"] += amount * (1 - self.fee)
                o["fees"] = [{"currency": "BTC", "cost": amount * self.fee}]
            else:
                if b["BTC"]["free"] + 1e-12 < amount:
                    raise ccxt.InsufficientFunds("not enough BTC")
                b["BTC"]["free"] -= amount
                b["USDT"]["free"] += amount * f * (1 - self.fee)
                o["fees"] = [{"currency": "USDT", "cost": amount * f * self.fee}]
            o.update(status="closed", filled=amount, average=f, cost=amount * f,
                     lastTradeTimestamp=self.clock)
        elif kind == "STOP_LOSS_LIMIT":
            if b["BTC"]["free"] + 1e-12 < amount:
                raise ccxt.InsufficientFunds("not enough BTC")
            b["BTC"]["free"] -= amount
            b["BTC"]["used"] += amount
        self.orders[oid] = o
        if self.network_error_on_next_order:
            self.network_error_on_next_order = False
            raise ccxt.RequestTimeout("timeout (the order still reached the exchange)")
        return dict(o)

    def fetch_order(self, oid, symbol, params=None):
        params = params or {}
        if params.get("clientOrderId"):
            for o in self.orders.values():
                if o["clientOrderId"] == params["clientOrderId"]:
                    return dict(o)
            raise ccxt.OrderNotFound("not found")
        if oid not in self.orders:
            raise ccxt.OrderNotFound("not found")
        return dict(self.orders[oid])

    def cancel_order(self, oid, symbol):
        o = self.orders.get(oid)
        if not o or o["status"] != "open":
            raise ccxt.OrderNotFound("unknown order")
        o["status"] = "canceled"
        self.balance["BTC"]["used"] -= o["amount"]
        self.balance["BTC"]["free"] += o["amount"]

    # test controls
    def set_price(self, f):
        """Changes the price; triggered stop orders fill at their limit price."""
        self.price = f
        for o in self.orders.values():
            # Limit sell: if the price fell below the limit too (a crash), the order does not fill and waits.
            if (o["type"] == "STOP_LOSS_LIMIT" and o["status"] == "open"
                    and o["price"] <= f <= o["stopPrice"]):
                p = o["price"]
                self.balance["BTC"]["used"] -= o["amount"]
                self.balance["USDT"]["free"] += o["amount"] * p * (1 - self.fee)
                o.update(status="closed", filled=o["amount"], average=p, cost=o["amount"] * p,
                         lastTradeTimestamp=self.clock,
                         fees=[{"currency": "USDT", "cost": o["amount"] * p * self.fee}])

    def open_stops(self):
        return [o for o in self.orders.values()
                if o["type"] == "STOP_LOSS_LIMIT" and o["status"] == "open"]
