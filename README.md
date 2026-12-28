# Kali Linux Voice Assistant

A complete, **offline-ready** voice-controlled system manager for **Kali Linux** featuring a dark desktop UI, offline speech recognition (`faster-whisper`), and hands-free wake-word activation (**"Hey Kali"**).

## Features

- **Desktop GUI (`--gui`)** — Modern dark Kali-themed Tkinter interface with live status indicator, wake-word toggle, Push-to-Talk button, quick action buttons, chat log, settings bar, and popup confirmation dialogs for risky actions.
- **Hands-free Wake Word (`--wake`)** — Say **"Hey Kali, open terminal"** to run immediately, or just **"Hey Kali"** to wake it up and speak your follow-up command.
- **100% Offline Ready** — Works completely offline with:
  - `faster-whisper` (local speech-to-text, cached by `install_kali.sh`)
  - Built-in rule-based command router (`--llm offline`)
  - `espeak-ng` spoken replies (TTS)
- **Optional AI Fallback** — Plug in local **Ollama** (`--llm ollama`) or **Gemini** (`--llm gemini` with `GEMINI_API_KEY`) for free-form natural phrasing.
- **Kali-ready System Actions** — System stats (CPU/RAM/disk/battery), network info, app launching (terminal, Firefox, Wireshark, Burp Suite, VS Code, file manager, etc.), volume/brightness, media playback, screenshots, file search/folder creation, ping, screen lock, power actions, and confirmed shell commands.
- **Safety Layer** — Arbitrary shell commands (`run command ...`) and risky power actions (`sleep`, `reboot`, `shutdown`) always require explicit confirmation (`y/N` in terminal or popup dialog in GUI).

## Setup on Kali Linux

```bash
git clone https://github.com/Saddeeq02/kali-voice-assistant.git
cd kali-voice-assistant
chmod +x install_kali.sh
./install_kali.sh
```

> Tip: For a smaller/faster offline voice model on older hardware, run `KVA_WHISPER_MODEL=tiny ./install_kali.sh`.

## Usage

```bash
source .venv/bin/activate

# Desktop UI (auto-selected when running in a Kali desktop session)
python3 main.py --gui

# Hands-free wake-word mode in terminal (strictly offline)
python3 main.py --wake --stt faster-whisper --llm offline

# Push-to-talk mode in terminal
python3 main.py --voice

# Text-only mode (no mic needed)
python3 main.py --text

# Single command
python3 main.py --once "system status" --no-tts

# Preview without executing
python3 main.py --once "open wireshark" --dry-run
```

## Example Voice Commands

- `"Hey Kali, system status"` / `"check ram and disk"`
- `"Hey Kali, what is my ip"` / `"network info"`
- `"Hey Kali, open terminal"` / `"open firefox"` / `"open wireshark"` / `"open burp"`
- `"Hey Kali, volume 50"` / `"turn volume up"` / `"mute"` / `"unmute"`
- `"Hey Kali, brightness 70"`
- `"Hey Kali, play"` / `"pause"` / `"next track"`
- `"Hey Kali, take a screenshot"`
- `"Hey Kali, list files in downloads"` / `"create folder projects"`
- `"Hey Kali, ping 8.8.8.8"`
- `"Hey Kali, lock screen"` / `"reboot"` / `"shutdown"` *(asks confirmation)*
- `"Hey Kali, run command ls -la"` *(always asks confirmation)*

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `KVA_NAME` | `Kali` | Assistant display name |
| `KVA_WAKE_WORD` | `hey kali` | Wake phrase for hands-free mode |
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
