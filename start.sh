#!/usr/bin/env bash
set -euo pipefail

# Always run from the repository root
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

# Auto-run first-time setup if .venv is missing
if [ ! -d ".venv" ] || [ ! -f ".venv/bin/python" ]; then
  echo "==> First run detected — running install_kali.sh..."
  chmod +x install_kali.sh
  ./install_kali.sh
fi

# shellcheck disable=SC1091
source .venv/bin/activate

# If user didn't pass flags, launch the GUI (or terminal wake mode if headless)
# and respect saved settings from ~/.config/kali-voice-assistant/config.json.
if [ "$#" -eq 0 ]; then
  if [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then
    exec python3 main.py --gui
  else
    exec python3 main.py --wake
  fi
fi

exec python3 main.py "$@"
