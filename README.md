# Fox — Kali Linux Voice Assistant

A complete, **offline-ready** voice-controlled system manager for **Kali Linux** featuring a dark desktop UI, offline speech recognition (`faster-whisper`), and hands-free wake-word activation (**"Hey Fox"**).

## Features

- **Desktop GUI (`--gui`)** — Modern dark Kali-themed Tkinter interface with live status indicator, wake-word toggle, Push-to-Talk button (`Ctrl+Space`), quick action buttons, chat log, events inspector, persistent settings, and popup confirmation dialogs for risky actions.
- **Hands-free Wake Word (`--wake`)** — Say **"Hey Fox, open terminal"** to run immediately, or just **"Hey Fox"** to wake it up and speak your follow-up command.
- **100% Offline Ready** — Works completely offline with:
  - `faster-whisper` (local speech-to-text, cached by `install_kali.sh`)
  - Built-in rule-based command router (`--llm offline`)
  - `espeak-ng` spoken replies (TTS)
- **Optional AI Fallback** — Plug in local **Ollama** (`--llm ollama`) or **Gemini** (`--llm gemini` with `GEMINI_API_KEY`) for free-form natural phrasing.
- **Kali-ready System Actions** — System stats (CPU/RAM/disk/battery), network info, app launching (terminal, Firefox, Wireshark, Burp Suite, VS Code, file manager, etc.), volume/brightness, media playback, screenshots, file search/folder creation, ping, screen lock, power actions, and confirmed shell commands.
- **Safety Layer** — Arbitrary shell commands (`run command ...`) and risky power actions (`sleep`, `reboot`, `shutdown`) always require explicit confirmation (`y/N` in terminal or popup dialog in GUI).

## Quickstart (Automated)

```bash
git clone https://github.com/Saddeeq02/kali-voice-assistant.git
cd kali-voice-assistant
./start.sh
```

`./start.sh` automatically runs `./install_kali.sh` on first launch (creates `.venv`, installs `python3-tk` + audio tools, caches the offline `faster-whisper` model, and adds **Fox Voice Assistant** to your Kali applications menu), then launches the desktop UI in offline mode.

To also launch automatically when you log in to Kali:

```bash
./install_kali.sh --autostart
```

> Tip: For a smaller/faster offline voice model on older hardware, run `KVA_WHISPER_MODEL=tiny ./install_kali.sh`.

## Usage

```bash
# Desktop UI (auto-setup on first run, offline-ready, wake word: "Hey Fox")
./start.sh

# Mobile Phone Remote (control Kali from Android/iPhone over Wi-Fi)
./start.sh --remote

# Hands-free wake-word mode in terminal (strictly offline)
./start.sh --wake --stt faster-whisper --llm offline

# Push-to-talk mode in terminal
./start.sh --voice

# Text-only mode (no mic needed)
./start.sh --text

# Single command
./start.sh --once "system status" --no-tts

# Preview without executing
./start.sh --once "open wireshark" --dry-run
```

### Control from Your Phone (Android & iPhone)
1. Click **START PHONE REMOTE** inside the desktop HUD — or run `./start.sh --remote` in terminal.
2. Open the printed URL (e.g. `http://192.168.1.42:8765`) on your phone connected to the same Wi-Fi.
3. Enter the 6-digit **Pairing PIN**.
4. Tap **Add to Home Screen** in your browser to install **Fox Mobile Deck** as a standalone app.
5. Use **TAP TO SPEAK** (phone mic), **Quick Ops**, live telemetry, and dark confirmation modals for high-risk commands.

### Run Fox Directly on Your Android Phone (Samsung Galaxy A52 5G / Termux)
Fox runs **natively on Android** using **Termux + Termux:API** from F-Droid (with Samsung One UI app support):

