#!/usr/bin/env python3
"""Kripto bot: tek seferlik çalışır ve çıkar.

Her çalıştırmada:
  1. Son 4 saatlik (ve gerekiyorsa günlük) mumları çeker; bilgisayar kapalıyken kaçanlar dahil.
  2. Açık pozisyonun stop'u bu arada çalıştı mı, bakar.
  3. Seçili strateji (config.toml → strateji) son kapanmış muma göre hedef pay ve stop belirler.
  4. Hedef değiştiyse alır / satar / azaltır; alıştan önce risk bekçisine sorar.
  5. Her şeyi veri/<mod>.db dosyasına, özetini gunluk/bot.log dosyasına yazar.

systemd timer bunu 4 saatte bir çalıştırır. Elle de çalıştırabilirsin:
    .venv/bin/python bot.py              # normal çalıştırma
    .venv/bin/python bot.py --durum      # sadece özet
    .venv/bin/python bot.py --hepsini-kapat
"""
from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler

import ccxt
import pandas as pd

from kripto.ayarlar import PROJE, yukle
from kripto.borsa import KAYIP, Dolum, SanalBorsa
from kripto.gecmis_test import hedef_degisti
from kripto.kayit import Kayit
from kripto.risk import RiskBekcisi
from kripto.strateji import islem_sermayesi
from kripto.stratejiler import Baglam, Karar, olustur

log = logging.getLogger("bot")
GUVENLIK_PAYI = 0.999  # stop, anlık fiyatın en az %0.1 altında olmalı


def mum_basi(zaman_ms: int, sure_ms: int) -> int:
    return zaman_ms - zaman_ms % sure_ms


def tarih(ms: int) -> str:
    return pd.to_datetime(ms, unit="ms", utc=True).tz_convert("Europe/Istanbul").strftime("%d.%m %H:%M")


