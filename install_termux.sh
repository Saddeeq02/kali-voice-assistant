#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "==> Setting up Fox Voice Assistant for Android (Termux)..."
pkg update -y
pkg install -y python termux-api git iproute2

chmod +x "$REPO_DIR/main.py"

# Add a convenient 'fox' command to ~/.bashrc
BASHRC="$HOME/.bashrc"
ALIAS_LINE="alias fox='python3 $REPO_DIR/main.py --android --voice'"
if ! grep -Fq "alias fox=" "$BASHRC" 2>/dev/null; then
  echo "$ALIAS_LINE" >> "$BASHRC"
fi

echo ""
echo "Done! IMPORTANT: Make sure you also installed the **Termux:API** companion app"
echo "from F-Droid (same source as Termux) so voice, flashlight, battery, and volume work."
echo ""
echo "Start Fox on your phone with:"
echo "  python3 $REPO_DIR/main.py --android --voice   # push-to-talk (native Android mic)"
echo "  python3 $REPO_DIR/main.py --android --text    # keyboard mode"
echo "  (Or restart Termux and simply type: fox)"
