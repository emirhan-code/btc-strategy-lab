"""Strateji adaylarının kuralları ve geçmiş test motorunun dürüstlüğü."""
import numpy as np
import pandas as pd
import pytest
from yardimci import SURE_MS, ayarlar, uret

from kripto.gecmis_test import calistir
from kripto.stratejiler import STRATEJILER, Aday3, gunluge_cevir, gunluk_indeks, olustur

GUN = 86_400_000


@pytest.fixture(scope="module")
def veri():
    return uret(4200, tohum=5)


@pytest.mark.parametrize("ad", list(STRATEJILER))
def test_gelecege_bakmiyor(veri, ad):
    """Veri ileride kesilse de geçmişteki kararlar aynı kalmalı (geleceğe bakma yok)."""
    a = ayarlar(strateji=ad)
    tam = calistir(veri, a)
    k = 3800
    kisa = calistir(veri.iloc[:k], a)
    sinir = int(veri.zaman.iloc[k - 2])
    t = tam.sermaye[tam.sermaye.zaman < sinir].reset_index(drop=True)
    s = kisa.sermaye[kisa.sermaye.zaman < sinir].reset_index(drop=True)
    pd.testing.assert_frame_equal(t, s)


@pytest.mark.parametrize("ad", list(STRATEJILER))
def test_hesap_tutarli(veri, ad):
    a = ayarlar(strateji=ad)
    s = calistir(veri, a)
    assert s.ozet["islem_sayisi"] > 0
    if not s.ozet["sonda_acik_pozisyon"]:
        kar = s.islemler.loc[s.islemler.yon == "SAT", "kar"].sum()
        assert a.baslangic_sermaye + kar == pytest.approx(s.ozet["son_sermaye"], abs=0.01)
    assert (s.sermaye["maruziyet"] <= 1.0 + 1e-9).all()  # kaldıraç yok: nakit hiç eksiye düşmez


def gunlukten_4s(kapanislar, bas=1_640_995_200_000):
    """Her gün için 6 özdeş 4 saatlik mum."""
    satir = []
    for g, c in enumerate(kapanislar):
        for j in range(6):
            z = bas + g * GUN + j * SURE_MS
            satir.append((z, c, c, c, c, 1.0))
    return pd.DataFrame(satir, columns=["zaman", "acilis", "yuksek", "dusuk", "kapanis", "hacim"])


def test_aday3_kirilim_kurallari():
    a = ayarlar(strateji="aday3")
    yukselen = list(1000 * 1.001 ** np.arange(500))  # sakin, sürekli yükseliş
    d4 = gunlukten_4s(yukselen + [500.0])             # son gün sert çöküş
    dg = gunluge_cevir(d4)
    st = Aday3(a)
    st.hazirla(d4, dg)
    assert st.sayi[499] == 9 and st.hedef[499] == 1.0   # dokuz sinyal açık, oynaklık düşük → tam kademe
    assert st.stop[499] < yukselen[499]
    assert st.sayi[500] == 0 and st.hedef[500] == 0.0   # çöküşte hepsi kapanır


def test_aday3_kademe_yuvarlama():
    a3, a2 = Aday3(ayarlar(aday3_kademe=3)), Aday3(ayarlar(aday3_kademe=2))
    assert a3.yuvarla(0.5) == pytest.approx(1 / 3)   # eşitlikte küçük kademe
    assert a3.yuvarla(0.6) == pytest.approx(2 / 3)
    assert a3.yuvarla(0.1) == 0.0
    assert a2.yuvarla(0.5) == 0.5 and a2.yuvarla(0.2) == 0.0


def test_aday2a_sadece_haftalik_karar(veri):
    s = calistir(veri, ayarlar(strateji="aday2a"))
    t = pd.to_datetime(s.islemler.zaman, unit="ms", utc=True)
    # Pazartesi günlük mumu kapanınca karar, salı 00:00 UTC açılışında işlem
    assert ((t.dt.day_of_week == 1) & (t.dt.hour == 0)).all()


def test_aday2b_stop_sonrasi_haftayi_bekler(veri):
    s = calistir(veri, ayarlar(strateji="aday2b"))
    isl = s.islemler.reset_index(drop=True)
    stoplar = isl.index[isl.neden == "stop"]
    assert len(stoplar) > 0
    for i in stoplar:
        sonraki = isl[(isl.index > i) & (isl.yon == "AL")]
        if len(sonraki):
            stop_t = pd.to_datetime(isl.zaman[i], unit="ms", utc=True)
            al_t = pd.to_datetime(sonraki.zaman.iloc[0], unit="ms", utc=True)
            assert al_t.weekday() == 1 and al_t > stop_t


def test_aday1_filtre_kapaliyken_girmez(veri):
    a = ayarlar(strateji="aday1a")
    st = olustur("aday1a", a)
    s = calistir(veri, a, st)
    d4 = veri.sort_values("zaman").reset_index(drop=True)
    dg = gunluge_cevir(d4)
    igm = gunluk_indeks(d4.zaman.to_numpy(), SURE_MS, dg.zaman.to_numpy())
    zaman_idx = {z: i for i, z in enumerate(d4.zaman)}
    alislar = s.islemler[s.islemler.yon == "AL"]
    assert len(alislar) > 0
    for z in alislar.zaman:
        karar_mumu = zaman_idx[z - SURE_MS]
        assert st.rejim[igm[karar_mumu]]


def test_maliyet_stresi_sonucu_kotulestirir(veri):
    a = ayarlar(strateji="aday0")
    s1, s3 = calistir(veri, a), calistir(veri, a, maliyet_carpani=3.0)
    assert s3.ozet["toplam_komisyon"] > s1.ozet["toplam_komisyon"]
    assert s3.ozet["son_sermaye"] < s1.ozet["son_sermaye"]
