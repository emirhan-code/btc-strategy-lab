#!/usr/bin/env bash
# Botu 4 saatte bir çalıştıran ve gerekirse bilgisayarı uykudan uyandıran
# systemd zamanlayıcısını kurar.
#
#   Kurmak:   sudo ./systemd/kur-systemd.sh
#   Kaldırmak: sudo ./systemd/kur-systemd.sh --kaldir
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "sudo ile çalıştır: sudo $0 $*"
    exit 1
fi

if [ "${1:-}" = "--kaldir" ]; then
    systemctl disable --now kripto-bot.timer 2>/dev/null || true
    rm -f /etc/systemd/system/kripto-bot.service /etc/systemd/system/kripto-bot.timer \
          /usr/local/bin/kripto-bot-uykuya-don
    systemctl daemon-reload
    echo "Kaldırıldı."
    exit 0
fi

KULLANICI="${SUDO_USER:?Bu betik sudo ile çalıştırılmalı}"
PROJE="$(cd "$(dirname "$0")/.." && pwd)"

if [ ! -x "$PROJE/.venv/bin/python" ]; then
    echo "Önce kurulumu yap: ./kur.sh"
    exit 1
fi

# Kök yetkisiyle çalışacak betik, kullanıcının değiştiremeyeceği bir yere kopyalanır.
install -m 755 -o root -g root "$PROJE/systemd/uykuya-don.sh" /usr/local/bin/kripto-bot-uykuya-don

cat > /etc/systemd/system/kripto-bot.service <<EOF
[Unit]
Description=Kripto bot (tek seferlik çalıştırma)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$KULLANICI
WorkingDirectory=$PROJE
ExecStart=$PROJE/.venv/bin/python $PROJE/bot.py
# '+' : kök yetkisiyle çalışır (uyku moduna almak için gerekli)
ExecStopPost=+/usr/local/bin/kripto-bot-uykuya-don
TimeoutStartSec=15min
EOF

cat > /etc/systemd/system/kripto-bot.timer <<EOF
[Unit]
Description=Kripto bot: 4 saatlik mum kapanışından 1 dk sonra

[Timer]
# Binance 4 saatlik mumları UTC'ye göre kapanır (Türkiye saatiyle 03, 07, 11, 15, 19, 23).
OnCalendar=*-*-* 00/4:01:00 UTC
# Bilgisayar kapalıyken kaçan çalıştırmayı açılışta yapar.
Persistent=true
# Uyku modundaysa bilgisayarı uyandırır.
WakeSystem=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now kripto-bot.timer
echo
echo "Kuruldu. Sıradaki çalıştırma:"
systemctl list-timers kripto-bot.timer --no-pager
echo
echo "Günlüğü izlemek için: journalctl -u kripto-bot.service -f"
