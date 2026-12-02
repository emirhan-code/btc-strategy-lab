"""Botu sahte veriyle, saat saat ilerleterek çalıştırır."""
import numpy as np
import pytest
from yardimci import SURE_MS, SahteBinance, ayarlar, uret

from bot import Bot
from kripto import strateji
from kripto.borsa import BinanceBorsa, SanalBorsa
from kripto.gecmis_test import calistir as gecmis_test
from kripto.kayit import Kayit
from kripto.risk import RiskBekcisi
from kripto.veri import CsvVeri

DAKIKA = 60_000


def sanal_kurulum(tmp_path, df, **ayar):
    a = ayarlar(**ayar)
    bas = int(df.zaman.iloc[strateji.isinma_mum_sayisi(a) + 60]) + DAKIKA
    veri = CsvVeri(df, "4h", bas)
    kayit = Kayit(":memory:")
    bot = Bot(a, veri, SanalBorsa(a, veri), kayit, RiskBekcisi(a, kayit, tmp_path / "DURDUR"))
    return a, veri, kayit, bot, bas


def test_sanal_mod_uzun_simulasyon(tmp_path):
    """Bilgisayar rastgele kapalıyken bile hesaplar tutarlı kalmalı."""
    df = uret(2200, tohum=3)
    a, veri, kayit, bot, bas = sanal_kurulum(tmp_path, df)
    rng = np.random.default_rng(1)
    onceki_stop = None
    for i in range(1500):
        veri.ilerlet(bas + i * SURE_MS)
        if rng.random() < 0.35:  # bilgisayar kapalı/uykuda, bu tur kaçtı
            continue
        bot.calistir()
        poz = kayit.pozisyon()
        if poz and onceki_stop is not None and poz.acilis_zamani == onceki_stop[0]:
            assert poz.stop >= onceki_stop[1] - 1e-9, "stop aşağı inmemeli"
        onceki_stop = (poz.acilis_zamani, poz.stop) if poz else None

    islemler = kayit.db.execute("SELECT yon, kar FROM islemler ORDER BY id").fetchall()
    yonler = [y for y, _ in islemler]
    assert len(yonler) > 10
    assert all(yonler[i] != yonler[i + 1] for i in range(len(yonler) - 1)), "AL/SAT sırayla gelmeli"
    toplam_kar = sum(k for _, k in islemler if k is not None)
    assert kayit.gerceklesen_sermaye(a.baslangic_sermaye) == pytest.approx(a.baslangic_sermaye + toplam_kar)
    nedenler = {r[0] for r in kayit.db.execute("SELECT neden FROM islemler WHERE yon='SAT'")}
    assert "stop" in nedenler


def test_hic_kacirmayan_bot_gecmis_testle_yakin_sonuc_verir(tmp_path):
    df = uret(1800, tohum=5)
    a, veri, kayit, bot, bas = sanal_kurulum(tmp_path, df)
    adim = len(df) - (strateji.isinma_mum_sayisi(a) + 62)
    for i in range(adim):
        veri.ilerlet(bas + i * SURE_MS)
        bot.calistir()
    bot_sonuc = kayit.db.execute("SELECT sermaye FROM sermaye ORDER BY zaman DESC LIMIT 1").fetchone()[0]

    # Aynı dönem için geçmiş test (bot'un ilk kararı verdiği mumdan başlayarak)
    ilk = int(df.zaman.iloc[strateji.isinma_mum_sayisi(a) + 59])
    bt = gecmis_test(df[df.zaman >= ilk - strateji.isinma_mum_sayisi(a) * SURE_MS], a)
    assert bot_sonuc == pytest.approx(bt.ozet["son_sermaye"], rel=0.01)


def test_durdur_dosyasi_yeni_islemi_engeller(tmp_path):
    df = uret(1500, tohum=3)
    a, veri, kayit, bot, bas = sanal_kurulum(tmp_path, df)
    (tmp_path / "DURDUR").write_text("")
    kararlar = []
    for i in range(400):
        veri.ilerlet(bas + i * SURE_MS)
        kararlar.append(bot.calistir())
    assert "AL" not in kararlar
    assert "ENGEL" in kararlar


