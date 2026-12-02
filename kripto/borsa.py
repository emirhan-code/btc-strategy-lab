"""Emir gönderme katmanı. Sanal (hayali) ve Binance (testnet / gerçek) aynı arayüze sahip.

Bot sadece şu metotları kullanır:
    fiyat, serbest_karsit, serbest_taban, asgari_tutar, miktar_yuvarla,
    piyasa_al, piyasa_sat, stop_koy, stop_iptal, stop_kontrol
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass

import ccxt

from .veri import tekrar_dene

log = logging.getLogger(__name__)

KAYIP = "kayip"  # stop emri borsada yok ya da iptal edilmiş


@dataclass
class Dolum:
    fiyat: float       # ortalama gerçekleşme fiyatı
    miktar: float      # emirde dolan taban miktar (BTC)
    net_miktar: float  # alışta komisyon düşüldükten sonra elde kalan BTC
    tutar: float       # alış: ödenen toplam USDT / satış: eline geçen USDT (komisyon düşülmüş)
    komisyon: float    # USDT cinsinden yaklaşık komisyon
    zaman: int         # ms


class SanalBorsa:
    """Gerçek fiyatlarla hayali işlem. Komisyon ve kayma hesaba katılır.

    Stop emri borsada değil burada tutulur: her çalıştırmada, bot kapalıyken
    geçen mumların en düşük fiyatına bakılarak stop'un çalışıp çalışmadığı bulunur.
    """

    def __init__(self, a, veri):
        self.a = a
        self.veri = veri

    def fiyat(self) -> float:
        return self.veri.fiyat()

    def serbest_karsit(self) -> float:
        return math.inf  # sermaye takibi kayıt tarafında yapılır

    def serbest_taban(self) -> float:
        return math.inf

    def asgari_tutar(self) -> float:
        return self.a.asgari_tutar

    def miktar_yuvarla(self, miktar: float) -> float:
        adim = self.a.miktar_adimi
        return round(math.floor(miktar / adim + 1e-9) * adim, 12)  # her zaman aşağı

    def piyasa_al(self, miktar: float, simdi: int) -> Dolum:
        f = self.fiyat() * (1 + self.a.kayma)
        kom_taban = miktar * self.a.komisyon  # Binance alışta komisyonu BTC'den keser
        return Dolum(f, miktar, miktar - kom_taban, miktar * f, kom_taban * f, simdi)

    def piyasa_sat(self, miktar: float, simdi: int) -> Dolum:
        return self._satis(self.fiyat() * (1 - self.a.kayma), miktar, simdi)

    def _satis(self, f: float, miktar: float, zaman: int) -> Dolum:
        brut = miktar * f
        kom = brut * self.a.komisyon
        return Dolum(f, miktar, miktar, brut - kom, kom, zaman)

    def stop_koy(self, miktar: float, stop: float) -> str:
        return "sanal-stop"

    def stop_iptal(self, stop_id: str | None) -> None:
        pass

    def stop_kontrol(self, poz, mumlar):
        for m in mumlar.sort_values("zaman").itertuples():
            if m.dusuk <= poz.stop:
                # Fiyat stop'un altında açıldıysa (ani düşüş) açılış fiyatından satılır.
                f = min(m.acilis, poz.stop) * (1 - self.a.kayma)
                return self._satis(f, poz.miktar, int(m.zaman))
        return None


class BinanceBorsa:
    """Binance spot. Ortam a.mod'dan gelir: "demo" (Demo Mode), "testnet" ya da "gercek"."""

    def __init__(self, a, istemci=None):
        self.a = a
        if istemci is None:
            from .ayarlar import anahtarlar

            key, secret = anahtarlar(a.mod)
            istemci = ccxt.binance({
                "apiKey": key, "secret": secret, "enableRateLimit": True,
                "options": {"defaultType": "spot"},
            })
            if a.mod == "testnet":
                istemci.set_sandbox_mode(True)
            elif a.mod == "demo":
                istemci.enable_demo_trading(True)
        self.ex = istemci
        tekrar_dene(self.ex.load_markets)
        self.pazar = self.ex.market(a.sembol)

    # --- okuma ---
    def fiyat(self) -> float:
        return float(tekrar_dene(lambda: self.ex.fetch_ticker(self.a.sembol))["last"])

    def _bakiye(self, para: str) -> float:
        b = tekrar_dene(self.ex.fetch_balance)
        return float((b.get(para) or {}).get("free") or 0.0)

    def serbest_karsit(self) -> float:
        return self._bakiye(self.a.karsit)

    def serbest_taban(self) -> float:
        return self._bakiye(self.a.taban)

    def asgari_tutar(self) -> float:
        limitler = self.pazar.get("limits") or {}
        return float((limitler.get("cost") or {}).get("min") or 5.0)

    def miktar_yuvarla(self, miktar: float) -> float:
        try:
            return float(self.ex.amount_to_precision(self.a.sembol, miktar))  # aşağı yuvarlar
        except ccxt.BaseError:
            return 0.0

    # --- emirler ---
    def _emir(self, tur: str, yon: str, miktar: float, fiyat=None, ek: dict | None = None) -> dict:
        """Emri BİR KEZ gönderir.

        Ağ hatasında aynı emri tekrar göndermek çift alım yapabilir. Bunun yerine
        emre verdiğimiz kimlikle borsada arar: bulunursa gitmiştir, bulunmazsa gitmemiştir.
        """
        kimlik = f"kbot{int(time.time() * 1000)}{yon[0]}"
        params = {"newClientOrderId": kimlik, **(ek or {})}
        try:
            return self.ex.create_order(self.a.sembol, tur, yon, miktar, fiyat, params)
        except ccxt.NetworkError as e:
            log.error("Emir gönderilirken ağ hatası: %s. Borsada aranıyor...", e)
            time.sleep(5)
            return tekrar_dene(
                lambda: self.ex.fetch_order(None, self.a.sembol, {"clientOrderId": kimlik})
            )

    def _ucret(self, o: dict, para: str) -> float:
        ucretler = o.get("fees") or ([o["fee"]] if o.get("fee") else [])
        toplam = 0.0
        for u in ucretler:
            if not u or not u.get("cost"):
                continue
            if u.get("currency") == para:
                toplam += float(u["cost"])
            elif u.get("currency") not in (self.a.taban, self.a.karsit):
                log.warning("Komisyon %s ile ödenmiş, kâr hesabına katılmadı.", u.get("currency"))
        return toplam

    def _dolum(self, o: dict, yon: str, simdi: int) -> Dolum:
        if o.get("status") != "closed" or not o.get("filled"):
            o = tekrar_dene(lambda: self.ex.fetch_order(o["id"], self.a.sembol))
        dolan = float(o.get("filled") or 0.0)
        if dolan <= 0:
            raise RuntimeError(f"Emir dolmadı: {o.get('id')} durum={o.get('status')}")
        fiyat = float(o.get("average") or o.get("price"))
        brut = float(o.get("cost") or dolan * fiyat)
        kt, kk = self._ucret(o, self.a.taban), self._ucret(o, self.a.karsit)
        # Gerçekleşme zamanı. "timestamp" emrin oluşturulma zamanıdır; stop için yanlış olur.
        zaman = int(o.get("lastTradeTimestamp") or o.get("lastUpdateTimestamp") or simdi)
        if yon == "buy":
            return Dolum(fiyat, dolan, dolan - kt, brut + kk, kt * fiyat + kk, zaman)
        return Dolum(fiyat, dolan, dolan, brut - kk - kt * fiyat, kt * fiyat + kk, zaman)

    def piyasa_al(self, miktar: float, simdi: int) -> Dolum:
        return self._dolum(self._emir("market", "buy", miktar), "buy", simdi)

    def piyasa_sat(self, miktar: float, simdi: int) -> Dolum:
        return self._dolum(self._emir("market", "sell", miktar), "sell", simdi)

    def stop_koy(self, miktar: float, stop: float) -> str:
        """Borsada bekleyen stop emri: bilgisayar kapalıyken de çalışır.

        Fiyat stop'a değince stop'un biraz altına limitli satış emri açılır.
        """
        s = self.a.sembol
        limit = float(self.ex.price_to_precision(s, stop * (1 - self.a.stop_limit_payi)))
        tetik = float(self.ex.price_to_precision(s, stop))
        o = self._emir("STOP_LOSS_LIMIT", "sell", miktar, limit,
                       {"stopPrice": tetik, "timeInForce": "GTC"})
        return str(o["id"])

    def stop_iptal(self, stop_id: str | None) -> None:
        if not stop_id:
            return
        try:
            self.ex.cancel_order(stop_id, self.a.sembol)
        except ccxt.OrderNotFound:
            pass  # zaten dolmuş ya da iptal edilmiş

    def stop_kontrol(self, poz, mumlar=None):
        if not poz.stop_id:
            return KAYIP
        try:
            o = tekrar_dene(lambda: self.ex.fetch_order(poz.stop_id, self.a.sembol))
        except ccxt.OrderNotFound:
            return KAYIP
        durum = o.get("status")
        if durum == "closed":
            return self._dolum(o, "sell", int(time.time() * 1000))
        if durum in ("canceled", "expired", "rejected"):
            if o.get("filled"):
                log.warning("Stop emri kısmen dolup iptal olmuş (%s). Kalan miktar için yeni stop konacak.",
                            o.get("filled"))
            return KAYIP
        return None  # hâlâ bekliyor