1. Install **Termux** and **Termux:API** from F-Droid (same source for both).
2. Grant **Termux:API** permissions in **Samsung Settings → Apps → Termux:API** (SMS, Phone, Contacts, Microphone, Notifications / Notification Access).
3. Open Termux and run:
   ```bash
   pkg install -y git
   git clone https://github.com/Saddeeq02/kali-voice-assistant.git
   cd kali-voice-assistant
   chmod +x install_termux.sh
   bash install_termux.sh
   ```
4. Restart Termux and type **`fox`** (or run `python3 main.py --android --voice`).

**Optional — Unlock Full Screen Reading & Navigation (Home/Back/Scroll/Tap/Type):**
1. On your Samsung A52 5G: **Settings → Developer options → Wireless debugging** (turn ON).
2. In Termux: `pkg install -y android-tools`, then `adb pair 127.0.0.1:<pair-port>` and `adb connect 127.0.0.1:<connect-port>`.

Android commands include: *"turn on flashlight"*, *"open whatsapp"*, *"open camera"*, *"open gallery"*, *"read messages"*, *"read notifications"*, *"send sms to 08012345678 saying Hello"* *(asks confirmation)*, *"whatsapp 2348012345678 saying Hi"* *(asks confirmation)*, *"read screen"*, *"go home"*, *"go back"*, *"recent apps"*, *"scroll down"*, *"tap 540 1200"*, *"type hello"*, and *"call 080..."* *(asks confirmation)*.

### Native Kotlin Android App & Fox Launcher (`android-fox/`)
Includes always-on **`"Hey Fox"`** wake word, the **minimalist draggable floating mic pill** (`SYSTEM_ALERT_WINDOW`), native **`AccessibilityService`** screen navigation (no Wireless Debugging needed), and **`FoxLauncherActivity`** (minimalist dark tactical home screen with clock/battery telemetry, pinned apps, searchable app drawer, and `fox ❯` command bar):
- **Build APK:** Open `android-fox/` in **Android Studio** → **Build → Build Bundle(s) / APK(s) → Build APK(s)** *(or via GitHub Actions once Actions billing is active)*.
- Install on your Samsung Galaxy A52 5G, open **Fox HUD**, and tap **GRANT** for **Microphone**, **Floating Mic (Overlay)**, and **Screen Nav (Accessibility)**.
- Tap **SET DEFAULT HOME** (or **Settings → Apps → Choose default apps → Home app → Fox Launcher**).
- Tap **START FOX CORE**.

## Example Voice Commands

- `"Hey Fox, system status"` / `"check ram and disk"`
- `"Hey Fox, what is my ip"` / `"network info"`
- `"Hey Fox, open terminal"` / `"open firefox"` / `"open wireshark"` / `"open burp"`
- `"Hey Fox, volume 50"` / `"turn volume up"` / `"mute"` / `"unmute"`
- `"Hey Fox, brightness 70"`
- `"Hey Fox, play"` / `"pause"` / `"next track"`
- `"Hey Fox, take a screenshot"`
- `"Hey Fox, list files in downloads"` / `"create folder projects"`
- `"Hey Fox, ping 8.8.8.8"`
- `"Hey Fox, lock screen"` / `"reboot"` / `"shutdown"` *(asks confirmation)*
- `"Hey Fox, run command ls -la"` *(always asks confirmation)*

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `KVA_NAME` | `Fox` | Assistant display name |
| `KVA_WAKE_WORD` | `hey fox` | Wake phrase for hands-free mode |
| `KVA_STT_BACKEND` | `auto` | `faster-whisper`, `auto`, `google`, or `none` |
| `KVA_WHISPER_MODEL` | `base` | Local Whisper model (`tiny`, `base`, `small`) |
| `KVA_TTS_ENABLED` | `true` | Enable/disable `espeak-ng` output |
| `KVA_LLM_BACKEND` | `offline` | `offline`, `ollama`, or `gemini` |
| `KVA_OLLAMA_MODEL` | `llama3.2:3b` | Ollama model name |
| `GEMINI_API_KEY` | *(empty)* | Required only when `--llm gemini` is used |

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
