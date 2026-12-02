#!/usr/bin/env python3
"""2-3 aylık deneme (sanal / demo / testnet) için geç-kal kontrolü.

    .venv/bin/python deneme_kontrol.py                 # Binance'ten veriyi çekip denemeyi yeniden oynatır
    .venv/bin/python deneme_kontrol.py --csv dosya.csv # internetsiz yeniden oynatma

Deneme kârlılığı ölçmez; kodun, emirlerin, stop'un ve uyku düzeninin doğru çalıştığını ölçer.
Kâr etmek "geçti", zarar etmek "kaldı" demek DEĞİLDİR. 2-3 ayda iyi bir strateji bile
sık sık zarar eder.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

import pandas as pd

from kripto.ayarlar import PROJE, yukle
from kripto.gecmis_test import SURE4, calistir
from kripto.stratejiler import AILELER, olustur

GECIKME_TOLERANSI = 6  # uyku yüzünden en fazla 6 mum (24 saat) geç verilen karar "uyumlu" sayılır


def aile(ad: str) -> str:
    return next(k for k, v in AILELER.items() if ad in v)


def yeniden_oynat(a, strateji: str, ilk_mum: int, csv: str | None, df: pd.DataFrame | None = None):
    if df is not None:
        pass
    elif csv:
        df = pd.read_csv(csv)
    else:
        from kripto.veri import BinanceVeri

        v = BinanceVeri(a.sembol, "4h")
        df = v.gecmis(ilk_mum - 1000 * 86_400_000)  # göstergelerin ısınması için ~1000 gün geriden
    return calistir(df, a, olustur(strateji, a), ilk_karar_ms=ilk_mum)


def kontrol(a, db, csv: str | None = None, df: pd.DataFrame | None = None,
            log_yolu=None, lab_yolu=None) -> tuple[list[dict], dict]:
    log_yolu = log_yolu or PROJE / "gunluk" / "bot.log"
    lab_yolu = lab_yolu or PROJE / "sonuclar" / "laboratuvar_ozet.json"
    kararlar = pd.read_sql("SELECT * FROM kararlar ORDER BY id", db)
    islemler = pd.read_sql("SELECT * FROM islemler ORDER BY id", db)
    sermaye = pd.read_sql("SELECT * FROM sermaye ORDER BY zaman", db)
    if kararlar.empty:
        raise SystemExit("Henüz hiç karar kaydı yok; önce botu bir süre çalıştır.")
    stratejiler = kararlar["strateji"].dropna().unique().tolist()
    strateji = stratejiler[-1] if stratejiler else a.strateji
    bilgi = {"strateji": strateji, "mod": a.mod,
             "bas": pd.to_datetime(kararlar["zaman"].iloc[0], unit="ms", utc=True),
             "bit": pd.to_datetime(kararlar["zaman"].iloc[-1], unit="ms", utc=True),
             "calistirma": len(kararlar), "uyari": []}
    if len(stratejiler) > 1:
        bilgi["uyari"].append(f"Deneme sırasında strateji değişmiş ({', '.join(stratejiler)}); "
                              "deneme sıfırlanmalı (yeni veritabanı ile baştan).")
    satirlar = []

    def ekle(olcut, durum, aciklama):
        satirlar.append({"olcut": olcut, "durum": durum, "aciklama": aciklama})

    # 1) Sinyal uyumu: aynı mumlarla yeniden oynatılan geçmiş test ile karşılaştır
    ilk_mum = int(kararlar["mum_zamani"].iloc[0])
    bt = yeniden_oynat(a, strateji, ilk_mum, csv, df)
    son_mum = int(kararlar["mum_zamani"].iloc[-1])
    mi = bt.islemler
    motor = []
    for r in mi.itertuples():
        karar_mumu = r.zaman if r.neden == "stop" else r.zaman - SURE4
        if karar_mumu <= son_mum:
            yon = {"AL": "AL", "SAT": "SAT"}[r.yon] if r.neden != "azaltma" else "AZALT"
            motor.append((karar_mumu, "STOP" if r.neden == "stop" else yon))
    canli = [(int(r.mum_zamani), r.karar if r.karar != "AL+SAT" else "AL")
             for r in kararlar.itertuples() if r.karar in ("AL", "SAT", "AZALT", "AL+SAT")]
    canli += [(int(z) - int(z) % SURE4, "STOP") for z in islemler.loc[
        islemler["neden"].isin(["stop", "stop_gecildi"]), "zaman"]]
    eslesmeyen_motor, kullanildi = [], set()
    for m_mum, m_yon in motor:
        aday = [i for i, (c_mum, c_yon) in enumerate(canli) if i not in kullanildi and c_yon == m_yon
                and m_mum <= c_mum <= m_mum + GECIKME_TOLERANSI * SURE4]
        if aday:
            kullanildi.add(aday[0])
        else:
            eslesmeyen_motor.append((m_mum, m_yon))
    eslesmeyen_canli = [c for i, c in enumerate(canli) if i not in kullanildi]
    t = lambda ms: pd.to_datetime(ms, unit="ms", utc=True).strftime("%d.%m %H:%M")  # noqa: E731
    if not motor and not canli:
        ekle("Sinyal uyumu", "BİLGİ", "Deneme boyunca hiç işlem sinyali olmadı (yavaş stratejilerde normal)")
    else:
        ayrinti = []
        if eslesmeyen_motor:
            ayrinti.append("geçmiş testte olup canlıda olmayan: " +
                           ", ".join(f"{y} {t(m)}" for m, y in eslesmeyen_motor[:5]))
        if eslesmeyen_canli:
            ayrinti.append("canlıda olup geçmiş testte olmayan: " +
                           ", ".join(f"{y} {t(m)}" for m, y in eslesmeyen_canli[:5]))
        ekle("Sinyal uyumu", "GEÇ" if not ayrinti else "KAL",
             f"{len(motor)} geçmiş test olayı, {len(canli)} canlı olay" +
             (" — hepsi aynı (ya da en fazla 24 saat gecikmeli)" if not ayrinti else " | " + " | ".join(ayrinti)))

    # 2) Uygulama kalitesi: kayma ve komisyon
    olcum = islemler.dropna(subset=["beklenen_fiyat"])
    if a.mod == "sanal":
        ekle("Uygulama kalitesi", "BİLGİ", "Sanal modda kayma bir varsayım; ölçmek için demo/testnet gerekir")
    elif olcum.empty:
        ekle("Uygulama kalitesi", "BİLGİ", "Ölçülecek işlem yok")
    else:
        k = olcum.apply(lambda r: r.fiyat / r.beklenen_fiyat - 1 if r.yon == "AL"
                        else 1 - r.fiyat / r.beklenen_fiyat, axis=1)
        kom = (olcum["komisyon"] / olcum["tutar"]).mean()
        ok = k.median() <= a.kayma and k.quantile(0.9) <= 2 * a.kayma and kom <= a.komisyon * 1.1
        ekle("Uygulama kalitesi", "GEÇ" if ok else "KAL",
             f"kayma medyan %{k.median() * 100:.3f}, 90. yüzdelik %{k.quantile(0.9) * 100:.3f} "
             f"(varsayım %{a.kayma * 100:.3f}), ortalama komisyon %{kom * 100:.3f}")

    # 3) Operasyon: stop'suz pozisyon, çalıştırma aralıkları, hatalar
    stoplu = olustur(strateji, a).stop_var
    stopsuz = int(((kararlar["pozisyon"] == 1) & (kararlar["stop_var"] == 0)).sum()) if stoplu else 0
    aralik = kararlar["zaman"].diff().dropna() / 3_600_000
    kacan = int((aralik > 4.5).sum())
    en_uzun = float(aralik.max()) if len(aralik) else 0.0
    hatalar = 0
    if log_yolu.exists():
        hatalar = sum("Çalıştırma başarısız" in s for s in log_yolu.read_text(encoding="utf-8").splitlines())
    ekle("Operasyon", "KAL" if stopsuz else "GEÇ",
         f"stop'suz açık pozisyon görülen çalıştırma: {stopsuz}; 4 saatten uzun ara: {kacan} kez "
         f"(en uzun {en_uzun:.0f} saat); başarısız çalıştırma (günlükte): {hatalar}")

    # 4) Borsa kuralları
    sorunlu = islemler["neden"].isin(["satilamadi", "stop_konamadi", "kayip"]).sum()
    reddedilen = 0
    if log_yolu.exists():
        reddedilen = sum(("reddedildi" in s or "Stop emri konamadı" in s)
                         for s in log_yolu.read_text(encoding="utf-8").splitlines())
    ekle("Borsa kuralları", "GEÇ" if sorunlu == 0 and reddedilen == 0 else "KAL",
         f"sorunlu kapanış: {sorunlu}, reddedilen emir/stop (günlükte): {reddedilen}")

    # 5) İzleme hatası: canlı kâr/zarar ile yeniden oynatılan geçmiş testin farkı
    canli_kar = float(sermaye["sermaye"].iloc[-1] - a.baslangic_sermaye) if len(sermaye) else 0.0
    s = bt.sermaye[bt.sermaye["zaman"] <= son_mum]
    motor_kar = float(s["strateji"].iloc[-1] - a.baslangic_sermaye) if len(s) else 0.0
    butce = float(islemler["tutar"].abs().sum()) * (a.komisyon + a.kayma) + 0.005 * a.baslangic_sermaye
    fark = abs(canli_kar - motor_kar)
    ekle("İzleme hatası", "GEÇ" if fark <= butce else "KAL",
         f"canlı {canli_kar:+.2f}, geçmiş test {motor_kar:+.2f}, fark {fark:.2f} (bütçe {butce:.2f} {a.karsit})")

    # 6) Akıl sağlığı: laboratuvarın beklenen bandı içinde mi?
    lab = lab_yolu
    getiri = canli_kar / a.baslangic_sermaye
    deger = sermaye["sermaye"]
    dusus = float((1 - deger / deger.cummax()).max()) if len(deger) else 0.0
    if not lab.exists():
        ekle("Akıl sağlığı sınırı", "BİLGİ", "Laboratuvar sonucu yok (önce laboratuvar.py)")
    else:
        bant = json.loads(lab.read_text(encoding="utf-8"))["bootstrap"].get(aile(strateji), {}).get("90")
        if not bant:
            ekle("Akıl sağlığı sınırı", "BİLGİ", "Bu strateji için bant hesaplanamamış")
        else:
            icinde = bant["getiri_p5"] <= getiri <= bant["getiri_p95"] and dusus <= bant["dusus_p95"]
            baska_hata = any(x["durum"] == "KAL" for x in satirlar)
            durum = "GEÇ" if icinde else ("KAL" if baska_hata else "BİLGİ")
            ekle("Akıl sağlığı sınırı", durum,
                 f"getiri %{getiri * 100:+.1f} (90 günlük beklenen bant %{bant['getiri_p5'] * 100:+.1f} – "
                 f"%{bant['getiri_p95'] * 100:+.1f}), düşüş %{dusus * 100:.1f} (bant üstü %{bant['dusus_p95'] * 100:.1f})")
    return satirlar, bilgi


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Deneme dönemi geç-kal kontrolü")
    p.add_argument("--csv", help="yeniden oynatma için 4 saatlik mum dosyası (internetsiz)")
    p.add_argument("--ayar", help="ayar dosyası (varsayılan: config.toml)")
    args = p.parse_args(argv)
    a = yukle(args.ayar)
    if not a.veritabani.exists():
        print(f"Kayıt bulunamadı: {a.veritabani}")
        return 1
    db = sqlite3.connect(f"file:{a.veritabani}?mode=ro", uri=True)
    satirlar, bilgi = kontrol(a, db, args.csv)
    gun = (bilgi["bit"] - bilgi["bas"]).days
    print(f"Deneme: {bilgi['mod']} modu, strateji {bilgi['strateji']}, "
          f"{bilgi['bas']:%d.%m.%Y} → {bilgi['bit']:%d.%m.%Y} ({gun} gün, {bilgi['calistirma']} çalıştırma)\n")
    for u in bilgi["uyari"]:
        print("UYARI:", u)
    for s in satirlar:
        print(f"  [{s['durum']:5}] {s['olcut']}: {s['aciklama']}")
    kaldi = [s for s in satirlar if s["durum"] == "KAL"]
    print()
    if kaldi:
        print("SONUÇ: KALDI. Yukarıdaki KAL satırlarının nedenini bul ve düzelt; düzelttikten sonra deneme yeniden başlar.")
    elif gun < 60:
        print(f"SONUÇ: Şimdilik sorun yok, ama deneme henüz {gun} gün. En az 60-90 gün tamamlanmalı.")
    else:
        print("SONUÇ: GEÇTİ. Kod, emirler ve stoplar beklendiği gibi çalışıyor. Sonraki adım: en küçük tutarla "
              "(örn. 25 USD) birkaç haftalık canlı aşamada gerçek kaymayı ölçmek.")
    print("Hatırlatma: kâr etmek 'geçti', zarar etmek 'kaldı' demek değildir.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