def test_hepsini_kapat(tmp_path):
    df = uret(1500, tohum=3)
    a, veri, kayit, bot, bas = sanal_kurulum(tmp_path, df)
    i = 0
    while kayit.pozisyon() is None:
        veri.ilerlet(bas + i * SURE_MS)
        bot.calistir()
        i += 1
    bot.calistir(hepsini_kapat=True)
    assert kayit.pozisyon() is None
    assert kayit.db.execute("SELECT neden FROM islemler ORDER BY id DESC").fetchone()[0] == "elle"


# ----------------------------------------------------------------- Binance (sahte borsa ile)
def binance_kurulum(tmp_path, df, **sahte):
    a = ayarlar(mod="testnet")
    bas = int(df.zaman.iloc[strateji.isinma_mum_sayisi(a) + 60]) + DAKIKA
    veri = CsvVeri(df, "4h", bas)
    ex = SahteBinance(**sahte)
    borsa = BinanceBorsa(a, istemci=ex)
    kayit = Kayit(":memory:")
    bot = Bot(a, veri, borsa, kayit, RiskBekcisi(a, kayit, tmp_path / "DURDUR"))
    return a, veri, ex, kayit, bot, bas


def ilk_alisa_kadar(veri, ex, kayit, bot, bas):
    for i in range(1000):
        veri.ilerlet(bas + i * SURE_MS)
        ex.saat = veri.simdi_ms()
        ex.fiyati_ayarla(veri.fiyat())
        bot.calistir()
        if kayit.pozisyon():
            return i
    raise AssertionError("hiç alış olmadı")


def test_binance_alis_borsada_stop_koyar_ve_stop_calisinca_kapanir(tmp_path):
    df = uret(1500, tohum=3)
    a, veri, ex, kayit, bot, bas = binance_kurulum(tmp_path, df)
    i = ilk_alisa_kadar(veri, ex, kayit, bot, bas)
    poz = kayit.pozisyon()
    stoplar = ex.acik_stoplar()
    assert len(stoplar) == 1
    assert stoplar[0]["amount"] == pytest.approx(poz.miktar)
    assert stoplar[0]["stopPrice"] == pytest.approx(poz.stop, abs=0.01)
    assert stoplar[0]["price"] < stoplar[0]["stopPrice"]

    # Bilgisayar kapalıyken fiyat çöküyor: stop borsada çalışır
    ex.saat = veri.simdi_ms() + 3600_000
    ex.fiyati_ayarla(poz.stop * 0.997)
    veri.ilerlet(bas + (i + 1) * SURE_MS)
    bot.calistir()
    assert kayit.pozisyon() is None
    neden, kar, zaman = kayit.db.execute("SELECT neden, kar, zaman FROM islemler ORDER BY id DESC").fetchone()
    assert neden == "stop"
    assert zaman == ex.saat  # emrin konduğu an değil, dolduğu an
    assert -a.baslangic_sermaye * a.risk_orani * 2 < kar < 0


def test_ag_hatasinda_cift_alim_yapmaz(tmp_path):
    df = uret(1500, tohum=3)
    a, veri, ex, kayit, bot, bas = binance_kurulum(tmp_path, df)
    # Alış emrinin cevabı ağ hatasıyla kaybolsun (emir yine de borsaya ulaşmış olsun)
    orijinal = ex.create_order

    def bozuk(*args, **kw):
        if args[1] == "market" and args[2] == "buy":
            ex.sonraki_emirde_ag_hatasi = True
        return orijinal(*args, **kw)

    ex.create_order = bozuk
    ilk_alisa_kadar(veri, ex, kayit, bot, bas)
    alislar = [o for o in ex.emirler.values() if o["type"] == "market" and o["side"] == "buy"]
    assert len(alislar) == 1
    assert len(ex.acik_stoplar()) == 1


