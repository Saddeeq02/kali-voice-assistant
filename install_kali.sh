#!/usr/bin/env bash
set -euo pipefail

WHISPER_MODEL="${KVA_WHISPER_MODEL:-base}"

echo "==> Installing Kali Linux system dependencies..."
sudo apt-get update
sudo apt-get install -y \
  python3-venv \
  python3-pip \
  python3-tk \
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

echo "==> Pre-downloading offline faster-whisper model ('$WHISPER_MODEL')..."
echo "    (You can override this with: KVA_WHISPER_MODEL=tiny ./install_kali.sh)"
python3 -c "from faster_whisper import WhisperModel; WhisperModel('$WHISPER_MODEL', device='cpu', compute_type='int8'); print('Model cached successfully!')" || \
  echo "    [Warning] Could not pre-download Whisper model right now. Re-run later while online for 100% offline STT."

echo ""
echo "Done! Start the assistant with:"
echo "  source .venv/bin/activate"
echo "  python3 main.py --gui                                       # Desktop UI (with wake word + push-to-talk)"
echo "  python3 main.py --wake --stt faster-whisper --llm offline   # Hands-free offline wake mode ('Hey Kali')"
echo "  python3 main.py --voice                                     # Terminal push-to-talk mode"
echo "  python3 main.py --text                                      # Keyboard-only mode"
