#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WHISPER_MODEL="${KVA_WHISPER_MODEL:-base}"
ENABLE_AUTOSTART="${KVA_AUTOSTART:-0}"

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
python3 -m venv "$REPO_DIR/.venv"
# shellcheck disable=SC1091
source "$REPO_DIR/.venv/bin/activate"
pip install --upgrade pip
pip install -r "$REPO_DIR/requirements.txt"

echo "==> Pre-downloading offline faster-whisper model ('$WHISPER_MODEL')..."
echo "    (Override with: KVA_WHISPER_MODEL=tiny ./install_kali.sh)"
python3 -c "from faster_whisper import WhisperModel; WhisperModel('$WHISPER_MODEL', device='cpu', compute_type='int8'); print('Model cached successfully!')" || \
  echo "    [Warning] Could not pre-download Whisper model right now. Re-run later while online for 100% offline STT."

chmod +x "$REPO_DIR/start.sh" "$REPO_DIR/main.py"

echo "==> Installing desktop application launcher..."
DESKTOP_DIR="$HOME/.local/share/applications"
mkdir -p "$DESKTOP_DIR"
cat > "$DESKTOP_DIR/fox-voice-assistant.desktop" <<EOF
[Desktop Entry]
Name=Fox Voice Assistant
Comment=Offline-ready voice-controlled system manager for Kali Linux
Exec=$REPO_DIR/start.sh
Icon=audio-input-microphone
Terminal=false
Type=Application
Categories=Utility;System;
EOF

if [ "$ENABLE_AUTOSTART" = "1" ] || [ "${1:-}" = "--autostart" ]; then
  echo "==> Enabling autostart on login..."
  AUTOSTART_DIR="$HOME/.config/autostart"
  mkdir -p "$AUTOSTART_DIR"
  cp "$DESKTOP_DIR/fox-voice-assistant.desktop" "$AUTOSTART_DIR/fox-voice-assistant.desktop"
fi

if [ "${1:-}" = "--service" ] || [ "${KVA_SERVICE:-0}" = "1" ]; then
  echo "==> Installing always-on systemd user service (fox-voice-assistant)..."
  UNIT_DIR="$HOME/.config/systemd/user"
  mkdir -p "$UNIT_DIR"
  cat > "$UNIT_DIR/fox-voice-assistant.service" <<EOF
[Unit]
Description=Fox Voice Assistant (Always-On Wake Listener)
After=sound.target pipewire.service pulseaudio.service network-online.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=$REPO_DIR/.venv/bin/python $REPO_DIR/main.py --wake
Restart=on-failure
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=DISPLAY=${DISPLAY:-:0.0}
Environment=XAUTHORITY=${XAUTHORITY:-$HOME/.Xauthority}

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now fox-voice-assistant.service || \
    echo "    [Warning] Could not start systemd user service automatically."
  echo "    Control anytime with: systemctl --user status|start|stop|restart fox-voice-assistant"
fi

echo ""
echo "Done! Launch Fox anytime with:"
echo "  ./start.sh                    # Desktop UI (uses saved STT/LLM settings)"
echo "  ./start.sh --wake             # Terminal hands-free wake mode ('Hey Fox')"
echo "  ./start.sh --text             # Keyboard-only mode"
echo "  ./install_kali.sh --service   # Always-on background wake listener"
echo ""
echo "You can also open 'Fox Voice Assistant' from your Kali applications menu."
