"""Strateji adayları. Canlı bot da geçmiş test motoru da bu sınıfları kullanır.

Her strateji, son kapanmış muma bakıp bir Karar döndürür:
    hedef_pay : None → pozisyonu olduğu gibi koru
                0    → tamamen çık
                >0   → bota ayrılan sermayenin bu oranı kadar BTC tut
    stop      : açık pozisyon için borsada durması istenen stop fiyatı (None: stop yok)
    stop_mesafe: yeni pozisyon açılırsa stop = gerçekleşen giriş fiyatı − bu mesafe

Adaylar (araştırma raporundaki adlarla):
    aday0  : mevcut bot (4s EMA20/50 + 2.5×ATR iz süren stop)
    aday1a : aday0 + günlük kapanış > günlük SMA(50) rejim filtresi
    aday1b : aday0 + günlük kapanış > günlük EMA(150) rejim filtresi
    aday2a : haftalık 28 günlük momentum, stop yok
    aday2b : haftalık 28 günlük momentum + 3×günlük ATR felaket stop'u
    aday3  : 9 uzunluklu kırılım topluluğu + %25 oynaklık hedefi

Parametreler araştırmadaki değerlerdir ve bilerek optimize edilmemiştir.
"olcek" sadece laboratuvardaki plato testi içindir (tüm uzunluklar ×0.75 / ×1.25).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .strateji import atr, ema

GUN_MS = 86_400_000


@dataclass
class Karar:
    hedef_pay: float | None
    stop: float | None
    neden: str
    stop_mesafe: float | None = None


@dataclass
class Baglam:
    i4: int                       # son kapanmış 4 saatlik mumun indeksi
    ig: int                       # son kapanmış günlük mumun indeksi (-1: yok)
    poz_var: bool
    poz_stop: float               # 0: stop yok
    son_cikis_mumu: int | None    # son tam çıkışın mum zamanı (ms)


def gunluge_cevir(d4: pd.DataFrame) -> pd.DataFrame:
    """4 saatlik mumlardan UTC günlük mumlar (sadece 6 mumu tamam olan günler)."""
    gun = d4["zaman"] // GUN_MS * GUN_MS
    g = d4.groupby(gun).agg(acilis=("acilis", "first"), yuksek=("yuksek", "max"),
                            dusuk=("dusuk", "min"), kapanis=("kapanis", "last"),
                            hacim=("hacim", "sum"), adet=("zaman", "size"))
    g = g[g["adet"] == 6].drop(columns="adet")
    return g.rename_axis("zaman").reset_index()


def gunluk_indeks(z4: np.ndarray, sure4: int, zg: np.ndarray) -> np.ndarray:
    """Her 4s mumun kapanış anında kapanmış en son günlük mumun indeksi (-1: yok)."""
    if len(zg) == 0:
        return np.full(len(z4), -1)
    return np.searchsorted(zg + GUN_MS, z4 + sure4, side="right") - 1


class Strateji:
    ad = ""
    aciklama = ""
    gunluk_isinma = 0     # karar için gereken en az günlük mum
    gunluk_adet = 0       # canlıda çekilecek günlük mum sayısı
    stop_var = True

    def __init__(self, a, olcek: float = 1.0):
        self.a = a
        self.olcek = olcek
        self.isinma_4s = 0
        # Canlı botta çalıştırmalar arası taşınan küçük durum (geçmiş testte boş kalır).
        self.durum: dict = {}
        self.durum_yeni: dict = {}

    def L(self, n: int) -> int:
        return max(2, int(round(n * self.olcek)))

    def hazirla(self, d4: pd.DataFrame, dg: pd.DataFrame) -> None:
        raise NotImplementedError

    def karar(self, b: Baglam) -> Karar:
        raise NotImplementedError


class Aday0(Strateji):
    ad = "aday0"
    aciklama = "Mevcut bot: 4s EMA20/50 trendi + 2.5×ATR iz süren stop"

    def hazirla(self, d4, dg):
        a = self.a
        hz, yv, ap = self.L(a.hizli_ema), self.L(a.yavas_ema), self.L(a.atr_periyot)
        self.kapanis = d4["kapanis"].to_numpy(float)
        self.ema_h = ema(d4["kapanis"], hz).to_numpy()
        self.ema_y = ema(d4["kapanis"], yv).to_numpy()
        self.atr = atr(d4, ap).to_numpy()
        trend = pd.Series(self.ema_h > self.ema_y)
        grup = (trend != trend.shift()).cumsum()
        self.trend = trend.to_numpy()
        self.trend_bas = d4["zaman"].groupby(grup.values).transform("first").to_numpy(copy=True)
        self.isinma_4s = yv * 4 + ap
        z = d4["zaman"].to_numpy()
        # Canlıda sadece son ~166 günlük mum çekilir. Trend pencerenin başından beri sürüyorsa
        # gerçek başlangıcı önceki çalıştırmalardan hatırlanır; yoksa "bu trendde stop'a
        # takılındı" kuralı uzun trendlerde yanlışlıkla yeniden giriş yaptırabilir.
        d = self.durum
        if len(z) and self.trend[0] and d.get("trend") and d.get("trend_bas") is not None:
            ilk_grup = int((grup.values == grup.values[0]).sum())
            if d["trend_bas"] < z[0] and z[0] <= d.get("gozlem", -1) <= z[ilk_grup - 1]:
                self.trend_bas[:ilk_grup] = d["trend_bas"]
        if len(z):
            self.durum_yeni = {"trend": bool(self.trend[-1]), "trend_bas": int(self.trend_bas[-1]),
                               "gozlem": int(z[-1])}

    def giris_izni(self, b: Baglam) -> tuple[bool, str]:
        return True, ""

    def karar(self, b):
        a, i = self.a, b.i4
        mesafe = a.atr_carpani * self.atr[i]
        if b.poz_var:
            if not self.trend[i]:
                return Karar(0.0, None, "Trend bitti (hızlı EMA yavaşın altına indi)")
            yeni = self.kapanis[i] - mesafe
            if b.poz_stop > 0:
                yeni = max(b.poz_stop, yeni)  # iz süren stop asla aşağı inmez
            return Karar(None, yeni, "Trend sürüyor, pozisyon korunuyor")
        if not self.trend[i]:
            return Karar(None, None, "Trend yok")
        if b.son_cikis_mumu is not None and b.son_cikis_mumu >= self.trend_bas[i]:
            return Karar(None, None, "Bu trendde stop'a takılındı, yeni trend bekleniyor")
        izin, neden = self.giris_izni(b)
        if not izin:
            return Karar(None, None, neden)
        if not mesafe > 0:
            return Karar(None, None, "ATR hesaplanamadı")
        # Stop çalışırsa sermayenin risk_orani kadarı kaybedilecek pay
        pay = min(a.risk_orani * self.kapanis[i] / mesafe, a.max_pozisyon_orani)
        return Karar(pay, None, "Yükseliş trendi var", stop_mesafe=mesafe)


class Aday1(Aday0):
    """Aday 0 + günlük rejim filtresi: sadece günlük kapanış uzun ortalamanın üstündeyken yeni giriş."""

    def __init__(self, a, tur: str, olcek: float = 1.0):
        super().__init__(a, olcek)
        self.tur = tur
        if tur == "sma":
            self.ad, self.uzunluk = "aday1a", self.L(50)
            self.aciklama = "Aday 0 + günlük SMA(50) rejim filtresi"
            self.gunluk_isinma, self.gunluk_adet = self.uzunluk + 1, 150
        else:
            self.ad, self.uzunluk = "aday1b", self.L(150)
            self.aciklama = "Aday 0 + günlük EMA(150) rejim filtresi"
            self.gunluk_isinma, self.gunluk_adet = self.uzunluk * 2, 700

    def hazirla(self, d4, dg):
        super().hazirla(d4, dg)
        k = dg["kapanis"]
        ort = k.rolling(self.uzunluk).mean() if self.tur == "sma" else ema(k, self.uzunluk)
        self.rejim = ((k > ort) & ort.notna()).to_numpy(copy=True)
        self.rejim[: self.gunluk_isinma] = False

    def giris_izni(self, b):
        if b.ig < 0 or not self.rejim[b.ig]:
            return False, "Rejim filtresi kapalı (günlük fiyat uzun ortalamanın altında)"
        return True, ""


class Aday2(Strateji):
    """Haftalık karar: son 28 günün getirisi pozitifse BTC tut, değilse USDT'de bekle."""

    def __init__(self, a, stoplu: bool, olcek: float = 1.0):
        super().__init__(a, olcek)
        self.stoplu = stoplu
        self.stop_var = stoplu
        self.bakis = self.L(28)
        self.atr_p = self.L(14)
        self.ad = "aday2b" if stoplu else "aday2a"
        self.aciklama = ("Haftalık 28 günlük momentum" +
                         (" + 3×günlük ATR felaket stop'u" if stoplu else ", stop yok"))
        self.gunluk_isinma = self.bakis + self.atr_p + 8
        self.gunluk_adet = 150

    def hazirla(self, d4, dg):
        self.isinma_4s = 10
        k = dg["kapanis"]
        self.r = (k / k.shift(self.bakis) - 1).to_numpy()
        self.atr_g = atr(dg, self.atr_p).to_numpy()
        self.zg = dg["zaman"].to_numpy()
        pazartesi = pd.to_datetime(dg["zaman"], unit="ms", utc=True).dt.day_of_week.to_numpy() == 0
        # her gün için en son kapanmış pazartesi mumunun indeksi
        idx = np.where(pazartesi, np.arange(len(dg)), -1)
        self.son_pzt = np.maximum.accumulate(idx) if len(idx) else idx

    def karar(self, b):
        if b.ig < self.gunluk_isinma:
            return Karar(None, None, "Yeterli günlük veri yok")
        m = self.son_pzt[b.ig]
        if m < self.gunluk_isinma or np.isnan(self.r[m]):
            return Karar(None, None, "Yeterli günlük veri yok")
        pozitif = self.r[m] > 0
        oran = f"28 günlük getiri %{self.r[m] * 100:+.1f}"
        stop = (b.poz_stop if b.poz_stop > 0 else None)
        if b.poz_var:
            if not pozitif:
                return Karar(0.0, None, f"{oran}, nakite geçiliyor")
            return Karar(None, stop, f"{oran}, BTC tutuluyor")
        if not pozitif:
            return Karar(None, None, f"{oran}, nakitte bekleniyor")
        karar_ani = self.zg[m] + GUN_MS  # pazartesi mumunun kapanışı
        if b.son_cikis_mumu is not None and b.son_cikis_mumu >= karar_ani:
            return Karar(None, None, "Stop sonrası bir sonraki haftalık karar bekleniyor")
        mesafe = 3 * self.atr_g[m] if self.stoplu else None
        return Karar(self.a.max_pozisyon_orani, None, f"{oran}, BTC alınıyor", stop_mesafe=mesafe)


