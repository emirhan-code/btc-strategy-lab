"""Strateji laboratuvarı: adayları al-tut, düzenli alım (DCA) ve mevcut botla dürüstçe yarıştırır.

Yöntem (araştırma raporundaki plan):
- Son 12 ay KİLİTLİ: sadece en sonda, bilerek (--kilidi-ac) bir kez açılır.
- Kilitten önceki dönemde ileriye kayan test (walk-forward): 2 yıl eğitim, 6 ay test, 6 ay adım.
  Eğitim penceresi sadece varyant seçmek için kullanılır (1a/1b, 2a/2b; Calmar'ı yüksek olan).
  Ölçütler, test pencerelerinin birleştirilmiş eğrisinden (görmediği dönemler) hesaplanır.
- Maliyet stres testi (2×, 3×), parametre platosu (tüm uzunluklar ×0.75 / ×1.25),
  yoğunlaşma, deneme günlüğüyle düzeltilmiş Sharpe (DSR), 2022 ayı piyasası, blok bootstrap.

Basitleştirme: her varyant tüm dönem boyunca bir kez çalıştırılır ve test pencerelerinde seçilen
varyantın günlük getirileri uç uca eklenir. Pencere sınırında pozisyon durumu varyanttan varyanta
farklı olabilir; bu yaygın ve kabul edilen bir yaklaşıklıktır.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

from .ayarlar import PROJE
from .gecmis_test import calistir
from .stratejiler import AILELER, GUN_MS, gunluge_cevir, olustur

EULER = 0.5772156649
NORMAL = NormalDist()
ADAY_AILELERI = ["aday1", "aday2", "aday3"]


# ------------------------------------------------------------------ temel hesaplar
def gunluk_deger(sermaye: pd.DataFrame) -> pd.Series:
    gun = sermaye["zaman"] // GUN_MS * GUN_MS
    s = sermaye.groupby(gun)["strateji"].last()
    s.index = pd.to_datetime(s.index, unit="ms", utc=True)
    return s


def maruziyet(sonuc) -> pd.Series:
    """Her 4s mumda sermayenin ne kadarının BTC'de olduğu."""
    s = sonuc.sermaye
    return pd.Series(s["maruziyet"].to_numpy(), index=pd.to_datetime(s["zaman"], unit="ms", utc=True))


def dilim(r: pd.Series, bas, bit) -> pd.Series:
    return r[(r.index >= bas) & (r.index < bit)]


def metrik(r: pd.Series) -> dict:
    """Günlük getirilerden özet ölçütler (yıl = 365 gün)."""
    if len(r) < 2:
        return {"cagr": None, "dusus": None, "sharpe": None, "sortino": None, "calmar": None,
                "toplam": None, "gun": len(r)}
    deger = (1 + r).cumprod()
    tepe = np.maximum.accumulate(np.concatenate([[1.0], deger.to_numpy()]))[1:]
    dusus = float((1 - deger.to_numpy() / tepe).max())
    yil = len(r) / 365
    son = float(deger.iloc[-1])
    cagr = son ** (1 / yil) - 1 if son > 0 else -1.0
    std = float(r.std())
    asagi = math.sqrt(float((np.minimum(r, 0) ** 2).mean()))
    return {
        "cagr": cagr,
        "dusus": dusus,
        "sharpe": float(r.mean()) / std * math.sqrt(365) if std > 0 else None,
        "sortino": float(r.mean()) / asagi * math.sqrt(365) if asagi > 0 else None,
        "calmar": cagr / dusus if dusus > 0 else None,
        "toplam": son - 1,
        "gun": len(r),
    }


def pencereler(bas: pd.Timestamp, bit: pd.Timestamp, egitim_ay=24, test_ay=6, adim_ay=6) -> list:
    sonuc, eb = [], bas
    while True:
        ebit = eb + pd.DateOffset(months=egitim_ay)
        tbit = ebit + pd.DateOffset(months=test_ay)
        if tbit > bit:
            break
        sonuc.append((eb, ebit, ebit, tbit))
        eb = eb + pd.DateOffset(months=adim_ay)
    return sonuc