class Bot:
    def __init__(self, a, veri, borsa, kayit: Kayit, bekci: RiskBekcisi, strateji=None):
        self.a, self.veri, self.borsa, self.kayit, self.bekci = a, veri, borsa, kayit, bekci
        self.strat = strateji or olustur(a.strateji, a)

    # ------------------------------------------------------------------ ana akış
    def calistir(self, hepsini_kapat: bool = False) -> str:
        a, st = self.a, self.strat
        simdi = self.veri.simdi_ms()
        sure = self.veri.sure_ms
        son_islenen = int(self.kayit.durum_oku("son_islenen_mum", 0))
        poz = self.kayit.pozisyon()

        # Veri: uzun süre kapalı kaldıysa stop kontrolü için o günden bu yana tüm mumlar gerekir.
        adet = self._isinma_4s()
        if son_islenen and poz is not None:
            adet = max(adet, int((simdi - son_islenen) // sure) + 3)
        mumlar = self.veri.mumlar(min(adet, 999))
        if son_islenen and poz is not None and mumlar["zaman"].min() > son_islenen + sure:
            log.warning("Bot çok uzun süre çalışmamış; bazı eski mumlar stop için kontrol edilemedi.")
        kapali = mumlar[mumlar["kapandi"]].drop(columns="kapandi").reset_index(drop=True)
        gunluk = kapali.iloc[0:0]
        if st.gunluk_isinma:
            g = self.veri.mumlar(min(st.gunluk_adet, 999), "1d")
            gunluk = g[g["kapandi"]].drop(columns="kapandi").reset_index(drop=True)
            if len(gunluk) < st.gunluk_isinma + 1:
                raise RuntimeError(f"Yeterli günlük mum yok ({len(gunluk)}/{st.gunluk_isinma + 1})")
        anahtar = f"strateji_durumu_{st.ad}"
        st.durum = json.loads(self.kayit.durum_oku(anahtar) or "{}")
        st.hazirla(kapali, gunluk)
        self.kayit.durum_yaz(anahtar, json.dumps(st.durum_yeni))
        if len(kapali) < st.isinma_4s:
            raise RuntimeError(f"Yeterli 4 saatlik mum yok ({len(kapali)}/{st.isinma_4s})")
        son = kapali.iloc[-1]
        fiyat = self.borsa.fiyat()

        # 1) Bot kapalıyken stop çalıştı mı?
        if poz is not None and poz.stop > 0:
            sonuc = self.borsa.stop_kontrol(poz, mumlar[mumlar["zaman"] > son_islenen])
            if sonuc == KAYIP:
                poz = self._stopu_onar(poz, fiyat, simdi)
            elif sonuc is not None:
                kar = self.kayit.pozisyon_kapat(sonuc, "stop", mum_basi(sonuc.zaman, sure))
                log.info("STOP çalışmış (%s): %.5f %s @ %.2f, kâr/zarar %+.2f %s",
                         tarih(sonuc.zaman), sonuc.miktar, a.taban, sonuc.fiyat, kar, a.karsit)
                poz = None
        # Stop tetiklendi ama ani düşüşte limit emri dolmadıysa: piyasa fiyatından sat.
        if poz is not None and poz.stop > 0 and fiyat < poz.stop:
            log.warning("Fiyat (%.2f) stop'un (%.2f) altında ve stop dolmamış, piyasadan satılıyor.",
                        fiyat, poz.stop)
            self._kapat(poz, "stop_gecildi", mum_basi(simdi, sure), fiyat, simdi)
            poz = None
        self.kayit.durum_yaz("son_islenen_mum", int(son.zaman))

        # 2) Karar
        son_cikis = self.kayit.durum_oku("son_cikis_mumu")
        b = Baglam(len(kapali) - 1, len(gunluk) - 1, poz is not None,
                   poz.stop if poz else 0.0, int(son_cikis) if son_cikis else None)
        karar = Karar(0.0, None, "Elle kapatma (--hepsini-kapat)") if hepsini_kapat else st.karar(b)

        # 3) Uygula
        eylem, neden = self._uygula(karar, fiyat, simdi, int(son.zaman), elle=hepsini_kapat)

        # 4) Kayıt
        self.kayit.karar_yaz(simdi, int(son.zaman), float(son.kapanis), eylem, neden,
                             st.ad, karar.hedef_pay)
        sermaye = self._sermaye(fiyat)
        self.kayit.sermaye_yaz(simdi, sermaye, fiyat)
        log.info("[%s/%s] %s kapanışı %.2f | %s: %s | Sermaye %.2f %s",
                 a.mod, st.ad, tarih(int(son.zaman) + sure), son.kapanis,
                 eylem, neden, sermaye, a.karsit)
        return eylem

    def _isinma_4s(self) -> int:
        # Tek istekte çekilebilen en fazla 4s mum (~166 gün); ortalamalar için fazlasıyla yeterli.
        return 999

    # ------------------------------------------------------------------ uygulama
    def _uygula(self, karar: Karar, fiyat: float, simdi: int, mum: int, elle: bool = False):
        poz = self.kayit.pozisyon()
        son_hedef = float(self.kayit.durum_oku("hedef", 0) or 0)
        eylem, neden, hedef = "BEKLE", karar.neden, karar.hedef_pay
        islem_oldu = False

        if hedef is not None and hedef_degisti(hedef, son_hedef, poz is not None):
            if hedef <= 0:
                if poz:
                    self._kapat(poz, "elle" if elle else "sinyal", mum, fiyat, simdi)
                    eylem = "SAT"
                self.kayit.durum_yaz("hedef", 0)
            else:
                mevcut = poz.miktar * fiyat if poz else 0.0
                fark = hedef * islem_sermayesi(self._sermaye(fiyat), self.a) - mevcut
                asgari = self.borsa.asgari_tutar()
                if fark >= asgari:
                    eylem, neden = self._artir(poz, fark, karar, fiyat, simdi, mum)
                    islem_oldu = eylem in ("AL", "AL+SAT")
                elif fark <= -asgari and poz:
                    eylem, ek = self._azalt(poz, -fark, hedef, fiyat, simdi, mum)
                    neden += ek
                    islem_oldu = eylem == "AZALT"
                else:
                    self.kayit.durum_yaz("hedef", hedef)

        poz = self.kayit.pozisyon()
        if poz is not None and not islem_oldu and karar.stop is not None and karar.stop > 0:
            neden += self._stopu_guncelle(poz, karar.stop, fiyat, simdi, mum)
        return eylem, neden

    def _artir(self, poz, fark: float, karar: Karar, fiyat: float, simdi: int, mum: int):
        a = self.a
        izin, sebep = self.bekci.giris_izni(self._sermaye(fiyat), simdi)
        if not izin:
            log.warning("Risk bekçisi engelledi: %s", sebep)
            return "ENGEL", sebep
        miktar = min(fark, self.borsa.serbest_karsit() * 0.98) / fiyat
        miktar = self.borsa.miktar_yuvarla(miktar)

        # Borsanın en küçük işlem tutarı hem alışa hem de stop emrine uygulanır.
        toz = self._toz()
        tahmini = self.borsa.miktar_yuvarla(miktar * (1 - a.komisyon) + toz)
        toplam = (poz.miktar if poz else 0.0) + tahmini
        if poz is None and karar.stop_mesafe:
            stop = fiyat - karar.stop_mesafe
        else:
            stop = karar.stop or (poz.stop if poz and poz.stop > 0 else None)
        if stop is not None and not 0 < stop < fiyat * GUVENLIK_PAYI:
            return "ENGEL", "Stop mesafesi geçersiz"
        asgari = self.borsa.asgari_tutar()
        alt = stop * (1 - a.stop_limit_payi) if stop else fiyat
        if miktar * fiyat < asgari or toplam * alt < asgari * 1.02:
            return "ENGEL", (f"Bütçe küçük: işlem {miktar * fiyat:.2f}, stop emri {toplam * alt:.2f} "
                             f"{a.karsit} olurdu; borsanın alt sınırı {asgari:.2f} {a.karsit}")

        dolum = self.borsa.piyasa_al(miktar, simdi)
        # Komisyon düşülünce miktar borsa adımına tam oturmaz; artan kırıntı (toz) sonraki alışa eklenir.
        net = dolum.net_miktar + toz
        elde = self.borsa.miktar_yuvarla(net)
        self.kayit.durum_yaz("toz", max(0.0, net - elde))
        if poz is None:
            stop = dolum.fiyat - karar.stop_mesafe if karar.stop_mesafe else karar.stop
        else:
            self.borsa.stop_iptal(poz.stop_id)  # eskisini kaldır, toplam miktar için yenisi konacak
        yeni_miktar = (poz.miktar if poz else 0.0) + elde
        stop_id = self._stop_koy(yeni_miktar, stop) if stop else None
        self.kayit.pozisyon_artir(dolum, elde, stop or 0.0, stop_id, beklenen=fiyat)
        self.kayit.durum_yaz("hedef", karar.hedef_pay)
        log.info("ALINDI: %.5f %s @ %.2f (%.2f %s)%s", elde, a.taban, dolum.fiyat, dolum.tutar,
                 a.karsit, f", stop {stop:.2f}" if stop else ", stop yok")
        if stop and stop_id is None:
            log.error("Stop konamadı, güvenlik için pozisyon hemen kapatılıyor.")
            self._kapat(self.kayit.pozisyon(), "stop_konamadi", mum, fiyat, simdi)
            return "AL+SAT", "Alındı ama stop konamadığı için hemen satıldı"
        ek = f", stop {stop:.2f}" if stop else ""
        return "AL", f"{karar.neden} | {elde:.5f} {a.taban} @ {dolum.fiyat:.2f}{ek}"

    def _azalt(self, poz, tutar: float, hedef: float, fiyat: float, simdi: int, mum: int):
        a = self.a
        asgari = self.borsa.asgari_tutar()
        q = self.borsa.miktar_yuvarla(tutar / fiyat)
        kalan = poz.miktar - q
        alt = poz.stop * (1 - a.stop_limit_payi) if poz.stop > 0 else fiyat
        self.kayit.durum_yaz("hedef", hedef)
        if q * fiyat < asgari or kalan * fiyat < 2 * asgari or kalan * alt < asgari * 1.02:
            return "BEKLE", " | Kısmi satış borsa alt sınırına takılıyor, pozisyon olduğu gibi korunuyor"
        self.borsa.stop_iptal(poz.stop_id)
        try:
            dolum = self.borsa.piyasa_sat(q, simdi)
        except ccxt.InvalidOrder as e:
            log.error("Kısmi satış reddedildi: %s", e)
            if poz.stop > 0:
                sid = self._stop_koy(poz.miktar, poz.stop)
                self.kayit.stop_guncelle(poz.stop, sid)
            return "ENGEL", f" | Kısmi satış reddedildi: {e}"
        kar = self.kayit.pozisyon_azalt(dolum, "azaltma", mum, beklenen=fiyat)
        ek = f" | {q:.5f} {a.taban} satıldı, kâr/zarar {kar:+.2f}"
        if poz.stop > 0:
            sid = self._stop_koy(kalan, poz.stop)
            if sid is None:
                self._kapat(self.kayit.pozisyon(), "stop_konamadi", mum, fiyat, simdi)
                return "SAT", ek + ", kalan için stop konamadı, hepsi satıldı"
            self.kayit.stop_guncelle(poz.stop, sid)
        log.info("AZALTILDI: %.5f %s @ %.2f, kâr/zarar %+.2f", q, a.taban, dolum.fiyat, kar)
        return "AZALT", ek

    # ------------------------------------------------------------------ yardımcılar
    def _sermaye(self, fiyat: float) -> float:
        """Gerçekleşen sermaye + açık pozisyonun şu anki (satılsa eline geçecek) değeri."""
        deger = self.kayit.gerceklesen_sermaye(self.a.baslangic_sermaye)
        poz = self.kayit.pozisyon()
        if poz:
            deger += poz.miktar * fiyat * (1 - self.a.komisyon) - poz.giris_maliyeti
        return deger

    def _toz(self) -> float:
        return float(self.kayit.durum_oku("toz", 0) or 0)

    def _stop_koy(self, miktar: float, stop: float) -> str | None:
        for deneme in (1, 2):
            try:
                return self.borsa.stop_koy(miktar, stop)
            except Exception as e:  # noqa: BLE001 - her hatada aynı güvenlik davranışı
                log.error("Stop emri konamadı (%d/2): %s", deneme, e)
                time.sleep(3)
        return None

    def _kapat(self, poz, neden: str, mum_zamani: int, fiyat: float, simdi: int) -> None:
        a = self.a
        self.borsa.stop_iptal(poz.stop_id)
        serbest = self.borsa.serbest_taban()
        if serbest < poz.miktar * 0.5:
            # Hesapta pozisyon yok: stop tam bu sırada çalışmış olabilir.
            sonuc = self.borsa.stop_kontrol(poz, None) if poz.stop_id else None
            if isinstance(sonuc, Dolum):
                kar = self.kayit.pozisyon_kapat(sonuc, "stop", mum_basi(sonuc.zaman, self.veri.sure_ms))
                log.info("Stop az önce çalışmış: kâr/zarar %+.2f %s", kar, a.karsit)
                return
            log.error("Hesapta pozisyon kadar %s yok (testnet sıfırlanmış ya da elle satılmış olabilir). "
                      "Pozisyon kayıttan anlık fiyatla düşülüyor.", a.taban)
            self.kayit.durum_yaz("toz", 0)
            sahte = Dolum(fiyat, poz.miktar, poz.miktar, poz.miktar * fiyat, 0.0, simdi)
            self.kayit.pozisyon_kapat(sahte, "kayip", mum_zamani)
            return
        miktar = self.borsa.miktar_yuvarla(min(poz.miktar, serbest))
        try:
            dolum = self.borsa.piyasa_sat(miktar, simdi)
        except ccxt.InvalidOrder as e:
            # Örn. fiyat çok düştü ve pozisyonun değeri borsanın alt sınırının altında kaldı.
            log.error("Satış reddedildi (%s). %s hesapta küçük bakiye olarak kaldı; Binance'te "
                      "'küçük bakiyeleri dönüştür' ile çevirebilirsin. Kayıttan anlık fiyatla düşülüyor.",
                      e, a.taban)
            sahte = Dolum(fiyat, poz.miktar, poz.miktar, poz.miktar * fiyat * (1 - a.komisyon), 0.0, simdi)
            self.kayit.pozisyon_kapat(sahte, "satilamadi", mum_zamani)
            return
        kar = self.kayit.pozisyon_kapat(dolum, neden, mum_zamani, beklenen=fiyat)
        log.info("SATILDI (%s): %.5f %s @ %.2f, kâr/zarar %+.2f %s",
                 neden, miktar, a.taban, dolum.fiyat, kar, a.karsit)

    def _stopu_onar(self, poz, fiyat: float, simdi: int):
        """Stop emri borsada yoksa yeniden koyar. Konamazsa güvenlik için satar."""
        log.warning("Stop emri borsada bulunamadı ya da iptal edilmiş, yeniden konuyor.")
        mum = mum_basi(simdi, self.veri.sure_ms)
        if poz.stop >= fiyat * GUVENLIK_PAYI:
            log.warning("Fiyat stop seviyesinin altına inmiş, piyasa fiyatından satılıyor.")
            self._kapat(poz, "stop_gecildi", mum, fiyat, simdi)
            return None
        serbest = self.borsa.serbest_taban()
        if serbest < poz.miktar * 0.5:
            self._kapat(poz, "kayip", mum, fiyat, simdi)  # bakiye yok → kayıttan düşer
            return None
        miktar = self.borsa.miktar_yuvarla(min(poz.miktar, serbest))
        sid = self._stop_koy(miktar, poz.stop)
        if sid is None:
            self._kapat(poz, "stop_konamadi", mum, fiyat, simdi)
            return None
        self.kayit.stop_guncelle(poz.stop, sid, miktar)
        return self.kayit.pozisyon()

    def _stopu_guncelle(self, poz, istenen: float, fiyat: float, simdi: int, mum: int) -> str:
        a = self.a
        if poz.stop > 0 and abs(istenen - poz.stop) <= poz.stop * 0.002:
            return ""  # çok küçük değişimde emir yenilemeye değmez
        if istenen >= fiyat * GUVENLIK_PAYI:
            return " | Fiyat stop seviyesine çok yakın, stop bu tur değiştirilmedi"
        if poz.miktar * istenen * (1 - a.stop_limit_payi) < self.borsa.asgari_tutar() * 1.02:
            return " | Yeni stop borsa alt sınırının altında kalıyor, eski stop korunuyor"
        eski = poz.stop
        self.borsa.stop_iptal(poz.stop_id)
        sid = self._stop_koy(poz.miktar, istenen)
        if sid is None:
            if eski > 0:
                sid = self._stop_koy(poz.miktar, eski)
            if sid is None:
                self._kapat(poz, "stop_konamadi", mum, fiyat, simdi)
                return " | Stop konamadı, güvenlik için satıldı"
            self.kayit.stop_guncelle(eski, sid)
            return " | Yeni stop konamadı, eskisi geri kondu"
        self.kayit.stop_guncelle(istenen, sid)
        return f" | Stop {eski:.2f} → {istenen:.2f}" if eski > 0 else f" | Stop {istenen:.2f}"


# ---------------------------------------------------------------------- komut satırı
def gunluk_kur() -> None:
    (PROJE / "gunluk").mkdir(exist_ok=True)
    bicim = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    dosya = RotatingFileHandler(PROJE / "gunluk" / "bot.log", maxBytes=2_000_000,
                                backupCount=3, encoding="utf-8")
    ekran = logging.StreamHandler(sys.stdout)
    for h in (dosya, ekran):
        h.setFormatter(bicim)
    logging.basicConfig(level=logging.INFO, handlers=[dosya, ekran])


def durum_yazdir(a, kayit: Kayit) -> None:
    print(f"Mod: {a.mod}  Strateji: {a.strateji}  Sembol: {a.sembol}")
    print(f"Gerçekleşen sermaye: {kayit.gerceklesen_sermaye(a.baslangic_sermaye):.2f} {a.karsit} "
          f"(başlangıç {a.baslangic_sermaye:.2f})")
    poz = kayit.pozisyon()
    if poz:
        stop = f"stop {poz.stop:.2f}" if poz.stop > 0 else "stop yok"
        print(f"Açık pozisyon: {poz.miktar:.5f} {a.taban} @ {poz.giris_fiyati:.2f}, {stop}, "
              f"açılış {tarih(poz.acilis_zamani)}")
    else:
        print("Açık pozisyon yok")
    son = kayit.db.execute(
        "SELECT zaman, karar, aciklama FROM kararlar ORDER BY id DESC LIMIT 5").fetchall()
    for z, k, ac in reversed(son):
        print(f"  {tarih(z)}  {k:6} {ac}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Kripto bot (tek seferlik çalıştırma)")
    p.add_argument("--ayar", help="ayar dosyası (varsayılan: config.toml)")
    p.add_argument("--durum", action="store_true", help="sadece özet göster")
    p.add_argument("--hepsini-kapat", action="store_true", help="açık pozisyonu sat, stop'u iptal et")
    p.add_argument("--zirveyi-sifirla", action="store_true",
                   help="düşüş limiti dolduysa, inceledikten sonra yeniden başlatmak için")
    args = p.parse_args(argv)

    if os.geteuid() == 0:
        print("Botu sudo/root ile çalıştırma: dosyalar root'a ait olur ve zamanlayıcı çalışamaz.",
              file=sys.stderr)
        return 2
    gunluk_kur()
    try:
        a = yukle(args.ayar)
    except ValueError as e:
        log.error("%s", e)
        return 2

    (PROJE / "veri").mkdir(exist_ok=True)
    with open(PROJE / "veri" / "bot.kilit", "w") as kilit:
        try:
            fcntl.flock(kilit, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.warning("Bot zaten çalışıyor, çıkılıyor.")
            return 0

        kayit = Kayit(a.veritabani)
        if args.durum:
            durum_yazdir(a, kayit)
            return 0
        if args.zirveyi_sifirla:
            kayit.durum_yaz("zirve_sifirlama", int(time.time() * 1000))
            log.info("Sermaye zirvesi sıfırlandı; düşüş bundan sonrasına göre ölçülecek.")
            return 0

        from kripto.veri import BinanceVeri

        if a.mod == "gercek":
            log.warning("GERÇEK PARA MODU AÇIK")
        onceki = kayit.durum_oku("strateji")
        if onceki and onceki != a.strateji and kayit.pozisyon() is not None:
            log.warning("Strateji %s → %s değişti ama açık pozisyon var; yeni strateji bu pozisyonu "
                        "devralıyor. Temiz bir deneme için önce --hepsini-kapat kullan.", onceki, a.strateji)
        kayit.durum_yaz("strateji", a.strateji)
        try:
            veri = BinanceVeri(a.sembol, a.zaman_araligi)  # sinyaller her zaman gerçek piyasa verisinden
            if a.mod == "sanal":
                borsa = SanalBorsa(a, veri)
            else:
                from kripto.borsa import BinanceBorsa
                borsa = BinanceBorsa(a)
            Bot(a, veri, borsa, kayit, RiskBekcisi(a, kayit)).calistir(args.hepsini_kapat)
        except Exception:  # noqa: BLE001
            log.exception("Çalıştırma başarısız")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
