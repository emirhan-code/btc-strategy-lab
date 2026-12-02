"""SQLite kayıtları: açık pozisyon, işlemler, kararlar, sermaye geçmişi."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

GUN_MS = 86_400_000

SEMA = """
CREATE TABLE IF NOT EXISTS pozisyon (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    miktar REAL NOT NULL,          -- elimizdeki taban varlık (BTC)
    giris_fiyati REAL NOT NULL,
    giris_maliyeti REAL NOT NULL,  -- ödenen toplam USDT (komisyon dahil)
    stop REAL NOT NULL,
    stop_id TEXT,
    acilis_zamani INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS islemler (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zaman INTEGER NOT NULL, yon TEXT NOT NULL, neden TEXT NOT NULL,
    fiyat REAL, miktar REAL, tutar REAL, komisyon REAL, kar REAL
);
CREATE TABLE IF NOT EXISTS kararlar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zaman INTEGER, mum_zamani INTEGER, kapanis REAL, ema_hizli REAL, ema_yavas REAL,
    atr REAL, trend INTEGER, karar TEXT, aciklama TEXT
);
CREATE TABLE IF NOT EXISTS sermaye (zaman INTEGER, sermaye REAL, fiyat REAL);
CREATE TABLE IF NOT EXISTS durum (anahtar TEXT PRIMARY KEY, deger TEXT);
"""

# Sonradan eklenen sütunlar: eski veritabanlarına da eklenir.
EK_SUTUNLAR = {
    "islemler": [("beklenen_fiyat", "REAL")],
    "kararlar": [("strateji", "TEXT"), ("hedef", "REAL"), ("pozisyon", "INTEGER"), ("stop_var", "INTEGER")],
}


@dataclass
class Pozisyon:
    miktar: float
    giris_fiyati: float
    giris_maliyeti: float
    stop: float
    stop_id: str | None
    acilis_zamani: int


class Kayit:
    def __init__(self, yol: str | Path):
        yol = Path(yol)
        if str(yol) != ":memory:":
            yol.parent.mkdir(parents=True, exist_ok=True)
        # timeout: başka bir program (panel, DBeaver) o an okuyorsa 30 sn bekler.
        self.db = sqlite3.connect(yol, timeout=30)
        self.db.executescript(SEMA)
        for tablo, sutunlar in EK_SUTUNLAR.items():
            mevcut = {r[1] for r in self.db.execute(f"PRAGMA table_info({tablo})")}
            for ad, tur in sutunlar:
                if ad not in mevcut:
                    self.db.execute(f"ALTER TABLE {tablo} ADD COLUMN {ad} {tur}")
        self.db.commit()

    # --- durum (anahtar/değer) ---
    def durum_oku(self, anahtar: str, varsayilan=None):
        r = self.db.execute("SELECT deger FROM durum WHERE anahtar=?", (anahtar,)).fetchone()
        return r[0] if r else varsayilan

    def durum_yaz(self, anahtar: str, deger) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO durum VALUES (?, ?) ON CONFLICT(anahtar) DO UPDATE SET deger=excluded.deger",
                (anahtar, str(deger)),
            )

    # --- pozisyon ---
    def pozisyon(self) -> Pozisyon | None:
        r = self.db.execute(
            "SELECT miktar, giris_fiyati, giris_maliyeti, stop, stop_id, acilis_zamani FROM pozisyon"
        ).fetchone()
        return Pozisyon(*r) if r else None

    def pozisyon_artir(self, dolum, miktar: float, stop: float, stop_id: str | None,
                       beklenen: float | None = None) -> None:
        """Yeni pozisyon açar ya da açık pozisyona ekler (ortalama maliyetle)."""
        poz = self.pozisyon()
        with self.db:
            if poz is None:
                self.db.execute("INSERT INTO pozisyon VALUES (1, ?, ?, ?, ?, ?, ?)",
                                (miktar, dolum.fiyat, dolum.tutar, stop, stop_id, dolum.zaman))
            else:
                toplam = poz.miktar + miktar
                ortalama = (poz.giris_fiyati * poz.miktar + dolum.fiyat * miktar) / toplam
                self.db.execute(
                    "UPDATE pozisyon SET miktar=?, giris_fiyati=?, giris_maliyeti=?, stop=?, stop_id=?",
                    (toplam, ortalama, poz.giris_maliyeti + dolum.tutar, stop, stop_id))
            self.db.execute(
                "INSERT INTO islemler (zaman, yon, neden, fiyat, miktar, tutar, komisyon, kar, beklenen_fiyat) "
                "VALUES (?, 'AL', 'sinyal', ?, ?, ?, ?, NULL, ?)",
                (dolum.zaman, dolum.fiyat, miktar, dolum.tutar, dolum.komisyon, beklenen))

    def pozisyon_ac(self, dolum, miktar: float, stop: float, stop_id: str | None) -> None:
        self.pozisyon_artir(dolum, miktar, stop, stop_id)

    def stop_guncelle(self, stop: float, stop_id: str | None, miktar: float | None = None) -> None:
        with self.db:
            self.db.execute("UPDATE pozisyon SET stop=?, stop_id=?", (stop, stop_id))
            if miktar is not None:
                self.db.execute("UPDATE pozisyon SET miktar=?", (miktar,))

    def pozisyon_azalt(self, dolum, neden: str, mum_zamani: int, beklenen: float | None = None) -> float:
        """Pozisyonun dolum.miktar kadarını satar; maliyet orantılı düşülür. Kârı döndürür."""
        poz = self.pozisyon()
        if poz is None:
            raise RuntimeError("Satılacak pozisyon yok")
        oran = min(1.0, dolum.miktar / poz.miktar) if poz.miktar > 0 else 1.0
        maliyet = poz.giris_maliyeti * oran
        kar = dolum.tutar - maliyet
        kalan = round(poz.miktar - dolum.miktar, 12)
        with self.db:
            self.db.execute(
                "INSERT INTO islemler (zaman, yon, neden, fiyat, miktar, tutar, komisyon, kar, beklenen_fiyat) "
                "VALUES (?, 'SAT', ?, ?, ?, ?, ?, ?, ?)",
                (dolum.zaman, neden, dolum.fiyat, dolum.miktar, dolum.tutar, dolum.komisyon, kar, beklenen))
            if kalan <= 1e-12:
                self.db.execute("DELETE FROM pozisyon")
                for k, v in (("son_cikis_mumu", int(mum_zamani)), ("hedef", 0.0)):
                    self.db.execute("INSERT INTO durum VALUES (?, ?) ON CONFLICT(anahtar) "
                                    "DO UPDATE SET deger=excluded.deger", (k, str(v)))
            else:
                self.db.execute("UPDATE pozisyon SET miktar=?, giris_maliyeti=?",
                                (kalan, poz.giris_maliyeti - maliyet))
        return kar

    def pozisyon_kapat(self, dolum, neden: str, mum_zamani: int, beklenen: float | None = None) -> float:
        """Pozisyonun tamamını kapatır (dolum.miktar ne olursa olsun kayıttaki miktar düşülür)."""
        poz = self.pozisyon()
        if poz is None:
            raise RuntimeError("Kapatılacak pozisyon yok")
        if dolum.miktar < poz.miktar:  # yuvarlama kırıntısı kaldıysa hepsini kapat
            from dataclasses import replace
            dolum = replace(dolum, miktar=poz.miktar)
        return self.pozisyon_azalt(dolum, neden, mum_zamani, beklenen)

    # --- sermaye ---
    def gerceklesen_sermaye(self, baslangic: float) -> float:
        toplam = self.db.execute("SELECT COALESCE(SUM(kar), 0) FROM islemler").fetchone()[0]
        return baslangic + toplam

    def sermaye_yaz(self, zaman: int, sermaye: float, fiyat: float) -> None:
        with self.db:
            self.db.execute("INSERT INTO sermaye VALUES (?, ?, ?)", (zaman, sermaye, fiyat))

    def sermaye_zirvesi(self) -> float | None:
        sonra = int(self.durum_oku("zirve_sifirlama", 0))
        return self.db.execute(
            "SELECT MAX(sermaye) FROM sermaye WHERE zaman >= ?", (sonra,)
        ).fetchone()[0]

    def gun_basi_sermayesi(self, simdi_ms: int) -> float | None:
        """Gün başındaki (00:00 UTC) son bilinen sermaye."""
        gun_basi = simdi_ms - simdi_ms % GUN_MS
        r = self.db.execute(
            "SELECT sermaye FROM sermaye WHERE zaman < ? ORDER BY zaman DESC LIMIT 1", (gun_basi,)
        ).fetchone()
        if r is None:  # dünden kayıt yoksa bugünün ilk kaydı
            r = self.db.execute(
                "SELECT sermaye FROM sermaye WHERE zaman >= ? ORDER BY zaman LIMIT 1", (gun_basi,)
            ).fetchone()
        return r[0] if r else None

    # --- kararlar ---
    def karar_yaz(self, zaman: int, mum_zamani: int, kapanis: float, karar: str, aciklama: str,
                  strateji: str = "", hedef: float | None = None) -> None:
        poz = self.pozisyon()
        with self.db:
            self.db.execute(
                "INSERT INTO kararlar (zaman, mum_zamani, kapanis, karar, aciklama, strateji, hedef, pozisyon, stop_var) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (zaman, int(mum_zamani), float(kapanis), karar, aciklama, strateji, hedef,
                 int(poz is not None), int(bool(poz and poz.stop > 0 and poz.stop_id))))
