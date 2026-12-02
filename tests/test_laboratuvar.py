"""Laboratuvar (walk-forward, DSR, bootstrap) ve deneme kontrol aracı."""
import json
import sqlite3

import numpy as np
import pandas as pd
import pytest
from yardimci import SURE_MS, KOK, ayarlar, uret

from kripto import laboratuvar as lab

DAKIKA = 60_000


@pytest.fixture(scope="module")
def uzun_veri():
    bas = int(pd.Timestamp("2017-08-17", tz="UTC").timestamp() * 1000)
    return uret(16000, tohum=11, baslangic_fiyat=4000, baslangic_ms=bas)


@pytest.fixture(scope="module")
def rapor(uzun_veri, tmp_path_factory):
    cikti = tmp_path_factory.mktemp("lab")
    r = lab.calistir_laboratuvar(uzun_veri, ayarlar(), cikti=cikti)
    return r, cikti


def test_laboratuvar_ciktilari(rapor):
    r, cikti = rapor
    assert r["walk_forward"]["pencere_sayisi"] >= 5
    assert not r["kilit"]["acildi"]
    for aile in ("aday0", "aday1", "aday2", "aday3"):
        t = r["gecme_tablolari"][aile]
        assert [s["no"] for s in t["satirlar"]] == list(range(1, 9))
        assert t["satirlar"][7]["gecti"] is None  # kilit açılmadan 8. madde değerlendirilmez
        assert len(r["secimler"][aile]) == r["walk_forward"]["pencere_sayisi"]
    egriler = pd.read_csv(cikti / "laboratuvar_egriler.csv")
    assert {"al_tut", "dca", "aday0", "aday1", "aday2", "aday3"} <= set(egriler.columns)
    json.loads((cikti / "laboratuvar_ozet.json").read_text(encoding="utf-8"))
    print(lab.rapor_metni(r))


def test_kilitli_donem_test_sonuclarini_etkilemez(uzun_veri, rapor, tmp_path):
    """Kilidi açmak, walk-forward (görülmemiş dönem) sonuçlarını değiştirmemeli."""
    r, _ = rapor
    r2 = lab.calistir_laboratuvar(uzun_veri, ayarlar(), cikti=tmp_path, kilidi_ac=True)
    assert r2["metrikler"] == r["metrikler"]
    assert r2["gecme_tablolari"]["aday3"]["satirlar"][7]["gecti"] is not None


def test_deneme_sayisi_tekrar_calistirinca_artmaz(uzun_veri, tmp_path):
    a = ayarlar()
    n1 = lab.calistir_laboratuvar(uzun_veri, a, cikti=tmp_path)["deneme_sayisi"]
    n2 = lab.calistir_laboratuvar(uzun_veri, a, cikti=tmp_path)["deneme_sayisi"]
    assert n1 == n2 == 14  # 6 varyant + 4 aile × 2 plato ölçeği


def test_walk_forward_egitimde_iyi_olani_secer():
    gun = pd.date_range("2020-01-01", periods=1000, freq="D", tz="UTC")
    rng = np.random.default_rng(0)
    iyi = pd.Series(rng.normal(0.002, 0.01, len(gun)), index=gun)
    kotu = pd.Series(rng.normal(-0.002, 0.01, len(gun)), index=gun)
    pens = lab.pencereler(gun[0], gun[-1], 12, 3, 3)
    _, secim = lab.walk_forward({"kotu": kotu, "iyi": iyi}, pens)
    assert set(secim) == {"iyi"}


def test_dsr_mantigi():
    gun = pd.date_range("2018-01-01", periods=2000, freq="D", tz="UTC")
    rng = np.random.default_rng(1)
    gurultu = pd.Series(rng.normal(0, 0.02, len(gun)), index=gun)
    guclu = pd.Series(rng.normal(0.004, 0.02, len(gun)), index=gun)
    denemeler = list(rng.normal(0, 0.02, 50))  # 50 deneme
    assert lab.dsr(gurultu, denemeler)["dsr"] < 0.5
    assert lab.dsr(guclu, denemeler)["dsr"] > 0.95
    tek = lab.dsr(guclu, [0.1])  # tek denemede düzeltme yok
    assert tek["sr0_yillik"] == 0.0