def test_iptal_edilen_stop_yeniden_konur(tmp_path):
    df = uret(1500, tohum=3)
    a, veri, ex, kayit, bot, bas = binance_kurulum(tmp_path, df)
    i = ilk_alisa_kadar(veri, ex, kayit, bot, bas)
    ex.cancel_order(ex.acik_stoplar()[0]["id"], a.sembol)  # örn. elle iptal edildi
    assert ex.acik_stoplar() == []
    veri.ilerlet(bas + (i + 1) * SURE_MS)
    ex.fiyati_ayarla(veri.fiyat())
    bot.calistir()
    if kayit.pozisyon():  # trend bitmediyse pozisyon stop'uyla devam etmeli
        assert len(ex.acik_stoplar()) == 1


def test_testnet_sifirlaninca_pozisyon_kayittan_dusulur(tmp_path):
    df = uret(1500, tohum=3)
    a, veri, ex, kayit, bot, bas = binance_kurulum(tmp_path, df, btc=0.0)
    i = ilk_alisa_kadar(veri, ex, kayit, bot, bas)
    # Testnet sıfırlandı: emirler ve bakiyeler silindi
    ex.emirler.clear()
    ex.bakiye["BTC"] = {"free": 0.0, "used": 0.0}
    veri.ilerlet(bas + (i + 1) * SURE_MS)
    ex.fiyati_ayarla(veri.fiyat())
    bot.calistir()
    assert kayit.pozisyon() is None
    assert kayit.db.execute("SELECT neden FROM islemler ORDER BY id DESC").fetchone()[0] == "kayip"


def test_ani_dususte_dolmayan_stop_piyasadan_satilir(tmp_path):
    df = uret(1500, tohum=3)
    a, veri, ex, kayit, bot, bas = binance_kurulum(tmp_path, df)
    i = ilk_alisa_kadar(veri, ex, kayit, bot, bas)
    poz = kayit.pozisyon()
    ex.fiyati_ayarla(poz.stop * 0.95)  # limitin altına sert düşüş: stop emri dolmaz
    assert len(ex.acik_stoplar()) == 1
    veri.ilerlet(bas + (i + 1) * SURE_MS)
    bot.calistir()
    assert kayit.pozisyon() is None
    assert ex.acik_stoplar() == []
    assert kayit.db.execute("SELECT neden FROM islemler ORDER BY id DESC").fetchone()[0] == "stop_gecildi"


# ----------------------------------------------------------------- sermaye modu ve küçük bütçe
def ilk_alis_tutari(tmp_path, mod):
    df = uret(1500, tohum=3)
    a, veri, kayit, bot, bas = sanal_kurulum(tmp_path, df, sermaye_modu=mod)
    with kayit.db:  # daha önce 500 USDT kâr edilmiş gibi
        kayit.db.execute("INSERT INTO islemler (zaman, yon, neden, kar) VALUES (0, 'SAT', 'test', 500)")
    for i in range(1000):
        veri.ilerlet(bas + i * SURE_MS)
        bot.calistir()
        if kayit.pozisyon():
            return kayit.db.execute("SELECT tutar FROM islemler WHERE yon='AL'").fetchone()[0]
    raise AssertionError("hiç alış olmadı")


def test_bilesik_modda_kar_islemlere_katilir_sabit_modda_katilmaz(tmp_path):
    bilesik = ilk_alis_tutari(tmp_path, "bilesik")
    sabit = ilk_alis_tutari(tmp_path, "sabit")
    assert bilesik / sabit == pytest.approx(1500 / 1000, rel=0.02)


def kucuk_butce_kontrol(kayit, a):
    poz = kayit.pozisyon()
    if poz:
        assert poz.miktar * poz.stop * (1 - a.stop_limit_payi) >= a.asgari_tutar
    toz = float(kayit.durum_oku("toz", 0))
    assert 0 <= toz < a.miktar_adimi


