#!/usr/bin/env bash
# Installs a systemd timer that runs the bot every 4 hours and wakes the
# computer from sleep if needed.
#
#   Install:   sudo ./systemd/install-systemd.sh
#   Uninstall: sudo ./systemd/install-systemd.sh --uninstall
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo $0 $*"
    exit 1
fi

if [ "${1:-}" = "--uninstall" ]; then
    systemctl disable --now btc-bot.timer 2>/dev/null || true
    rm -f /etc/systemd/system/btc-bot.service /etc/systemd/system/btc-bot.timer \
          /usr/local/bin/btc-bot-back-to-sleep
    systemctl daemon-reload
    echo "Uninstalled."
    exit 0
fi

USER_NAME="${SUDO_USER:?This script must be run with sudo}"
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"

if [ ! -x "$PROJECT/.venv/bin/python" ]; then
    echo "Run the setup first: ./setup.sh"
    exit 1
fi

# The script that runs as root is copied somewhere the user cannot modify.
install -m 755 -o root -g root "$PROJECT/systemd/back-to-sleep.sh" /usr/local/bin/btc-bot-back-to-sleep

cat > /etc/systemd/system/btc-bot.service <<EOF
[Unit]
Description=BTC trading bot (single run)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$USER_NAME
WorkingDirectory=$PROJECT
ExecStart=$PROJECT/.venv/bin/python $PROJECT/bot.py
# '+' : runs as root (needed to put the computer back to sleep)
ExecStopPost=+/usr/local/bin/btc-bot-back-to-sleep
TimeoutStartSec=15min
EOF

cat > /etc/systemd/system/btc-bot.timer <<EOF
[Unit]
Description=BTC trading bot: 1 minute after each 4-hour candle closes

[Timer]
# Binance 4-hour candles close on UTC boundaries (00, 04, 08, 12, 16, 20 UTC).
OnCalendar=*-*-* 00/4:01:00 UTC
# Runs a missed run at startup if the computer was off.
Persistent=true
# Wakes the computer if it is asleep.
WakeSystem=true

[Install]
WantedBy=timers.target
EOF

systemctl daemon-reload
systemctl enable --now btc-bot.timer
echo
echo "Installed. Next run:"
systemctl list-timers btc-bot.timer --no-pager
echo
echo "To follow the log: journalctl -u btc-bot.service -f"
