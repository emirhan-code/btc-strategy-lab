"""config.toml ve .env dosyalarını okur."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

PROJE = Path(__file__).resolve().parent.parent
MODLAR = ("sanal", "demo", "testnet", "gercek")


@dataclass(frozen=True)
class Ayarlar:
    mod: str
    sembol: str
    zaman_araligi: str
    gercek_para_onayi: bool
    hizli_ema: int
    yavas_ema: int
    atr_periyot: int
    atr_carpani: float
    baslangic_sermaye: float
    risk_orani: float
    max_pozisyon_orani: float
    gunluk_zarar_limiti: float
    max_dusus_limiti: float
    komisyon: float
    kayma: float
    stop_limit_payi: float
    # Sonradan eklenenler: eski config.toml dosyaları da çalışsın diye varsayılanlı.
    sermaye_modu: str = "bilesik"
    miktar_adimi: float = 0.00001
    asgari_tutar: float = 5.0
    strateji: str = "aday0"
    aday3_kademe: int = 3

    @property
    def taban(self) -> str:
        """Alınıp satılan varlık (BTC/USDT için BTC)."""
        return self.sembol.split("/")[0]

    @property
    def karsit(self) -> str:
        """Ödeme yapılan varlık (BTC/USDT için USDT)."""
        return self.sembol.split("/")[1]

    @property
    def veritabani(self) -> Path:
        # Her mod ayrı dosya: sanal ve testnet sonuçları birbirine karışmaz.
        return PROJE / "veri" / f"{self.mod}.db"


def yukle(yol: str | Path | None = None, **degisiklikler) -> Ayarlar:
    yol = Path(yol) if yol else PROJE / "config.toml"
    with open(yol, "rb") as f:
        ham = tomllib.load(f)
    duz: dict = {}
    for bolum in ham.values():
        if isinstance(bolum, dict):
            duz.update(bolum)
    duz.update(degisiklikler)
    try:
        a = Ayarlar(**duz)
    except TypeError as e:
        raise ValueError(f"config.toml hatalı ya da eksik: {e}") from e
    _dogrula(a)
    return a


def _dogrula(a: Ayarlar) -> None:
    hatalar = []
    if a.mod not in MODLAR:
        hatalar.append(f"mod {MODLAR} içinden biri olmalı")
    if a.zaman_araligi != "4h":
        hatalar.append('zaman_araligi "4h" olmalı (stratejiler 4 saatlik mumlara göre yazıldı)')
    if "/" not in a.sembol:
        hatalar.append("sembol 'BTC/USDT' biçiminde olmalı")
    if not 1 < a.hizli_ema < a.yavas_ema:
        hatalar.append("hizli_ema, yavas_ema'dan küçük olmalı")
    if not 0 < a.risk_orani <= 0.05:
        hatalar.append("risk_orani 0 ile 0.05 (%5) arasında olmalı")
    if not 0 < a.max_pozisyon_orani <= 1:
        hatalar.append("max_pozisyon_orani 0 ile 1 arasında olmalı (kaldıraç yok)")
    if a.atr_carpani <= 0 or a.atr_periyot < 2:
        hatalar.append("atr_carpani > 0 ve atr_periyot >= 2 olmalı")
    if a.baslangic_sermaye <= 0:
        hatalar.append("baslangic_sermaye pozitif olmalı")
    from .stratejiler import STRATEJILER

    if a.strateji not in STRATEJILER:
        hatalar.append(f"strateji şunlardan biri olmalı: {', '.join(STRATEJILER)}")
    if a.aday3_kademe not in (2, 3):
        hatalar.append("aday3_kademe 2 ya da 3 olmalı")
    if a.sermaye_modu not in ("bilesik", "sabit"):
        hatalar.append('sermaye_modu "bilesik" ya da "sabit" olmalı')
    if a.miktar_adimi <= 0 or a.asgari_tutar < 0:
        hatalar.append("miktar_adimi pozitif, asgari_tutar sıfır ya da pozitif olmalı")
    if a.mod == "gercek" and a.gercek_para_onayi is not True:
        hatalar.append("gercek modu için gercek_para_onayi = true yazılmalı")
    if hatalar:
        raise ValueError("config.toml: " + "; ".join(hatalar))


def anahtarlar(mod: str) -> tuple[str, str]:
    """API anahtarlarını önce ortam değişkenlerinden, yoksa .env dosyasından okur."""
    dosya = PROJE / ".env"
    degerler: dict[str, str] = {}
    if dosya.exists():
        for satir in dosya.read_text(encoding="utf-8").splitlines():
            satir = satir.strip()
            if not satir or satir.startswith("#") or "=" not in satir:
                continue
            k, v = satir.split("=", 1)
            degerler[k.strip()] = v.strip().strip('"').strip("'")
    on_ek = {"testnet": "TESTNET", "demo": "DEMO"}.get(mod, "BINANCE")
    key = os.environ.get(f"{on_ek}_API_KEY") or degerler.get(f"{on_ek}_API_KEY", "")
    secret = os.environ.get(f"{on_ek}_API_SECRET") or degerler.get(f"{on_ek}_API_SECRET", "")
    if not key or not secret:
        raise ValueError(f".env dosyasında {on_ek}_API_KEY ve {on_ek}_API_SECRET boş.")
    return key, secret
