#!/usr/bin/env python3
"""İnternetsiz deneme için sahte 4 saatlik mum verisi üretir.

    python araclar/sentetik_veri.py araclar/ornek.csv

Fiyat yükseliş, düşüş ve yatay dönemler arasında rastgele geçiş yapar.
Gerçek piyasanın yerini tutmaz; sadece kodun çalıştığını görmek içindir.
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

SURE_MS = 4 * 3600 * 1000


def uret(mum_sayisi: int = 4000, tohum: int = 7, baslangic_fiyat: float = 30000.0,
         baslangic_ms: int = 1_640_995_200_000) -> pd.DataFrame:
    rng = np.random.default_rng(tohum)
    rejimler = np.array([0.0012, -0.0010, 0.0])  # yükseliş, düşüş, yatay (mum başına ortalama getiri)
    rejim, getiriler = 2, []
    for _ in range(mum_sayisi):
        if rng.random() < 0.01:
            rejim = int(rng.integers(0, 3))
        getiriler.append(rejimler[rejim] + rng.normal(0, 0.012))
    kapanis = baslangic_fiyat * np.exp(np.cumsum(getiriler))
    acilis = np.concatenate([[baslangic_fiyat], kapanis[:-1]]) * (1 + rng.normal(0, 0.001, mum_sayisi))
    ust = np.maximum(acilis, kapanis) * (1 + np.abs(rng.normal(0, 0.006, mum_sayisi)))
    alt = np.minimum(acilis, kapanis) * (1 - np.abs(rng.normal(0, 0.006, mum_sayisi)))
    zaman = baslangic_ms + np.arange(mum_sayisi, dtype=np.int64) * SURE_MS  # varsayılan 2022-01-01 UTC
    return pd.DataFrame({"zaman": zaman, "acilis": acilis, "yuksek": ust, "dusuk": alt,
                         "kapanis": kapanis, "hacim": rng.uniform(100, 1000, mum_sayisi)})


if __name__ == "__main__":
    cikti = sys.argv[1] if len(sys.argv) > 1 else "araclar/ornek.csv"
    uret().to_csv(cikti, index=False)
    print(f"Yazıldı: {cikti}")