def walk_forward(getiriler: dict[str, pd.Series], pens: list) -> tuple[pd.Series, list[str]]:
    parcalar, secim = [], []
    adlar = list(getiriler)
    for eb, ebit, tb, tbit in pens:
        en_iyi, en_iyi_deger = adlar[0], -math.inf
        for ad in adlar:
            c = metrik(dilim(getiriler[ad], eb, ebit))["calmar"]
            if c is not None and c > en_iyi_deger:
                en_iyi, en_iyi_deger = ad, c
        secim.append(en_iyi)
        parcalar.append(dilim(getiriler[en_iyi], tb, tbit))
    return pd.concat(parcalar), secim


def dca_getiri(kapanis: pd.Series, pens: list, kom: float, kayma: float) -> pd.Series:
    """Her test penceresi nakitle başlar; pencere boyunca her hafta eşit tutarla BTC alınır."""
    parcalar = []
    for _, _, tb, tbit in pens:
        k = dilim(kapanis, tb, tbit)
        if k.empty:
            continue
        alim = max(1, math.ceil(len(k) / 7))
        nakit, btc, degerler = 1.0, 0.0, []
        for j, p in enumerate(k.to_numpy()):
            if j % 7 == 0 and nakit > 1e-12:
                tutar = min(1 / alim, nakit)
                btc += tutar / (p * (1 + kayma)) * (1 - kom)
                nakit -= tutar
            degerler.append(nakit + btc * p * (1 - kom))
        d = pd.Series([1.0] + degerler)
        parcalar.append(pd.Series(d.pct_change().iloc[1:].to_numpy(), index=k.index))
    return pd.concat(parcalar) if parcalar else pd.Series(dtype=float)


def dsr(r: pd.Series, deneme_sr: list[float]) -> dict:
    """Bailey & López de Prado: deneme sayısına göre düzeltilmiş Sharpe olasılığı."""
    T = len(r)
    std = float(r.std())
    if T < 30 or std == 0:
        return {"dsr": None, "N": len(deneme_sr), "sr_yillik": None, "sr0_yillik": None}
    sr = float(r.mean()) / std
    N = max(1, len(deneme_sr))
    sr0 = 0.0
    if N > 1:
        V = float(np.var(deneme_sr, ddof=1))
        if V > 0:
            sr0 = math.sqrt(V) * ((1 - EULER) * NORMAL.inv_cdf(1 - 1 / N)
                                  + EULER * NORMAL.inv_cdf(1 - 1 / (N * math.e)))
    g3 = float(r.skew())
    g4 = float(r.kurt()) + 3
    payda = math.sqrt(max(1e-12, 1 - g3 * sr + (g4 - 1) / 4 * sr ** 2))
    return {"dsr": NORMAL.cdf((sr - sr0) * math.sqrt(T - 1) / payda), "N": N,
            "sr_yillik": sr * math.sqrt(365), "sr0_yillik": sr0 * math.sqrt(365)}


def blok_bootstrap(r: pd.Series, ufuk: int, blok: int = 15, adet: int = 2000, tohum: int = 7) -> dict | None:
    """Getirileri bloklar halinde karıştırarak binlerce alternatif tarih üretir."""
    x = r.to_numpy()
    n = len(x)
    if n < blok * 3:
        return None
    rng = np.random.default_rng(tohum)
    bloklar = math.ceil(ufuk / blok)
    baslar = rng.integers(0, n - blok + 1, size=(adet, bloklar))
    idx = (baslar[:, :, None] + np.arange(blok)).reshape(adet, -1)[:, :ufuk]
    yollar = np.cumprod(1 + x[idx], axis=1)
    tepe = np.maximum.accumulate(np.concatenate([np.ones((adet, 1)), yollar], axis=1), axis=1)[:, 1:]
    getiri = yollar[:, -1] - 1
    dusus = (1 - yollar / tepe).max(axis=1)
    y = lambda v, q: float(np.percentile(v, q))  # noqa: E731
    return {"ufuk_gun": ufuk,
            "getiri_p5": y(getiri, 5), "getiri_p50": y(getiri, 50), "getiri_p95": y(getiri, 95),
            "dusus_p50": y(dusus, 50), "dusus_p95": y(dusus, 95)}


