"""Testler için ortak araçlar: ayarlar, sahte veri ve sahte Binance."""
from __future__ import annotations

import itertools
import math
import sys
from pathlib import Path

import ccxt

KOK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(KOK))
sys.path.insert(0, str(KOK / "araclar"))

from kripto.ayarlar import yukle  # noqa: E402
from sentetik_veri import SURE_MS, uret  # noqa: E402,F401


def ayarlar(**degisiklik):
    temel = {"mod": "sanal", "baslangic_sermaye": 1000.0}
    temel.update(degisiklik)
    return yukle(KOK / "config.toml", **temel)


class SahteBinance:
    """ccxt.binance'in botun kullandığı kısmını taklit eder (internet gerekmez)."""

    def __init__(self, fiyat=60000.0, usdt=10000.0, btc=1.0, komisyon=0.001):
        self.fiyat = fiyat
        self.komisyon = komisyon
        self.bakiye = {"USDT": {"free": usdt, "used": 0.0}, "BTC": {"free": btc, "used": 0.0}}
        self.emirler: dict[str, dict] = {}
        self._sayac = itertools.count(1)
        self.sonraki_emirde_ag_hatasi = False
        self.gonderilen_emir_sayisi = 0
        self.saat = 0  # testin "şimdi"si (ms)

    # okuma
    def load_markets(self):
        return {}

    def market(self, sembol):
        return {"limits": {"cost": {"min": 5.0}}}

    def fetch_ticker(self, sembol):
        return {"last": self.fiyat}

    def fetch_balance(self):
        return {k: dict(v) for k, v in self.bakiye.items()}

    def amount_to_precision(self, sembol, m):
        return str(math.floor(m * 1e5 + 1e-9) / 1e5)

    def price_to_precision(self, sembol, p):
        return f"{p:.2f}"

    # emirler
    def create_order(self, sembol, tur, yon, miktar, fiyat=None, params=None):
        params = params or {}
        tutar = miktar * (fiyat if fiyat else self.fiyat)
        if tutar < 5.0:
            raise ccxt.InvalidOrder("Filter failure: NOTIONAL")
        self.gonderilen_emir_sayisi += 1
        oid = str(next(self._sayac))
        o = {"id": oid, "clientOrderId": params.get("newClientOrderId"), "type": tur, "side": yon,
             "amount": miktar, "filled": 0.0, "status": "open", "price": fiyat,
             "stopPrice": params.get("stopPrice"), "fees": [], "timestamp": self.saat,
             "lastTradeTimestamp": None}
        b = self.bakiye
        if tur == "market":
            f = self.fiyat
            if yon == "buy":
                maliyet = miktar * f
                assert b["USDT"]["free"] >= maliyet, "USDT yetersiz"
                b["USDT"]["free"] -= maliyet
                b["BTC"]["free"] += miktar * (1 - self.komisyon)
                o["fees"] = [{"currency": "BTC", "cost": miktar * self.komisyon}]
            else:
                if b["BTC"]["free"] + 1e-12 < miktar:
                    raise ccxt.InsufficientFunds("BTC yetersiz")
                b["BTC"]["free"] -= miktar
                b["USDT"]["free"] += miktar * f * (1 - self.komisyon)
                o["fees"] = [{"currency": "USDT", "cost": miktar * f * self.komisyon}]
            o.update(status="closed", filled=miktar, average=f, cost=miktar * f,
                     lastTradeTimestamp=self.saat)
        elif tur == "STOP_LOSS_LIMIT":
            if b["BTC"]["free"] + 1e-12 < miktar:
                raise ccxt.InsufficientFunds("BTC yetersiz")
            b["BTC"]["free"] -= miktar
            b["BTC"]["used"] += miktar
        self.emirler[oid] = o
        if self.sonraki_emirde_ag_hatasi:
            self.sonraki_emirde_ag_hatasi = False
            raise ccxt.RequestTimeout("zaman aşımı (emir yine de borsaya ulaştı)")
        return dict(o)

    def fetch_order(self, oid, sembol, params=None):
        params = params or {}
        if params.get("clientOrderId"):
            for o in self.emirler.values():
                if o["clientOrderId"] == params["clientOrderId"]:
                    return dict(o)
            raise ccxt.OrderNotFound("yok")
        if oid not in self.emirler:
            raise ccxt.OrderNotFound("yok")
        return dict(self.emirler[oid])

    def cancel_order(self, oid, sembol):
        o = self.emirler.get(oid)
        if not o or o["status"] != "open":
            raise ccxt.OrderNotFound("bilinmeyen emir")
        o["status"] = "canceled"
        self.bakiye["BTC"]["used"] -= o["amount"]
        self.bakiye["BTC"]["free"] += o["amount"]

    # test kontrolü
    def fiyati_ayarla(self, f):
        """Fiyatı değiştirir; tetiklenen stop emirlerini limit fiyatından doldurur."""
        self.fiyat = f
        for o in self.emirler.values():
            # Limitli satış: fiyat limitin de altına indiyse (ani düşüş) emir dolmaz, bekler.
            if (o["type"] == "STOP_LOSS_LIMIT" and o["status"] == "open"
                    and o["price"] <= f <= o["stopPrice"]):
                p = o["price"]
                self.bakiye["BTC"]["used"] -= o["amount"]
                self.bakiye["USDT"]["free"] += o["amount"] * p * (1 - self.komisyon)
                o.update(status="closed", filled=o["amount"], average=p, cost=o["amount"] * p,
                         lastTradeTimestamp=self.saat,
                         fees=[{"currency": "USDT", "cost": o["amount"] * p * self.komisyon}])

    def acik_stoplar(self):
        return [o for o in self.emirler.values()
                if o["type"] == "STOP_LOSS_LIMIT" and o["status"] == "open"]