class Aday3(Strateji):
    """Dokuz farklı uzunlukta kırılım sinyalinin oylaması, oynaklığa göre küçültülmüş hedef pay."""

    UZUNLUKLAR = (5, 10, 20, 30, 60, 90, 150, 250, 360)
    HEDEF_OYNAKLIK = 0.25

    def __init__(self, a, olcek: float = 1.0):
        super().__init__(a, olcek)
        self.ad = "aday3"
        self.aciklama = "9 uzunluklu kırılım topluluğu + %25 oynaklık hedefi"
        self.uzunluklar = [self.L(x) for x in self.UZUNLUKLAR]
        self.vol_p = self.L(90)
        self.gunluk_isinma = max(self.uzunluklar) + self.vol_p
        self.gunluk_adet = 999
        n = getattr(a, "aday3_kademe", 3)
        self.kademeler = np.array([j / n for j in range(n + 1)])

    def hazirla(self, d4, dg):
        self.isinma_4s = 10
        c = dg["kapanis"].to_numpy(float)
        n = len(c)
        sayi = np.zeros(n, int)
        en_dusuk_stop = np.full(n, np.nan)
        for L in self.uzunluklar:
            s = pd.Series(c)
            yuksek = s.rolling(L).max().to_numpy()
            dusuk = s.rolling(L).min().to_numpy()
            onceki_yuksek = s.rolling(L).max().shift(1).to_numpy()
            aktif, stop = False, np.nan
            for t in range(n):
                orta = (yuksek[t] + dusuk[t]) / 2
                if aktif:
                    if c[t] < stop:
                        aktif, stop = False, np.nan
                    else:
                        stop = max(stop, orta)
                if not aktif and not np.isnan(onceki_yuksek[t]) and c[t] > onceki_yuksek[t]:
                    aktif, stop = True, orta
                if aktif:
                    sayi[t] += 1
                    en_dusuk_stop[t] = stop if np.isnan(en_dusuk_stop[t]) else min(en_dusuk_stop[t], stop)
        getiri = pd.Series(c).pct_change()
        sigma = (getiri.rolling(self.vol_p).std() * math.sqrt(365)).to_numpy()
        with np.errstate(divide="ignore", invalid="ignore"):
            k = np.minimum(1.0, self.HEDEF_OYNAKLIK / sigma)
        ham = sayi / len(self.uzunluklar) * k
        self.sayi, self.stop, self.zg = sayi, en_dusuk_stop, dg["zaman"].to_numpy()
        self.ham = ham
        self.hedef = np.array([self.yuvarla(x) for x in ham])

    def yuvarla(self, x: float) -> float:
        if np.isnan(x):
            return 0.0
        fark = np.abs(self.kademeler - x)
        return float(self.kademeler[np.flatnonzero(fark <= fark.min() + 1e-12)[0]])  # eşitlikte küçüğü

    def karar(self, b):
        j = b.ig
        if j < self.gunluk_isinma:
            return Karar(None, None, "Yeterli günlük veri yok")
        hedef = self.hedef[j]
        stop = float(self.stop[j]) if self.sayi[j] > 0 else None
        not_ = f"{self.sayi[j]}/9 kırılım açık, kademe {hedef:.2f}"
        pay = hedef * self.a.max_pozisyon_orani
        if b.poz_var:
            if hedef == 0:
                return Karar(0.0, None, not_ + ", çıkılıyor")
            return Karar(pay, stop, not_)
        if hedef == 0:
            return Karar(None, None, not_)
        if b.son_cikis_mumu is not None and b.son_cikis_mumu >= self.zg[j] + GUN_MS:
            return Karar(None, None, "Stop sonrası bir sonraki günlük karar bekleniyor")
        return Karar(pay, stop, not_ + ", alınıyor")


STRATEJILER = {
    "aday0": lambda a, o=1.0: Aday0(a, o),
    "aday1a": lambda a, o=1.0: Aday1(a, "sma", o),
    "aday1b": lambda a, o=1.0: Aday1(a, "ema", o),
    "aday2a": lambda a, o=1.0: Aday2(a, False, o),
    "aday2b": lambda a, o=1.0: Aday2(a, True, o),
    "aday3": lambda a, o=1.0: Aday3(a, o),
}

AILELER = {"aday0": ["aday0"], "aday1": ["aday1a", "aday1b"],
           "aday2": ["aday2a", "aday2b"], "aday3": ["aday3"]}


def olustur(ad: str, a, olcek: float = 1.0) -> Strateji:
    if ad not in STRATEJILER:
        raise ValueError(f"Bilinmeyen strateji: {ad}. Seçenekler: {', '.join(STRATEJILER)}")
    return STRATEJILER[ad](a, olcek)