def kod_ozeti() -> str:
    h = hashlib.sha1()
    for ad in ("stratejiler.py", "gecmis_test.py"):
        h.update((Path(__file__).parent / ad).read_bytes())
    return h.hexdigest()[:10]


# ------------------------------------------------------------------ deneme günlüğü
class DenemeGunlugu:
    """Çalıştırılan her strateji × varyant × ölçek bir denemedir; DSR'deki N buradan gelir."""

    SUTUNLAR = ["tarih", "kod", "varyant", "olcek", "maliyet", "sr_gunluk", "gun"]

    def __init__(self, yol: Path):
        self.yol = yol
        if yol.exists():
            # kod bir metin: "2737631580" gibi rakamlardan oluşsa da sayıya çevrilmemeli
            self.df = pd.read_csv(yol, dtype={"kod": str, "varyant": str})
            self.df = self.df.drop_duplicates(["kod", "varyant", "olcek", "maliyet"], keep="last")
        else:
            self.df = pd.DataFrame(columns=self.SUTUNLAR)

    def ekle(self, kod: str, varyant: str, olcek: float, maliyet: float, r: pd.Series) -> None:
        std = float(r.std()) if len(r) > 1 else 0.0
        sr = float(r.mean()) / std if std > 0 else 0.0
        satir = {"tarih": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M"), "kod": str(kod),
                 "varyant": varyant, "olcek": float(olcek), "maliyet": float(maliyet),
                 "sr_gunluk": sr, "gun": len(r)}
        self.df = pd.concat([self.df, pd.DataFrame([satir])], ignore_index=True)
        self.df = self.df.drop_duplicates(["kod", "varyant", "olcek", "maliyet"], keep="last")

    def sharpe_listesi(self) -> list[float]:
        d = self.df[self.df["maliyet"].astype(float) == 1.0]
        return d["sr_gunluk"].astype(float).tolist()

    def kaydet(self) -> None:
        self.yol.parent.mkdir(exist_ok=True)
        self.df.to_csv(self.yol, index=False)


