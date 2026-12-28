# Kali Linux Voice Assistant

A modular, safety-first voice-controlled system manager built specifically for **Kali Linux**.

## Features

- **Works offline out of the box** — stdlib-only intent parser handles common desktop and CLI commands with zero API keys required.
- **Push-to-talk voice mode** — supports `faster-whisper` (local/offline) or Google STT via `SpeechRecognition`.
- **Spoken feedback (TTS)** — uses `espeak-ng` / `espeak` with automatic console fallback.
- **Optional AI fallback** — plug in local **Ollama** (`--llm ollama`) or **Gemini** (`--llm gemini` with `GEMINI_API_KEY`) for free-form natural phrasing.
- **Kali-ready actions** — system stats (CPU/RAM/disk/battery), network interfaces, app launching (terminal, Firefox, Wireshark, Burp Suite, VS Code, file manager, etc.), volume/brightness, media playback, screenshots, file search/folder creation, ping, screen lock, and power actions.
- **Safety confirmation layer** — arbitrary shell commands (`run command ...`) and risky power actions (`reboot`, `shutdown`, `sleep`) always ask for explicit `y/N` confirmation before running.
- **Dry-run & text modes** — test safely without a microphone or without executing actions.

## Setup on Kali Linux

```bash
chmod +x install_kali.sh
./install_kali.sh
```

## Usage

```bash
source .venv/bin/activate

# Push-to-talk voice mode (press Enter to speak)
python3 main.py --voice

# Text mode (no mic needed)
python3 main.py --text

# Single command
python3 main.py --once "system status" --no-tts

# Preview what would happen without executing
python3 main.py --once "open wireshark" --dry-run

# Optional LLM fallback for natural phrasing
python3 main.py --voice --llm ollama
# or:
export GEMINI_API_KEY="your-key"
python3 main.py --voice --llm gemini
```

## Example Commands

- `"system status"` / `"check ram and disk"`
- `"what is my ip"` / `"network info"`
- `"battery status"`
- `"open terminal"` / `"open firefox"` / `"open wireshark"` / `"open burp"`
- `"volume 50"` / `"turn volume up"` / `"turn volume down"` / `"mute"` / `"unmute"`
- `"brightness 70"`
- `"play"` / `"pause"` / `"next track"` / `"previous track"`
- `"take a screenshot"`
- `"list files in downloads"` / `"create folder projects"` / `"find file notes"`
- `"ping 8.8.8.8"`
- `"lock screen"` / `"sleep"` / `"reboot"` / `"shutdown"` *(asks confirmation)*
- `"run command ls -la"` *(always asks confirmation)*

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `KVA_NAME` | `Kali` | Assistant display name |
| `KVA_STT_BACKEND` | `auto` | `auto`, `faster-whisper`, `google`, or `none` |
| `KVA_WHISPER_MODEL` | `base` | Local Whisper model size |
| `KVA_TTS_ENABLED` | `true` | Enable/disable `espeak-ng` output |
| `KVA_LLM_BACKEND` | `offline` | `offline`, `ollama`, or `gemini` |
| `KVA_OLLAMA_MODEL` | `llama3.2:3b` | Ollama model name |
| `GEMINI_API_KEY` | *(empty)* | Required only when `--llm gemini` is used |

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