def test_kucuk_butce_sanal(tmp_path):
    """~1000 TL ≈ 20 USDT, BTC ~80 bin dolar: borsa alt sınırına takılan alımlar atlanmalı."""
    df = uret(2000, tohum=3, baslangic_fiyat=80000)
    a, veri, kayit, bot, bas = sanal_kurulum(tmp_path, df, baslangic_sermaye=20.0)
    kararlar = []
    for i in range(1500):
        veri.ilerlet(bas + i * SURE_MS)
        kararlar.append(bot.calistir())
        kucuk_butce_kontrol(kayit, a)
    aciklamalar = [r[0] for r in kayit.db.execute("SELECT aciklama FROM kararlar WHERE karar='ENGEL'")]
    assert any("Bütçe küçük" in x for x in aciklamalar)
    nedenler = {r[0] for r in kayit.db.execute("SELECT neden FROM islemler WHERE yon='SAT'")}
    assert not nedenler & {"kayip", "satilamadi", "stop_konamadi"}


def test_kucuk_butce_binance_alt_sinira_takilmaz(tmp_path):
    df = uret(2000, tohum=3, baslangic_fiyat=80000)
    a = ayarlar(mod="testnet", baslangic_sermaye=25.0)  # alt sınıra çok yakın
    bas = int(df.zaman.iloc[strateji.isinma_mum_sayisi(a) + 60]) + DAKIKA
    veri = CsvVeri(df, "4h", bas)
    ex = SahteBinance(fiyat=80000)
    kayit = Kayit(":memory:")
    bot = Bot(a, veri, BinanceBorsa(a, istemci=ex), kayit,
              RiskBekcisi(a, kayit, tmp_path / "DURDUR"))
    kararlar = []
    for i in range(1200):
        veri.ilerlet(bas + i * SURE_MS)
        ex.saat = veri.simdi_ms()
        ex.fiyati_ayarla(veri.fiyat())
        kararlar.append(bot.calistir())
        assert kararlar[-1] != "AL+SAT"
        if kayit.pozisyon():
            assert len(ex.acik_stoplar()) == 1
    assert "AL" in kararlar and "ENGEL" in kararlar
    kucuk_butce_kontrol(kayit, a)


def test_uzun_sure_kapali_kalinca_ilk_stop_mumu_bulunur(tmp_path):
    df = uret(2400, tohum=3)
    a, veri, kayit, bot, bas = sanal_kurulum(tmp_path, df)
    i = 0
    while kayit.pozisyon() is None:
        veri.ilerlet(bas + i * SURE_MS)
        bot.calistir()
        i += 1
    poz = kayit.pozisyon()
    son_islenen = int(kayit.durum_oku("son_islenen_mum"))
    sonra = df[df.zaman > son_islenen]
    beklenen = int(sonra[sonra.dusuk <= poz.stop].zaman.iloc[0])
    veri.ilerlet(bas + (i + 400) * SURE_MS)  # ~67 gün kapalı
    bot.calistir()
    zaman, neden = kayit.db.execute(
        "SELECT zaman, neden FROM islemler WHERE yon='SAT' ORDER BY id LIMIT 1").fetchone()
    assert (zaman, neden) == (beklenen, "stop")


# ----------------------------------------------------------------- tüm adaylar: canlı bot = geçmiş test
from kripto.stratejiler import STRATEJILER  # noqa: E402


@pytest.fixture(scope="module")
def ortak_veri():
    return uret(3500, tohum=5)