# ------------------------------------------------------------------ ana akış
def calistir_laboratuvar(ham4: pd.DataFrame, a, wf_baslangic="2018-01-01", kilit_ay=12,
                         egitim_ay=24, test_ay=6, adim_ay=6, kilidi_ac=False,
                         cikti: Path | None = None) -> dict:
    cikti = cikti or PROJE / "sonuclar"
    d4 = ham4.sort_values("zaman").drop_duplicates("zaman").reset_index(drop=True)
    dg = gunluge_cevir(d4)
    kapanis = pd.Series(dg["kapanis"].to_numpy(), index=pd.to_datetime(dg["zaman"], unit="ms", utc=True))
    takvim = kapanis.index
    veri_son = takvim[-1] + pd.Timedelta(days=1)
    kilit_bas = (veri_son - pd.DateOffset(months=kilit_ay)).normalize()
    wf_bas = max(pd.Timestamp(wf_baslangic, tz="UTC"), takvim[0])
    pens = pencereler(wf_bas, kilit_bas, egitim_ay, test_ay, adim_ay)
    if not pens:
        raise ValueError("Walk-forward için veri yetersiz: kilitten önce en az bir eğitim+test penceresi gerekli")
    oos_bas, oos_bit = pens[0][2], pens[-1][3]

    kod = kod_ozeti()
    gunluk = DenemeGunlugu(cikti / "deneme_gunlugu.csv")
    tum = [v for vs in AILELER.values() for v in vs]

    # 1) Her varyantı 1×, 2×, 3× maliyetle bir kez tüm veride çalıştır
    getiri: dict[float, dict[str, pd.Series]] = {1.0: {}, 2.0: {}, 3.0: {}}
    sonuclar: dict[str, object] = {}
    for mc in getiri:
        for v in tum:
            s = calistir(d4, a, olustur(v, a), maliyet_carpani=mc)
            r = gunluk_deger(s.sermaye).pct_change().reindex(takvim).fillna(0.0)
            getiri[mc][v] = r
            if mc == 1.0:
                sonuclar[v] = s
            gunluk.ekle(kod, v, 1.0, mc, dilim(r, oos_bas, oos_bit))

    # 2) Walk-forward (her aile için) + kıyaslar
    bh = kapanis.pct_change().fillna(0.0)
    bh_oos = pd.concat([dilim(bh, tb, tbit) for _, _, tb, tbit in pens])
    dca_oos = dca_getiri(kapanis, pens, a.komisyon, a.kayma)
    oos, secimler, stres = {}, {}, {}
    for aile, varyantlar in AILELER.items():
        oos[aile], secimler[aile] = walk_forward({v: getiri[1.0][v] for v in varyantlar}, pens)
        stres[aile] = {mc: metrik(walk_forward({v: getiri[mc][v] for v in varyantlar}, pens)[0])
                       for mc in (2.0, 3.0)}

    # 3) Parametre platosu: en sık seçilen varyant, tüm uzunluklar ×0.75 ve ×1.25
    plato = {}
    for aile in AILELER:
        v = max(set(secimler[aile]), key=secimler[aile].count)
        taban = metrik(dilim(getiri[1.0][v], oos_bas, oos_bit))["sharpe"]
        komsu = {}
        for olcek in (0.75, 1.25):
            s = calistir(d4, a, olustur(v, a, olcek))
            r = gunluk_deger(s.sermaye).pct_change().reindex(takvim).fillna(0.0)
            gunluk.ekle(kod, v, olcek, 1.0, dilim(r, oos_bas, oos_bit))
            komsu[olcek] = metrik(dilim(r, oos_bas, oos_bit))["sharpe"]
        gecti = (taban is not None and taban > 0 and
                 all(x is not None and x > 0 and x >= 0.7 * taban for x in komsu.values()))
        plato[aile] = {"varyant": v, "taban": taban, "x0.75": komsu[0.75], "x1.25": komsu[1.25], "gecti": gecti}

    gunluk.kaydet()
    deneme_sr = gunluk.sharpe_listesi()

    # 4) Ölçütler
    m = {"al_tut": metrik(bh_oos), "dca": metrik(dca_oos)}
    for aile in AILELER:
        m[aile] = metrik(oos[aile])
        m[aile]["islem"] = int(sum(
            ((sonuclar[v].islemler["yon"] == "SAT") &
             (pd.to_datetime(sonuclar[v].islemler["zaman"], unit="ms", utc=True).between(tb, tbit, inclusive="left"))).sum()
            for v, (_, _, tb, tbit) in zip(secimler[aile], pens)))
        paylar = [dilim(maruziyet(sonuclar[v]), tb, tbit) for v, (_, _, tb, tbit) in zip(secimler[aile], pens)]
        paylar = [p for p in paylar if len(p)]
        m[aile]["maruziyet"] = float(pd.concat(paylar).mean()) if paylar else 0.0

    yil22 = (pd.Timestamp("2022-01-01", tz="UTC"), pd.Timestamp("2023-01-01", tz="UTC"))
    bh22 = metrik(dilim(bh_oos, *yil22))["toplam"]
    bantlar = {aile: {"90": blok_bootstrap(oos[aile], 90), "365": blok_bootstrap(oos[aile], 365)}
               for aile in AILELER}

    kilit = None
    if kilidi_ac:
        kilit = {"bas": str(kilit_bas.date()), "bit": str(veri_son.date()),
                 "al_tut": metrik(dilim(bh, kilit_bas, veri_son)), "aileler": {}}
        son_egitim = (kilit_bas - pd.DateOffset(months=egitim_ay), kilit_bas)
        for aile, varyantlar in AILELER.items():
            v = max(varyantlar, key=lambda x: metrik(dilim(getiri[1.0][x], *son_egitim))["calmar"] or -math.inf)
            kilit["aileler"][aile] = {"varyant": v, **metrik(dilim(getiri[1.0][v], kilit_bas, veri_son))}

    tablolar = {}
    for aile in AILELER:
        tablolar[aile] = gecme_tablosu(aile, m, stres, plato, oos, sonuclar, secimler, pens,
                                       deneme_sr, bh22, oos_bas, oos_bit, bantlar, kilit, a)

    gecenler = [x for x in ADAY_AILELERI if tablolar[x]["sonuc"] in ("GEÇTİ", "ÖN ELEMEYİ GEÇTİ")]
    if gecenler:
        kazanan = max(gecenler, key=lambda x: m[x]["calmar"] or -math.inf)
        oneri = (f"{kazanan} ({', '.join(sorted(set(secimler[kazanan])))}) tüm ölçütleri geçti ve Calmar'ı en yüksek."
                 + ("" if kilidi_ac else " Son adım: kilitli 12 ayı bir kez aç (--kilidi-ac)."))
    else:
        oneri = ("Hiçbir aday tüm ölçütleri geçemedi. Dürüst sonuç: mevcut botu (aday0) koru "
                 "ya da düzenli alım / al-tut'a dön. Bu da geçerli ve değerli bir bulgu.")

    rapor = {
        "tarih": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M UTC"),
        "kod": kod,
        "veri": {"bas": str(takvim[0].date()), "bit": str(takvim[-1].date())},
        "kilit": {"bas": str(kilit_bas.date()), "acildi": bool(kilidi_ac)},
        "walk_forward": {"egitim_ay": egitim_ay, "test_ay": test_ay, "adim_ay": adim_ay,
                         "pencere_sayisi": len(pens), "oos_bas": str(oos_bas.date()), "oos_bit": str(oos_bit.date()),
                         "pencereler": [[str(x.date()) for x in p] for p in pens]},
        "secimler": secimler,
        "metrikler": m,
        "stres": {k: {str(mc): v for mc, v in d.items()} for k, d in stres.items()},
        "plato": plato,
        "deneme_sayisi": len(deneme_sr),
        "sansla_beklenen_en_iyi_sharpe": dsr(bh_oos, deneme_sr)["sr0_yillik"],
        "bootstrap": bantlar,
        "kilitli_donem": kilit,
        "gecme_tablolari": tablolar,
        "oneri": oneri,
        "risk_bekcisi_uyarisi": {
            aile: (m[aile]["dusus"] or 0) > a.max_dusus_limiti for aile in AILELER},
        "max_dusus_limiti": a.max_dusus_limiti,
    }
    cikti.mkdir(exist_ok=True)
    egriler = pd.DataFrame({"al_tut": (1 + bh_oos).cumprod(), "dca": (1 + dca_oos).cumprod(),
                            **{aile: (1 + oos[aile]).cumprod() for aile in AILELER}})
    egriler.index = egriler.index.strftime("%Y-%m-%d")
    egriler.rename_axis("tarih").to_csv(cikti / "laboratuvar_egriler.csv")
    (cikti / "laboratuvar_ozet.json").write_text(json.dumps(rapor, ensure_ascii=False, indent=2, default=str),
                                                 encoding="utf-8")
    return rapor


