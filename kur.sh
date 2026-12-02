#!/usr/bin/env bash
# Sanal ortamı kurar ve paketleri yükler.  Kullanım: ./kur.sh
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v python >/dev/null; then
    echo "Python bulunamadı: sudo pacman -S python"
    exit 1
fi

python -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt

if [ ! -f .env ]; then
    cp .env.ornek .env
    echo ".env oluşturuldu (testnet anahtarlarını buraya yazacaksın)."
fi
chmod 600 .env
chmod +x bot.py backtest.py laboratuvar.py deneme_kontrol.py systemd/*.sh
mkdir -p veri sonuclar gunluk

echo
echo "Kurulum tamam. Sıradaki adım (laboratuvar):"
echo "  .venv/bin/python laboratuvar.py"
