"""Risk bekçisi: strateji ne derse desin, bu kurallar geçmeden yeni işlem açılmaz."""
from __future__ import annotations

from pathlib import Path

from .ayarlar import PROJE


class RiskBekcisi:
    def __init__(self, a, kayit, durdur_dosyasi: Path | None = None):
        self.a = a
        self.kayit = kayit
        self.durdur_dosyasi = durdur_dosyasi or PROJE / "DURDUR"

    def giris_izni(self, sermaye: float, simdi_ms: int) -> tuple[bool, str]:
        a = self.a
        if self.durdur_dosyasi.exists():
            return False, "DURDUR dosyası var, yeni işlem açılmıyor"

        # --zirveyi-sifirla kullanıldıysa zirve o andan sonraki kayıtlardan hesaplanır.
        sifirlandi = self.kayit.durum_oku("zirve_sifirlama") is not None
        taban = 0.0 if sifirlandi else a.baslangic_sermaye
        zirve = max(self.kayit.sermaye_zirvesi() or 0.0, taban, sermaye)
        dusus = 1 - sermaye / zirve
        if dusus >= a.max_dusus_limiti:
            return False, (
                f"Zirveden %{dusus * 100:.1f} düşüş (limit %{a.max_dusus_limiti * 100:.0f}). "
                "İnceleyip devam etmek istersen: python bot.py --zirveyi-sifirla"
            )

        gun_basi = self.kayit.gun_basi_sermayesi(simdi_ms)
        if gun_basi:
            gunluk = sermaye / gun_basi - 1
            if gunluk <= -a.gunluk_zarar_limiti:
                return False, f"Bugünkü kayıp %{-gunluk * 100:.1f}, günlük limit doldu"

        return True, "Uygun"
