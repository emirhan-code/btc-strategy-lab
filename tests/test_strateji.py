import pandas as pd
import pytest
from yardimci import ayarlar, uret

from kripto import strateji
from kripto.strateji import AL, BEKLE, SAT


def test_miktar_risk_kadar_kaybettirir():
    a = ayarlar()
    m = strateji.miktar_hesapla(1000, 60000, 58000, a)
    assert m * (60000 - 58000) == pytest.approx(1000 * a.risk_orani)


def test_miktar_ust_siniri_asmaz():
    a = ayarlar()
    m = strateji.miktar_hesapla(1000, 60000, 59990, a)  # çok yakın stop → dev miktar çıkardı
    assert m * 60000 <= 1000 * a.max_pozisyon_orani + 1e-9


def test_gecersiz_stopta_miktar_sifir():
    a = ayarlar()
    assert strateji.miktar_hesapla(1000, 60000, 61000, a) == 0


def test_stop_asla_asagi_inmez():
    a = ayarlar()
    assert strateji.stop_guncelle(58000, 57000, 500, a) == 58000
    assert strateji.stop_guncelle(58000, 62000, 500, a) == 62000 - a.atr_carpani * 500


def test_trend_baslangici():
    a = ayarlar()
    df = strateji.hazirla(uret(800), a)
    for i in range(1, len(df)):
        if df.trend.iloc[i] != df.trend.iloc[i - 1]:
            assert df.trend_bas.iloc[i] == df.zaman.iloc[i]
        else:
            assert df.trend_bas.iloc[i] == df.trend_bas.iloc[i - 1]


def test_karar_kurallari():
    son = pd.Series({"trend": True, "trend_bas": 1000})
    assert strateji.karar(son, False, None)[0] == AL
    assert strateji.karar(son, False, 999)[0] == AL      # önceki trendde çıkılmış
    assert strateji.karar(son, False, 1000)[0] == BEKLE  # bu trendde stop'a takılmış
    assert strateji.karar(son, True, None)[0] == BEKLE
    bitti = pd.Series({"trend": False, "trend_bas": 2000})
    assert strateji.karar(bitti, True, None)[0] == SAT
    assert strateji.karar(bitti, False, None)[0] == BEKLE


def test_gecmis_test_hesabi_tutarli():
    from kripto.gecmis_test import calistir

    a = ayarlar()
    s = calistir(uret(2500), a)
    o = s.ozet
    assert o["islem_sayisi"] > 5
    # Kapanan işlemlerin kârı + açık pozisyonun değeri = son sermaye
    if not o["sonda_acik_pozisyon"]:
        assert a.baslangic_sermaye + s.islemler["kar"].sum() == pytest.approx(o["son_sermaye"], abs=0.01)
    # Stop'la çıkılan işlemler ani düşüşler hariç ~%1'den fazla kaybettirmemeli
    stoplar = s.islemler[s.islemler["neden"] == "stop"]
    assert (stoplar["kar"] > -a.baslangic_sermaye * a.risk_orani * 2.5).all()


def test_islem_sermayesi():
    assert strateji.islem_sermayesi(1500, ayarlar(sermaye_modu="bilesik")) == 1500
    assert strateji.islem_sermayesi(1500, ayarlar(sermaye_modu="sabit")) == 1000
    assert strateji.islem_sermayesi(800, ayarlar(sermaye_modu="sabit")) == 800  # zararda küçülür


def test_gun_basi_sermayesi_dunun_son_kaydi():
    from kripto.kayit import GUN_MS, Kayit

    k = Kayit(":memory:")
    bugun = 100 * GUN_MS
    k.sermaye_yaz(bugun - 3_600_000, 1000, 1)   # dün gece
    k.sermaye_yaz(bugun + 3_600_000, 950, 1)    # bugünkü ilk çalıştırmada stop'tan zarar
    assert k.gun_basi_sermayesi(bugun + 7_200_000) == 1000


def test_kucuk_butcede_gecmis_test_alimlari_atlar():
    from kripto.gecmis_test import calistir

    a = ayarlar(baslangic_sermaye=20.0)
    s = calistir(uret(2500, baslangic_fiyat=80000), a)
    assert s.ozet["kucuk_butce_atlanan"] > 0