def gecme_tablosu(aile, m, stres, plato, oos, sonuclar, secimler, pens, deneme_sr, bh22,
                  oos_bas, oos_bit, bantlar, kilit, a) -> dict:
    c = m[aile]
    ozel = aile == "aday0"
    satirlar = []

    def ekle(no, ad, gecti, aciklama):
        satirlar.append({"no": no, "olcut": ad, "gecti": gecti, "aciklama": aciklama})

    def f(x, yuzde=False):
        if x is None:
            return "—"
        return f"%{x * 100:.1f}" if yuzde else f"{x:.2f}"

    # 1 Risk başına getiri
    kiyas = ["al_tut", "dca"] + ([] if ozel else ["aday0"])
    sh_ok = c["sharpe"] is not None and all(m[k]["sharpe"] is None or c["sharpe"] >= m[k]["sharpe"] for k in kiyas)
    ca_ok = c["calmar"] is not None and all(m[k]["calmar"] is None or c["calmar"] >= m[k]["calmar"] for k in kiyas)
    ekle(1, "Risk başına getiri", sh_ok and ca_ok,
         f"Sharpe {f(c['sharpe'])}, Calmar {f(c['calmar'])} | " +
         ", ".join(f"{k}: {f(m[k]['sharpe'])}/{f(m[k]['calmar'])}" for k in kiyas))
    # 2 Düşüş
    bh_dd = m["al_tut"]["dusus"]
    ekle(2, "Düşüş", c["dusus"] is not None and bh_dd is not None and c["dusus"] <= 0.6 * bh_dd,
         f"{f(c['dusus'], True)} (sınır: al-tut {f(bh_dd, True)} × 0.6 = {f((bh_dd or 0) * 0.6, True)})")
    # 3 Maliyete dayanıklılık
    s2, s3 = stres[aile][2.0]["sharpe"], stres[aile][3.0]["sharpe"]
    ekle(3, "Maliyete dayanıklılık", s2 is not None and m["al_tut"]["sharpe"] is not None and s2 >= m["al_tut"]["sharpe"],
         f"2× maliyet Sharpe {f(s2)}, 3× {f(s3)} (al-tut {f(m['al_tut']['sharpe'])})")
    # 4 Plato
    p = plato[aile]
    ekle(4, "Parametre platosu", p["gecti"],
         f"{p['varyant']}: taban {f(p['taban'])}, ×0.75 {f(p['x0.75'])}, ×1.25 {f(p['x1.25'])} (en az %70'i olmalı)")
    # 5 Yoğunlaşma
    satis = []
    for v, (_, _, tb, tbit) in zip(secimler[aile], pens):
        isl = sonuclar[v].islemler
        t = pd.to_datetime(isl["zaman"], unit="ms", utc=True)
        satis.append(isl[(isl["yon"] == "SAT") & (t >= tb) & (t < tbit)]["kar"])
    karlar = pd.concat(satis) if satis else pd.Series(dtype=float)
    net = float(karlar.sum()) if len(karlar) else 0.0
    en_iyi_islem = float(karlar.max()) / net if net > 0 and len(karlar) else None
    pen_getiri = [metrik(dilim(oos[aile], tb, tbit))["toplam"] or 0.0 for _, _, tb, tbit in pens]
    pen_top = sum(pen_getiri)
    en_iyi_pen = max(pen_getiri) / pen_top if pen_top > 0 else None
    if net <= 0 or pen_top <= 0:
        aciklama = "net kâr yok, yoğunlaşma ölçülemez"
    else:
        aciklama = (f"en iyi işlem / net kâr = {f(en_iyi_islem, True)}, en iyi 6 ay / toplam = "
                    f"{f(en_iyi_pen, True)} (ikisi de en fazla %50)")
    ekle(5, "Yoğunlaşma", en_iyi_islem is not None and en_iyi_pen is not None
         and en_iyi_islem <= 0.5 and en_iyi_pen <= 0.5, aciklama)
    # 6 DSR
    d = dsr(oos[aile], deneme_sr)
    ekle(6, "Seçim düzeltmesi (DSR)", d["dsr"] is not None and d["dsr"] >= 0.95,
         f"DSR {f(d['dsr'])} (en az 0.95), deneme sayısı N={d['N']}, "
         f"şansla beklenen en iyi Sharpe {f(d['sr0_yillik'])}")
    # 7 Rejim 2022
    yil22 = (pd.Timestamp("2022-01-01", tz="UTC"), pd.Timestamp("2023-01-01", tz="UTC"))
    a22 = metrik(dilim(oos[aile], *yil22))["toplam"]
    if bh22 is None or a22 is None or bh22 >= 0:
        ekle(7, "Rejim (2022 ayısı)", None, "Bu veride 2022 test döneminde değil ya da düşüş yılı değil")
    else:
        ekle(7, "Rejim (2022 ayısı)", a22 >= bh22 / 2,
             f"2022: aday {f(a22, True)}, al-tut {f(bh22, True)} (kaybın en fazla yarısı)")
    # 8 Kilitli dönem
    if kilit is None:
        ekle(8, "Kilitli 12 ay", None, "Kilit açılmadı (en sonda --kilidi-ac ile bir kez)")
    else:
        k, bant = kilit["aileler"][aile], bantlar[aile]["365"]
        ok = (bant is not None and k["toplam"] is not None and
              bant["getiri_p5"] <= k["toplam"] <= bant["getiri_p95"] and
              (k["dusus"] or 0) <= (kilit["al_tut"]["dusus"] or 0))
        ekle(8, "Kilitli 12 ay", ok,
             f"getiri {f(k['toplam'], True)} (beklenen bant {f(bant and bant['getiri_p5'], True)} – "
             f"{f(bant and bant['getiri_p95'], True)}), düşüş {f(k['dusus'], True)} "
             f"(al-tut {f(kilit['al_tut']['dusus'], True)})")

    zorunlu = [s for s in satirlar if s["gecti"] is not None]
    if any(s["gecti"] is False for s in zorunlu):
        sonuc = "KALDI"
    elif kilit is None:
        sonuc = "ÖN ELEMEYİ GEÇTİ"
    else:
        sonuc = "GEÇTİ"
    if ozel:
        sonuc = "TEMEL ÇİZGİ (" + sonuc.lower() + ")"
    return {"sonuc": sonuc, "satirlar": satirlar}