@pytest.mark.parametrize("ad", list(STRATEJILER))
def test_bot_ve_gecmis_test_ayni_islemleri_yapar(tmp_path, ortak_veri, ad):
    """Hiç tur kaçırmayan sanal bot, geçmiş test motoruyla aynı işlemleri aynı kârla yapmalı."""
    a = ayarlar(strateji=ad, gunluk_zarar_limiti=1.0, max_dusus_limiti=1.0)  # bekçi kapalı: sadece strateji
    ilk = int(gecmis_test(ortak_veri, a).sermaye.zaman.iloc[0]) + SURE_MS
    son = min(ilk + 450 * SURE_MS, int(ortak_veri.zaman.iloc[-1]))
    veri = CsvVeri(ortak_veri, "4h", ilk + DAKIKA)
    kayit = Kayit(":memory:")
    bot = Bot(a, veri, SanalBorsa(a, veri), kayit, RiskBekcisi(a, kayit, tmp_path / "DURDUR"))
    z = ilk
    while z <= son:
        veri.ilerlet(z + DAKIKA)
        bot.calistir()
        z += SURE_MS
    bt = gecmis_test(ortak_veri[ortak_veri.zaman <= son], a)
    canli = kayit.db.execute("SELECT kar FROM islemler WHERE yon='SAT' ORDER BY id").fetchall()
    motor = bt.islemler[(bt.islemler.yon == "SAT") & (bt.islemler.zaman <= son)]["kar"].tolist()
    assert [round(k, 6) for (k,) in canli] == [round(k, 6) for k in motor]
    al_canli = kayit.db.execute("SELECT COUNT(*) FROM islemler WHERE yon='AL'").fetchone()[0]
    assert al_canli == int(((bt.islemler.yon == "AL") & (bt.islemler.zaman <= son)).sum())
    assert al_canli > 0


@pytest.mark.parametrize("ad,stop_beklenir", [("aday3", True), ("aday2a", False), ("aday2b", True)])
def test_binance_kademeli_ve_stopsuz_stratejiler(tmp_path, ortak_veri, ad, stop_beklenir):
    a = ayarlar(mod="testnet", strateji=ad, baslangic_sermaye=50.0, max_dusus_limiti=1.0)
    ilk = int(gecmis_test(ortak_veri, a).sermaye.zaman.iloc[0]) + SURE_MS
    veri = CsvVeri(ortak_veri, "4h", ilk + DAKIKA)
    ex = SahteBinance(fiyat=float(ortak_veri.acilis.iloc[0]))
    kayit = Kayit(":memory:")
    bot = Bot(a, veri, BinanceBorsa(a, istemci=ex), kayit, RiskBekcisi(a, kayit, tmp_path / "DURDUR"))
    kararlar = []
    for i in range(500):
        veri.ilerlet(ilk + i * SURE_MS + DAKIKA)
        ex.saat = veri.simdi_ms()
        ex.fiyati_ayarla(veri.fiyat())
        kararlar.append(bot.calistir())
        poz = kayit.pozisyon()
        stoplar = ex.acik_stoplar()
        if poz and stop_beklenir:
            assert len(stoplar) == 1 and stoplar[0]["amount"] == pytest.approx(poz.miktar)
        else:
            assert stoplar == []
    assert "AL" in kararlar
    assert "AL+SAT" not in kararlar and "ENGEL" not in kararlar


def test_kismi_pozisyon_muhasebesi():
    from kripto.borsa import Dolum

    k = Kayit(":memory:")
    k.pozisyon_artir(Dolum(100, 1.0, 1.0, 100.0, 0.1, 1), 1.0, 90, "s1")
    k.pozisyon_artir(Dolum(200, 1.0, 1.0, 200.0, 0.2, 2), 1.0, 180, "s2")
    poz = k.pozisyon()
    assert poz.miktar == 2.0 and poz.giris_maliyeti == 300.0 and poz.giris_fiyati == 150.0
    kar1 = k.pozisyon_azalt(Dolum(250, 1.0, 1.0, 250.0, 0.25, 3), "azaltma", 3)
    assert kar1 == pytest.approx(250 - 150)
    kar2 = k.pozisyon_kapat(Dolum(120, 1.0, 1.0, 120.0, 0.12, 4), "sinyal", 4)
    assert kar2 == pytest.approx(120 - 150)
    assert k.pozisyon() is None
    assert k.gerceklesen_sermaye(1000) == pytest.approx(1000 + 100 - 30)
    assert float(k.durum_oku("hedef")) == 0.0
