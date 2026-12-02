#!/usr/bin/env python3
"""Geçmiş test: TEK bir stratejiyi geçmiş Binance verisinde dener ve "al ve tut" ile kıyaslar.
Adayları dürüstçe karşılaştırmak için laboratuvar.py'yi kullan; bu araç hızlı bakış içindir.

    .venv/bin/python backtest.py --baslangic 2021-01-01
    .venv/bin/python backtest.py --baslangic 2021-01-01 --strateji aday2b
    .venv/bin/python backtest.py --baslangic 2023-01-01 --bitis 2024-12-31
    .venv/bin/python backtest.py --csv araclar/ornek.csv     # internetsiz deneme

Sonuçlar sonuclar/ klasörüne yazılır; panelde (streamlit run panel.py) grafik olarak görünür.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys

import pandas as pd

from kripto.ayarlar import PROJE, yukle
from kripto.gecmis_test import calistir, ozet_metni


def ms(tarih: str) -> int:
    return int(pd.Timestamp(tarih, tz="UTC").timestamp() * 1000)


def veri_getir(a, baslangic: str, bitis: str | None, yenile: bool) -> pd.DataFrame:
    from kripto.veri import BinanceVeri

    ad = f"gecmis_{a.sembol.replace('/', '')}_{a.zaman_araligi}_{baslangic}_{bitis or 'simdi'}.csv"
    onbellek = PROJE / "veri" / ad
    if onbellek.exists() and not yenile and bitis:
        return pd.read_csv(onbellek)
    v = BinanceVeri(a.sembol, a.zaman_araligi)
    df = v.gecmis(ms(baslangic), ms(bitis) if bitis else None)
    onbellek.parent.mkdir(exist_ok=True)
    df.to_csv(onbellek, index=False)
    return df


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Stratejiyi geçmiş veride dene")
    p.add_argument("--baslangic", default="2021-01-01", help="YYYY-AA-GG (varsayılan 2021-01-01)")
    p.add_argument("--bitis", help="YYYY-AA-GG (varsayılan: bugün)")
    p.add_argument("--csv", help="Binance yerine bu CSV dosyasını kullan")
    p.add_argument("--yenile", action="store_true", help="önbelleği yok say, veriyi yeniden indir")
    p.add_argument("--ayar", help="ayar dosyası (varsayılan: config.toml)")
    p.add_argument("--sermaye", type=float, help="baslangic_sermaye'yi bu deneme için değiştir")
    p.add_argument("--sermaye-modu", choices=["bilesik", "sabit"], help="sermaye_modu'nu bu deneme için değiştir")
    p.add_argument("--strateji", help="config'teki strateji yerine bunu dene (aday0, aday1a, ... aday3)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    degisiklik = {}
    if args.sermaye:
        degisiklik["baslangic_sermaye"] = args.sermaye
    if args.sermaye_modu:
        degisiklik["sermaye_modu"] = args.sermaye_modu
    if args.strateji:
        degisiklik["strateji"] = args.strateji
    a = yukle(args.ayar, **degisiklik)
    df = pd.read_csv(args.csv) if args.csv else veri_getir(a, args.baslangic, args.bitis, args.yenile)
    print(f"{a.sembol} {a.zaman_araligi}: {len(df)} mum\n")

    sonuc = calistir(df, a)
    print(ozet_metni(sonuc.ozet))

    cikti = PROJE / "sonuclar"
    cikti.mkdir(exist_ok=True)
    sonuc.sermaye.to_csv(cikti / "backtest_sermaye.csv", index=False)
    sonuc.islemler.to_csv(cikti / "backtest_islemler.csv", index=False)
    ayar_ozeti = {k: getattr(a, k) for k in ("strateji", "sembol", "zaman_araligi", "hizli_ema", "yavas_ema",
                                             "atr_periyot", "atr_carpani", "risk_orani", "sermaye_modu",
                                             "baslangic_sermaye", "komisyon", "kayma")}
    (cikti / "backtest_ozet.json").write_text(
        json.dumps({**sonuc.ozet, "ayarlar": ayar_ozeti}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSonuçlar: {cikti}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
