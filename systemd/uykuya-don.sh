#!/bin/sh
# Bot işini bitirince çalışır (kripto-bot.service → ExecStopPost).
# Kapak kapalıysa bilgisayar timer ile uyandırılmış demektir: tekrar uyutur.
# Kapak açıksa (bilgisayarı kullanıyorsan) hiçbir şey yapmaz.

for dosya in /proc/acpi/button/lid/*/state; do
    [ -r "$dosya" ] || exit 0
    if grep -q closed "$dosya"; then
        logger -t kripto-bot "Kapak kapalı, bilgisayar 20 sn sonra tekrar uyutuluyor"
        # Ayrı bir zamanlayıcıyla: servis düzgün kapansın, sonra uyusun.
        systemd-run --no-block --on-active=20 /usr/bin/systemctl suspend
    fi
    exit 0
done
