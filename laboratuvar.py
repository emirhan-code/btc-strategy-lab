#!/usr/bin/env python3
"""Strateji laboratuvarı: tüm adayları al-tut, düzenli alım ve mevcut botla yarıştırır.

    .venv/bin/python laboratuvar.py                  # veriyi indirir (ilk sefer birkaç dakika), çalıştırır
    .venv/bin/python laboratuvar.py --kilidi-ac      # EN SONDA, bir kez: kilitli son 12 ayı da değerlendir
    .venv/bin/python laboratuvar.py --csv dosya.csv  # internetsiz (örn. araclar/sentetik_veri.py çıktısı)

Sonuçlar sonuclar/ klasörüne yazılır ve panelde "Laboratuvar" sekmesinde görünür.
Her çalıştırma sonuclar/deneme_gunlugu.csv'ye eklenir; strateji kodunu değiştirip tekrar
denedikçe deneme sayısı artar ve "şans payı" düzeltmesi sertleşir. Bu bilerek böyle.
"""
from __future__ import annotations

import argparse
import logging
import sys

import pandas as pd

from kripto.ayarlar import PROJE, yukle
from kripto.laboratuvar import calistir_laboratuvar, rapor_metni

BINANCE_BTC_BASLANGIC = "2017-08-17"


def veri_getir(a, bitis: str | None, yenile: bool) -> pd.DataFrame:
    from kripto.veri import BinanceVeri

    bitis = bitis or (pd.Timestamp.now(tz="UTC").normalize()).strftime("%Y-%m-%d")
    ad = f"gecmis_{a.sembol.replace('/', '')}_4h_{BINANCE_BTC_BASLANGIC}_{bitis}.csv"
    yol = PROJE / "veri" / ad
    if yol.exists() and not yenile:
        return pd.read_csv(yol)
    print("Binance'ten 4 saatlik veri indiriliyor (ilk seferde birkaç dakika sürebilir)...")
    v = BinanceVeri(a.sembol, "4h")
    df = v.gecmis(int(pd.Timestamp(BINANCE_BTC_BASLANGIC, tz="UTC").timestamp() * 1000),
                  int(pd.Timestamp(bitis, tz="UTC").timestamp() * 1000))
    yol.parent.mkdir(exist_ok=True)
    df.to_csv(yol, index=False)
    return df


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Strateji adaylarını dürüstçe karşılaştır")
    p.add_argument("--csv", help="Binance yerine bu 4 saatlik mum dosyasını kullan")
    p.add_argument("--bitis", help="verinin bitiş tarihi YYYY-AA-GG (varsayılan: bugün)")
    p.add_argument("--yenile", action="store_true", help="önbelleği yok say, veriyi yeniden indir")
    p.add_argument("--kilidi-ac", action="store_true",
                   help="kilitli son dönemi de değerlendir (sadece en sonda, finalist için bir kez)")
    p.add_argument("--wf-baslangic", default="2018-01-01", help="walk-forward başlangıcı (varsayılan 2018-01-01)")
    p.add_argument("--kilit-ay", type=int, default=12)
    p.add_argument("--egitim-ay", type=int, default=24)
    p.add_argument("--test-ay", type=int, default=6)
    p.add_argument("--adim-ay", type=int, default=6)
    p.add_argument("--ayar", help="ayar dosyası (varsayılan: config.toml)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    a = yukle(args.ayar)
    df = pd.read_csv(args.csv) if args.csv else veri_getir(a, args.bitis, args.yenile)
    print(f"{a.sembol}: {len(df)} adet 4 saatlik mum. Bütçe {a.baslangic_sermaye:g} {a.karsit}, "
          f"komisyon %{a.komisyon * 100:g}, kayma %{a.kayma * 100:g}\n")

    gunluk = PROJE / "sonuclar" / "laboratuvar_ozet.json"
    if args.kilidi_ac and gunluk.exists():
        import json

        onceki = json.loads(gunluk.read_text(encoding="utf-8"))
        if onceki.get("kilit", {}).get("acildi"):
            print("UYARI: Kilitli dönem daha önce de açılmış. Ona bakıp strateji değiştirdiysen "
                  "bu dönem artık 'görülmemiş' değil; sonucu buna göre yorumla.\n")

    rapor = calistir_laboratuvar(df, a, wf_baslangic=args.wf_baslangic, kilit_ay=args.kilit_ay,
                                 egitim_ay=args.egitim_ay, test_ay=args.test_ay, adim_ay=args.adim_ay,
                                 kilidi_ac=args.kilidi_ac)
    print(rapor_metni(rapor))
    print(f"\nAyrıntılar: {PROJE / 'sonuclar'}/laboratuvar_ozet.json  ·  Panel: .venv/bin/streamlit run panel.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