def rapor_metni(r: dict) -> str:
    def f(x, yuzde=False):
        if x is None:
            return "—"
        return f"%{x * 100:+.1f}" if yuzde else f"{x:.2f}"

    wf = r["walk_forward"]
    s = [
        f"Veri: {r['veri']['bas']} → {r['veri']['bit']}   Kilitli dönem: {r['kilit']['bas']} sonrası "
        f"({'AÇILDI' if r['kilit']['acildi'] else 'kapalı'})",
        f"Walk-forward: {wf['pencere_sayisi']} pencere ({wf['egitim_ay']} ay eğitim / {wf['test_ay']} ay test), "
        f"görülmemiş dönem {wf['oos_bas']} → {wf['oos_bit']}",
        "",
        f"{'':10}{'Yıllık':>9}{'Maks.düş':>10}{'Sharpe':>8}{'Calmar':>8}{'Ort.BTC':>9}{'Satış':>7}",
    ]
    for ad in ["al_tut", "dca", "aday0", "aday1", "aday2", "aday3"]:
        m = r["metrikler"][ad]
        maruz = f"%{m['maruziyet'] * 100:.0f}" if "maruziyet" in m else "—"
        s.append(f"{ad:10}{f(m['cagr'], True):>9}{f(-(m['dusus'] or 0), True):>10}{f(m['sharpe']):>8}"
                 f"{f(m['calmar']):>8}{maruz:>9}{m.get('islem', '—')!s:>7}")
    s.append("(Ort.BTC: sermayenin ortalama ne kadarı BTC'de. Hepsi görülmemiş test dönemlerinden.)")
    s += ["", f"Deneme günlüğündeki deneme sayısı: {r['deneme_sayisi']} "
              f"(hiç avantaj olmasa bile şansla beklenen en iyi Sharpe ≈ {f(r['sansla_beklenen_en_iyi_sharpe'])})"]
    for aile in ["aday1", "aday2", "aday3", "aday0"]:
        t = r["gecme_tablolari"][aile]
        secim = ", ".join(f"{v}×{r['secimler'][aile].count(v)}" for v in sorted(set(r["secimler"][aile])))
        s += ["", f"== {aile}: {t['sonuc']}   (seçilen varyantlar: {secim})"]
        for satir in t["satirlar"]:
            isaret = {True: "✓", False: "✗", None: "·"}[satir["gecti"]]
            s.append(f"  {isaret} {satir['no']}. {satir['olcut']}: {satir['aciklama']}")
    uyar = [a for a, v in r["risk_bekcisi_uyarisi"].items() if v]
    if uyar:
        s += ["", f"Not: {', '.join(uyar)} için görülmemiş dönemdeki en büyük düşüş, config'teki "
                  f"max_dusus_limiti (%{r['max_dusus_limiti'] * 100:.0f}) değerinden büyük. Bu stratejiyle "
                  "deneme yapacaksan limiti buna göre ayarla; yoksa bot normal bir düşüşte yeni alımı durdurur."]
    s += ["", "SONUÇ: " + r["oneri"],
          "Bu bir eğitim aracıdır; geçmişte iyi çıkan strateji gelecekte kaybettirebilir. Yatırım tavsiyesi değildir."]
    return "\n".join(s)