def test_dca_tum_pencereyi_kapsar():
    gun = pd.date_range("2020-01-01", periods=400, freq="D", tz="UTC")
    fiyat = pd.Series(np.linspace(100, 200, len(gun)), index=gun)
    pens = lab.pencereler(gun[0], gun[-1] + pd.Timedelta(days=1), 6, 6, 6)
    r = lab.dca_getiri(fiyat, pens, 0.001, 0.0005)
    assert len(r) == sum(len(lab.dilim(fiyat, tb, tbit)) for _, _, tb, tbit in pens)
    assert r.sum() > 0  # yükselen piyasada DCA kazanır


def test_bootstrap_bandi():
    gun = pd.date_range("2020-01-01", periods=800, freq="D", tz="UTC")
    r = pd.Series(np.random.default_rng(2).normal(0.001, 0.02, len(gun)), index=gun)
    b = lab.blok_bootstrap(r, 90)
    assert b["getiri_p5"] < b["getiri_p50"] < b["getiri_p95"]
    assert 0 < b["dusus_p50"] < b["dusus_p95"] < 1


def test_deneme_kontrol_temiz_denemeyi_gecirir(tmp_path, uzun_veri):
    from deneme_kontrol import kontrol

    from bot import Bot
    from kripto.borsa import SanalBorsa
    from kripto.kayit import Kayit
    from kripto.risk import RiskBekcisi
    from kripto.veri import CsvVeri

    a = ayarlar(strateji="aday0")
    bas = int(pd.Timestamp("2022-03-01", tz="UTC").timestamp() * 1000)
    veri = CsvVeri(uzun_veri, "4h", bas + DAKIKA)
    kayit = Kayit(tmp_path / "deneme.db")
    bot = Bot(a, veri, SanalBorsa(a, veri), kayit, RiskBekcisi(a, kayit, tmp_path / "DURDUR"))
    rng = np.random.default_rng(3)
    for i in range(400):
        if rng.random() < 0.3:  # bilgisayar uykuda
            continue
        veri.ilerlet(bas + i * SURE_MS + DAKIKA)
        bot.calistir()
    db = sqlite3.connect(tmp_path / "deneme.db")
    satirlar, bilgi = kontrol(a, db, df=uzun_veri, log_yolu=tmp_path / "yok.log", lab_yolu=tmp_path / "yok.json")
    durumlar = {s["olcut"]: s["durum"] for s in satirlar}
    assert "KAL" not in durumlar.values(), satirlar
    assert durumlar["Sinyal uyumu"] in ("GEÇ", "BİLGİ")
    assert bilgi["strateji"] == "aday0"


def test_deneme_kontrol_stopsuz_pozisyonu_yakalar(tmp_path, uzun_veri):
    from deneme_kontrol import kontrol

    from kripto.kayit import Kayit

    a = ayarlar(strateji="aday0")
    k = Kayit(tmp_path / "bozuk.db")
    z = int(pd.Timestamp("2022-03-01", tz="UTC").timestamp() * 1000)
    k.sermaye_yaz(z, 1000, 1)
    with k.db:
        k.db.execute("INSERT INTO kararlar (zaman, mum_zamani, kapanis, karar, aciklama, strateji, pozisyon, stop_var) "
                     "VALUES (?, ?, 1, 'BEKLE', 'x', 'aday0', 1, 0)", (z, z - SURE_MS))
    satirlar, _ = kontrol(a, k.db, df=uzun_veri, log_yolu=tmp_path / "yok.log", lab_yolu=tmp_path / "yok.json")
    assert {s["olcut"]: s["durum"] for s in satirlar}["Operasyon"] == "KAL"


def test_belgelenen_dosyalar_var():
    for ad in ("bot.py", "backtest.py", "laboratuvar.py", "deneme_kontrol.py", "panel.py", "README.md", "README.tr.md"):
        assert (KOK / ad).exists()
