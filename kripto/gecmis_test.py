"""Geçmiş test motoru. Bütün strateji adaylarını canlı botla aynı kurallarla çalıştırır.

Gerçekçi olmak için:
- Karar 4 saatlik mum kapanışında verilir, işlem bir sonraki mumun açılışında yapılır
  (canlı bot da mum kapandıktan ~1 dk sonra çalışır).
- Günlük veri 4 saatlik mumlardan UTC gününe göre üretilir; sadece kapanmış günler kullanılır.
- Her işlemde komisyon ve kayma düşülür (maliyet_carpani ile 2×, 3× stres testi yapılabilir).
- Stop, mumun en düşük fiyatı stop'a değerse çalışır; fiyat stop'un altında açıldıysa
  açılış fiyatından satılır. Ani düşüşte limit emrinin hiç dolmama riski burada görünmez.
- Borsa kuralları: miktar adımına aşağı yuvarlama, en küçük işlem tutarı (stop emri dahil).
- Risk bekçisinin günlük/düşüş limitleri burada uygulanmaz; sadece stratejinin kendisi ölçülür.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .strateji import islem_sermayesi
from .stratejiler import Baglam, gunluge_cevir, gunluk_indeks, olustur

SURE4 = 4 * 3600 * 1000
GUVENLIK_PAYI = 0.999


@dataclass
class Sonuc:
    sermaye: pd.DataFrame    # zaman, strateji, al_tut, pozisyonda, maruziyet
    islemler: pd.DataFrame   # zaman, yon, neden, fiyat, miktar, tutar, kar
    ozet: dict


def en_buyuk_dusus(deger: pd.Series) -> float:
    return float((1 - deger / deger.cummax()).max())


def hedef_degisti(hedef: float, son_hedef: float, poz_var: bool) -> bool:
    return round(hedef, 6) != round(son_hedef, 6) or (hedef > 0) != poz_var


def calistir(ham: pd.DataFrame, a, strateji=None, maliyet_carpani: float = 1.0,
             ilk_karar_ms: int | None = None) -> Sonuc:
    """ilk_karar_ms: verilirse göstergeler tüm veriden hesaplanır ama ilk karar bu mumda verilir
    (deneme kontrolünde canlı botla aynı andan, nakitle başlamak için)."""
    strat = strateji or olustur(a.strateji, a)
    d4 = (ham[["zaman", "acilis", "yuksek", "dusuk", "kapanis", "hacim"]]
          .sort_values("zaman").drop_duplicates("zaman").reset_index(drop=True))
    d4["zaman"] = d4["zaman"].astype("int64")
    dg = gunluge_cevir(d4)
    strat.hazirla(d4, dg)
    Z = d4["zaman"].to_numpy()
    O, H, Lo, C = (d4[s].to_numpy(float) for s in ("acilis", "yuksek", "dusuk", "kapanis"))
    igm = gunluk_indeks(Z, SURE4, dg["zaman"].to_numpy())

    bas = strat.isinma_4s
    if strat.gunluk_isinma:
        uygun = (igm >= strat.gunluk_isinma).nonzero()[0]
        if len(uygun) == 0:
            raise ValueError("Veri bu strateji için çok kısa (günlük ısınma yetmiyor)")
        bas = max(bas, int(uygun[0]))
    if ilk_karar_ms is not None:
        bas = max(bas, int(np.searchsorted(Z, ilk_karar_ms)))
    if len(d4) <= bas + 10:
        raise ValueError(f"Veri çok kısa: {len(d4)} mum, en az {bas + 10} gerekli")

    kom, kayma = a.komisyon * maliyet_carpani, a.kayma * maliyet_carpani
    adim, asgari, limit_payi = a.miktar_adimi, a.asgari_tutar, a.stop_limit_payi

    def yuvarla(m: float) -> float:
        return round(math.floor(m / adim + 1e-9) * adim, 12)

    d = {"nakit": float(a.baslangic_sermaye), "poz": None, "toz": 0.0, "hedef": 0.0,
         "son_cikis": None, "komisyon": 0.0}
    islemler, satirlar, atlanan = [], [], set()

    def sermaye(P: float) -> float:
        poz = d["poz"]
        return d["nakit"] + (poz["miktar"] * P * (1 - kom) if poz else 0.0)

    def sat(miktar: float, f: float, neden: str, mum: int, z: int) -> None:
        poz = d["poz"]
        brut = miktar * f
        k = brut * kom
        d["nakit"] += brut - k
        d["komisyon"] += k
        maliyet = poz["maliyet"] * miktar / poz["miktar"]
        islemler.append({"zaman": z, "yon": "SAT", "neden": neden, "fiyat": f, "miktar": miktar,
                         "tutar": brut - k, "kar": brut - k - maliyet})
        poz["maliyet"] -= maliyet
        poz["miktar"] = round(poz["miktar"] - miktar, 12)
        if poz["miktar"] <= 1e-12:
            d["poz"], d["son_cikis"], d["hedef"] = None, mum, 0.0

    def uygula(karar, P: float, mum: int, z: int) -> None:
        poz, hedef, yeni = d["poz"], karar.hedef_pay, False
        if hedef is not None and hedef_degisti(hedef, d["hedef"], poz is not None):
            if hedef <= 0:
                if poz:
                    sat(poz["miktar"], P * (1 - kayma), "sinyal", mum, z)
                d["hedef"] = 0.0
            else:
                mevcut = poz["miktar"] * P if poz else 0.0
                fark = hedef * islem_sermayesi(sermaye(P), a) - mevcut
                if fark >= asgari:
                    miktar = yuvarla(fark / P)
                    tahmini = yuvarla(miktar * (1 - kom) + d["toz"])
                    toplam = (poz["miktar"] if poz else 0.0) + tahmini
                    if poz is None and karar.stop_mesafe:
                        stop = P - karar.stop_mesafe
                    else:
                        stop = karar.stop or (poz["stop"] if poz and poz["stop"] > 0 else None)
                    alt = stop * (1 - limit_payi) if stop else P
                    if (stop is not None and not 0 < stop < P * GUVENLIK_PAYI) \
                            or miktar * P < asgari or toplam * alt < asgari * 1.02:
                        atlanan.add(mum)
                        return
                    fill = P * (1 + kayma)
                    maliyet = miktar * fill
                    d["nakit"] -= maliyet
                    d["komisyon"] += miktar * kom * fill
                    net = miktar * (1 - kom) + d["toz"]
                    elde = yuvarla(net)
                    d["toz"] = max(0.0, net - elde)
                    if poz is None:
                        stop = fill - karar.stop_mesafe if karar.stop_mesafe else (karar.stop or 0.0)
                        d["poz"] = poz = {"miktar": elde, "maliyet": maliyet, "stop": stop, "zaman": z}
                    else:
                        poz["miktar"] += elde
                        poz["maliyet"] += maliyet
                        if karar.stop:
                            poz["stop"] = karar.stop
                    islemler.append({"zaman": z, "yon": "AL", "neden": "sinyal", "fiyat": fill,
                                     "miktar": elde, "tutar": maliyet, "kar": float("nan")})
                    d["hedef"], yeni = hedef, True
                elif fark <= -asgari and poz:
                    q = yuvarla(-fark / P)
                    kalan = poz["miktar"] - q
                    alt = poz["stop"] * (1 - limit_payi) if poz["stop"] > 0 else P
                    if not (q * P < asgari or kalan * P < 2 * asgari or kalan * alt < asgari * 1.02):
                        sat(q, P * (1 - kayma), "azaltma", mum, z)
                    d["hedef"] = hedef
                else:
                    d["hedef"] = hedef
        poz = d["poz"]
        if poz is not None and not yeni and karar.stop is not None and karar.stop > 0:
            ist = karar.stop
            ayni = poz["stop"] > 0 and abs(ist - poz["stop"]) <= poz["stop"] * 0.002
            if not ayni and ist < P * GUVENLIK_PAYI and poz["miktar"] * ist * (1 - limit_payi) >= asgari * 1.02:
                poz["stop"] = ist

    bekleyen = None
    for i in range(bas, len(d4)):
        z = int(Z[i])
        # 1) Önceki mum kapanışında verilen kararı bu mumun açılışında uygula
        if bekleyen is not None:
            uygula(bekleyen[0], O[i], bekleyen[1], z)
            bekleyen = None
        # 2) Mum içinde stop çalıştı mı?
        poz = d["poz"]
        if poz is not None and poz["stop"] > 0 and Lo[i] <= poz["stop"]:
            sat(poz["miktar"], min(O[i], poz["stop"]) * (1 - kayma), "stop", z, z)
        # 3) Mum kapanışında karar
        poz = d["poz"]
        b = Baglam(i, int(igm[i]), poz is not None, poz["stop"] if poz else 0.0, d["son_cikis"])
        bekleyen = (strat.karar(b), z)
        deger = sermaye(C[i])
        btc = poz["miktar"] * C[i] * (1 - kom) if poz else 0.0
        satirlar.append((z, deger, poz is not None, btc / deger if deger > 0 else 0.0, C[i]))

    s = pd.DataFrame(satirlar, columns=["zaman", "strateji", "pozisyonda", "maruziyet", "kapanis"])
    ilk = O[bas] * (1 + kayma)
    s["al_tut"] = a.baslangic_sermaye / ilk * (1 - kom) * s["kapanis"] * (1 - kom)
    s = s.drop(columns="kapanis")
    isl = pd.DataFrame(islemler, columns=["zaman", "yon", "neden", "fiyat", "miktar", "tutar", "kar"])
    ozet = ozet_cikar(s, isl, a, d["komisyon"], d["poz"] is not None)
    ozet["kucuk_butce_atlanan"] = len(atlanan)
    ozet["strateji_adi"] = strat.ad
    ozet["strateji_aciklama"] = strat.aciklama
    return Sonuc(s, isl, ozet)


def ozet_cikar(s: pd.DataFrame, isl: pd.DataFrame, a, komisyon: float, acik: bool) -> dict:
    b = float(a.baslangic_sermaye)
    orta = len(s) // 2

    def getiri(seri, i, j):
        return float(seri.iloc[j] / seri.iloc[i] - 1)

    satislar = isl[isl["yon"] == "SAT"]
    kazanan = satislar[satislar["kar"] > 0]
    kaybeden = satislar[satislar["kar"] <= 0]
    net = float(satislar["kar"].sum())
    tarih = lambda ms: pd.to_datetime(ms, unit="ms", utc=True).strftime("%Y-%m-%d")  # noqa: E731
    return {
        "baslangic": tarih(s["zaman"].iloc[0]),
        "bitis": tarih(s["zaman"].iloc[-1]),
        "mum_sayisi": int(len(s)),
        "baslangic_sermaye": b,
        "son_sermaye": round(float(s["strateji"].iloc[-1]), 2),
        "strateji_getiri": round(float(s["strateji"].iloc[-1] / b - 1), 4),
        "al_tut_getiri": round(float(s["al_tut"].iloc[-1] / b - 1), 4),
        "strateji_en_buyuk_dusus": round(en_buyuk_dusus(s["strateji"]), 4),
        "al_tut_en_buyuk_dusus": round(en_buyuk_dusus(s["al_tut"]), 4),
        "islem_sayisi": int(len(satislar)),
        "kazanma_orani": round(float(len(kazanan) / len(satislar)), 4) if len(satislar) else 0.0,
        "ortalama_kazanc": round(float(kazanan["kar"].mean()), 2) if len(kazanan) else 0.0,
        "ortalama_kayip": round(float(kaybeden["kar"].mean()), 2) if len(kaybeden) else 0.0,
        "stop_ile_cikis": int((satislar["neden"] == "stop").sum()),
        "en_iyi_islem_payi": round(float(satislar["kar"].max() / net), 4) if net > 0 else None,
        "toplam_komisyon": round(komisyon, 2),
        "piyasada_kalma_orani": round(float(s["pozisyonda"].mean()), 4),
        "ilk_yari_strateji": round(getiri(s["strateji"], 0, orta), 4),
        "ilk_yari_al_tut": round(getiri(s["al_tut"], 0, orta), 4),
        "ikinci_yari_strateji": round(getiri(s["strateji"], orta, -1), 4),
        "ikinci_yari_al_tut": round(getiri(s["al_tut"], orta, -1), 4),
        "sonda_acik_pozisyon": bool(acik),
        "sermaye_modu": a.sermaye_modu,
    }


def ozet_metni(o: dict) -> str:
    y = lambda x: f"%{x * 100:+.1f}"  # noqa: E731
    satirlar = [
        f"Strateji: {o.get('strateji_adi', '?')} ({o.get('strateji_aciklama', '')})",
        f"Dönem: {o['baslangic']} → {o['bitis']} ({o['mum_sayisi']} mum)",
        "",
        f"{'':28}{'Strateji':>12}{'Al-tut':>12}",
        f"{'Toplam getiri':28}{y(o['strateji_getiri']):>12}{y(o['al_tut_getiri']):>12}",
        f"{'En büyük düşüş':28}{'%' + format(o['strateji_en_buyuk_dusus'] * 100, '.1f'):>12}"
        f"{'%' + format(o['al_tut_en_buyuk_dusus'] * 100, '.1f'):>12}",
        f"{'İlk yarı getirisi':28}{y(o['ilk_yari_strateji']):>12}{y(o['ilk_yari_al_tut']):>12}",
        f"{'İkinci yarı getirisi':28}{y(o['ikinci_yari_strateji']):>12}{y(o['ikinci_yari_al_tut']):>12}",
        "",
        f"Son sermaye: {o['son_sermaye']:.2f} (başlangıç {o['baslangic_sermaye']:.2f})",
        f"Satış işlemi: {o['islem_sayisi']}  (stop ile çıkış: {o['stop_ile_cikis']})",
        f"Kazanma oranı: %{o['kazanma_orani'] * 100:.1f}",
        f"Ortalama kazanç / kayıp: {o['ortalama_kazanc']:+.2f} / {o['ortalama_kayip']:+.2f}",
        f"Ödenen komisyon: {o['toplam_komisyon']:.2f}",
        f"Piyasada kalma oranı: %{o['piyasada_kalma_orani'] * 100:.1f}",
    ]
    if o.get("kucuk_butce_atlanan"):
        satirlar.append(f"Bütçe küçük olduğu için yapılamayan alım kararı: {o['kucuk_butce_atlanan']} "
                        "(borsanın en küçük işlem tutarı yüzünden)")
    if o["sonda_acik_pozisyon"]:
        satirlar.append("Not: dönem sonunda açık pozisyon var, anlık değeriyle hesaplandı.")
    return "\n".join(satirlar)
