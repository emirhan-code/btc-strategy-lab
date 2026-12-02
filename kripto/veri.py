"""Mum (fiyat) verisi. Binance'in herkese açık verisini kullanır, anahtar gerekmez."""
from __future__ import annotations

import logging
import time

import ccxt
import pandas as pd

log = logging.getLogger(__name__)
SUTUNLAR = ["zaman", "acilis", "yuksek", "dusuk", "kapanis", "hacim"]


def tekrar_dene(is_, deneme: int = 12, bekleme: float = 10):
    """Ağ hatasında bekleyip tekrar dener.

    Bilgisayar uykudan uyanınca Wi-Fi birkaç saniye geç bağlanır;
    12 × 10 sn = en fazla 2 dakika bekler. Sadece okuma işlemleri için
    kullanılır, emir gönderme asla otomatik tekrarlanmaz.
    """
    for i in range(1, deneme + 1):
        try:
            return is_()
        except ccxt.NetworkError as e:
            if i == deneme:
                raise
            log.warning("Ağ hatası (%d/%d): %s. %s sn sonra tekrar.", i, deneme, e, bekleme)
            time.sleep(bekleme)


def mum_tablosu(ham: list, sure_ms: int, simdi_ms: int) -> pd.DataFrame:
    df = pd.DataFrame(ham, columns=SUTUNLAR)
    df["zaman"] = df["zaman"].astype("int64")
    df = df.drop_duplicates("zaman").sort_values("zaman").reset_index(drop=True)
    # Zamanı dolmamış son mum henüz "kapanmadı"; kararlar sadece kapanmış mumlarla verilir.
    df["kapandi"] = df["zaman"] + sure_ms <= simdi_ms
    return df


class BinanceVeri:
    def __init__(self, sembol: str, aralik: str, istemci=None):
        self.ex = istemci or ccxt.binance({"enableRateLimit": True})
        self.sembol = sembol
        self.aralik = aralik
        self.sure_ms = ccxt.Exchange.parse_timeframe(aralik) * 1000

    def simdi_ms(self) -> int:
        return int(time.time() * 1000)

    def mumlar(self, adet: int, aralik: str | None = None) -> pd.DataFrame:
        aralik = aralik or self.aralik
        sure = ccxt.Exchange.parse_timeframe(aralik) * 1000
        ham = tekrar_dene(
            lambda: self.ex.fetch_ohlcv(self.sembol, aralik, limit=min(adet + 1, 1000))
        )
        return mum_tablosu(ham, sure, self.simdi_ms())

    def fiyat(self) -> float:
        return float(tekrar_dene(lambda: self.ex.fetch_ticker(self.sembol))["last"])

    def gecmis(self, baslangic_ms: int, bitis_ms: int | None = None) -> pd.DataFrame:
        """Geçmiş test için uzun dönem verisini 1000'erli parçalar halinde indirir."""
        bitis_ms = bitis_ms or self.simdi_ms()
        satirlar: list = []
        since = baslangic_ms
        while since < bitis_ms:
            parca = tekrar_dene(
                lambda: self.ex.fetch_ohlcv(self.sembol, self.aralik, since=since, limit=1000)
            )
            if not parca:
                break
            satirlar.extend(parca)
            since = parca[-1][0] + self.sure_ms
            log.info("İndirildi: %d mum", len(satirlar))
        df = mum_tablosu(satirlar, self.sure_ms, self.simdi_ms())
        df = df[(df["zaman"] < bitis_ms) & df["kapandi"]]
        return df.drop(columns="kapandi").reset_index(drop=True)


class CsvVeri:
    """İnternetsiz deneme ve testler için: CSV'deki mumları verilen 'şimdi'ye kadar gösterir."""

    def __init__(self, df: pd.DataFrame, aralik: str, simdi_ms: int):
        self.df = df[SUTUNLAR].copy()
        self.sure_ms = ccxt.Exchange.parse_timeframe(aralik) * 1000
        self._simdi = simdi_ms

    def simdi_ms(self) -> int:
        return self._simdi

    def ilerlet(self, simdi_ms: int) -> None:
        self._simdi = simdi_ms

    def mumlar(self, adet: int, aralik: str | None = None) -> pd.DataFrame:
        gorunen = self.df[self.df["zaman"] <= self._simdi]
        if aralik == "1d":
            from .stratejiler import GUN_MS, gunluge_cevir

            g = gunluge_cevir(gorunen)[SUTUNLAR].tail(adet + 1)
            return mum_tablosu(g.values.tolist(), GUN_MS, self._simdi)
        son = gorunen.tail(adet + 1).copy()
        if len(son) and son["zaman"].iloc[-1] + self.sure_ms > self._simdi:
            # Henüz kapanmamış mum: geleceği sızdırmamak için sadece açılış fiyatı bilinir.
            for s in ("yuksek", "dusuk", "kapanis"):
                son.iloc[-1, son.columns.get_loc(s)] = son["acilis"].iloc[-1]
        return mum_tablosu(son.values.tolist(), self.sure_ms, self._simdi)

    def fiyat(self) -> float:
        # Bot mum açıldıktan ~1 dk sonra çalışır; o anki fiyat ≈ açılış fiyatı.
        return float(self.df[self.df["zaman"] <= self._simdi]["acilis"].iloc[-1])
