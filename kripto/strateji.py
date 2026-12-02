"""Trend takip stratejisi. Saf fonksiyonlar: hem canlı bot hem geçmiş test aynı kodu kullanır.

Kural:
- Hızlı EMA yavaş EMA'nın üstündeyse yükseliş trendi var.
- Trend varsa ve bu trendde henüz stop'a takılıp çıkılmadıysa AL.
- Stop: giriş fiyatı - atr_carpani × ATR. Fiyat yükseldikçe stop yukarı çekilir, asla aşağı inmez.
- Trend biterse SAT. Sadece alış (spot), açığa satış ve kaldıraç yok.
"""
from __future__ import annotations

import pandas as pd

AL, SAT, BEKLE = "AL", "SAT", "BEKLE"


def ema(seri: pd.Series, periyot: int) -> pd.Series:
    """Üstel hareketli ortalama: son fiyatlara daha çok ağırlık veren ortalama."""
    return seri.ewm(span=periyot, adjust=False).mean()


def atr(df: pd.DataFrame, periyot: int) -> pd.Series:
    """Ortalama gerçek aralık: bir mumun tipik olarak ne kadar oynadığı (fiyat biriminde)."""
    onceki = df["kapanis"].shift(1)
    aralik = pd.concat(
        [df["yuksek"] - df["dusuk"], (df["yuksek"] - onceki).abs(), (df["dusuk"] - onceki).abs()],
        axis=1,
    ).max(axis=1)
    return aralik.ewm(alpha=1 / periyot, adjust=False).mean()


def isinma_mum_sayisi(a) -> int:
    """Ortalamaların oturması için gereken mum sayısı."""
    return a.yavas_ema * 4 + a.atr_periyot


def hazirla(df: pd.DataFrame, a) -> pd.DataFrame:
    df = df.copy().reset_index(drop=True)
    df["ema_hizli"] = ema(df["kapanis"], a.hizli_ema)
    df["ema_yavas"] = ema(df["kapanis"], a.yavas_ema)
    df["atr"] = atr(df, a.atr_periyot)
    df["trend"] = df["ema_hizli"] > df["ema_yavas"]
    # Şu anki trendin (ya da trendsiz dönemin) başladığı mumun zamanı
    grup = (df["trend"] != df["trend"].shift()).cumsum()
    df["trend_bas"] = df.groupby(grup)["zaman"].transform("first")
    return df


def karar(son, pozisyon_var: bool, son_cikis_mumu: int | None) -> tuple[str, str]:
    """Son kapanmış muma göre ne yapılacağı ve kısa gerekçesi."""
    if pozisyon_var:
        if not son.trend:
            return SAT, "Trend bitti (hızlı EMA yavaşın altına indi)"
        return BEKLE, "Trend sürüyor, pozisyon korunuyor"
    if not son.trend:
        return BEKLE, "Trend yok"
    if son_cikis_mumu is not None and son_cikis_mumu >= son.trend_bas:
        return BEKLE, "Bu trendde stop'a takılındı, yeni trend bekleniyor"
    return AL, "Yükseliş trendi var"


def ilk_stop(giris: float, atr_degeri: float, a) -> float:
    return giris - a.atr_carpani * atr_degeri


def stop_guncelle(eski_stop: float, kapanis: float, atr_degeri: float, a) -> float:
    """İz süren stop: sadece yukarı hareket eder."""
    return max(eski_stop, kapanis - a.atr_carpani * atr_degeri)


def miktar_hesapla(sermaye: float, giris: float, stop: float, a) -> float:
    """Stop çalışırsa kayıp sermaye × risk_orani olacak şekilde miktar.

    Örnek: 1000 USDT, %1 risk → stop'ta en fazla 10 USDT kayıp.
    Giriş 60000, stop 58000 ise birim risk 2000 → 10/2000 = 0.005 BTC.
    """
    birim_risk = giris - stop
    if birim_risk <= 0 or giris <= 0:
        return 0.0
    miktar = sermaye * a.risk_orani / birim_risk
    ust_sinir = sermaye * a.max_pozisyon_orani / giris
    return max(0.0, min(miktar, ust_sinir))


def islem_sermayesi(sermaye: float, a) -> float:
    """Miktar hesabında kullanılacak sermaye. "sabit" modda kâr işlemlere katılmaz."""
    if a.sermaye_modu == "sabit":
        return min(sermaye, a.baslangic_sermaye)
    return sermaye
