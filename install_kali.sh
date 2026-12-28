#!/usr/bin/env bash
set -euo pipefail

echo "==> Installing Kali Linux system dependencies..."
sudo apt-get update
sudo apt-get install -y \
  python3-venv \
  python3-pip \
  portaudio19-dev \
  espeak-ng \
  alsa-utils \
  pulseaudio-utils \
  playerctl \
  brightnessctl \
  scrot \
  ffmpeg

echo "==> Creating Python virtual environment (.venv)..."
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo ""
echo "Done! Start the assistant with:"
echo "  source .venv/bin/activate"
echo "  python3 main.py --voice   # push-to-talk voice mode"
echo "  python3 main.py --text    # keyboard fallback mode"
