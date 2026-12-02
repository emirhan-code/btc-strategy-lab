#!/usr/bin/env bash
# Creates the virtual environment and installs the packages.  Usage: ./setup.sh
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v python >/dev/null; then
    echo "Python not found (Arch: sudo pacman -S python, Debian/Ubuntu: sudo apt install python3-venv)"
    exit 1
fi

python -m venv .venv
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt

if [ ! -f .env ]; then
    cp .env.example .env
    echo ".env created (put your API keys here)."
fi
chmod 600 .env
chmod +x bot.py backtest.py lab.py trial_check.py systemd/*.sh
mkdir -p data results logs

echo
echo "Setup complete. Next step (the strategy lab):"
echo "  .venv/bin/python lab.py"
