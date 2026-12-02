#!/bin/sh
# Runs after the bot finishes (btc-bot.service -> ExecStopPost).
# If the lid is closed, the timer woke the computer up: put it back to sleep.
# If the lid is open (you are using the computer), do nothing.

for f in /proc/acpi/button/lid/*/state; do
    [ -r "$f" ] || exit 0
    if grep -q closed "$f"; then
        logger -t btc-bot "Lid closed, suspending the computer again in 20 s"
        # With a separate timer: let the service stop cleanly, then sleep.
        systemd-run --no-block --on-active=20 /usr/bin/systemctl suspend
    fi
    exit 0
done
