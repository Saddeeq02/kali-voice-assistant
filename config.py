"""Configuration for the Kali Voice Assistant."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_LOG_DIR = Path(os.getenv("KVA_LOG_DIR", str(PROJECT_ROOT / "logs"))).expanduser()
CONFIG_FILE = Path(os.getenv("KVA_CONFIG_FILE", "~/.config/kali-voice-assistant/config.json")).expanduser()

PERSISTED_FIELDS = (
    "assistant_name",
    "wake_word",
    "stt_backend",
    "whisper_model",
    "language",
    "mic_index",
    "tts_enabled",
    "tts_engine",
    "tts_voice",
    "tts_speed",
    "tts_volume",
    "llm_backend",
    "gemini_api_key",
    "auto_confirm",
)

DEFAULT_APP_ALIASES: dict[str, list[str]] = {
    "terminal": ["qterminal", "xfce4-terminal", "gnome-terminal", "konsole", "xterm"],
    "browser": ["firefox-esr", "firefox", "chromium", "google-chrome"],
    "firefox": ["firefox-esr", "firefox"],
    "chrome": ["google-chrome", "chromium"],
    "google chrome": ["google-chrome", "chromium"],
    "files": ["thunar", "nautilus", "dolphin", "pcmanfm"],
    "file manager": ["thunar", "nautilus", "dolphin", "pcmanfm"],
    "code": ["code", "codium", "mousepad", "gedit"],
    "vs code": ["code", "codium"],
    "vscode": ["code", "codium"],
    "antigravity": ["antigravity", "antigravity-ide"],
    "antigravity ide": ["antigravity", "antigravity-ide"],
    "anti-gravity": ["antigravity", "antigravity-ide"],
    "agy": ["antigravity", "antigravity-ide"],
    "opencode": ["opencode", "ai.opencode"],
    "editor": ["antigravity", "code", "mousepad", "gedit", "nano"],
    "libreoffice": ["libreoffice"],
    "writer": ["libreoffice"],
    "vlc": ["vlc", "mpv"],
    "media player": ["vlc", "mpv"],
    "pdf": ["atril", "evince", "okular"],
    "document viewer": ["atril", "evince"],
    "autopsy": ["autopsy"],
    "task manager": ["xfce4-taskmanager", "gnome-system-monitor"],
    "wireshark": ["wireshark"],
    "burp": ["burpsuite"],
    "burpsuite": ["burpsuite"],
    "burp suite": ["burpsuite"],
    "settings": ["xfce4-settings-manager", "gnome-control-center"],
    "calculator": ["qalculate-gtk", "gnome-calculator", "galculator", "xcalc"],
}


def load_saved_settings(path: Path = CONFIG_FILE) -> dict:
    """Load persisted user settings if the config file exists."""
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {k: data[k] for k in PERSISTED_FIELDS if k in data}
    except (OSError, json.JSONDecodeError):
        pass
    return {}


@dataclass
class Config:
    """Runtime settings, overridable via environment variables and saved user config."""

    assistant_name: str = os.getenv("KVA_NAME", "Fox")
    wake_word: str = os.getenv("KVA_WAKE_WORD", "hey fox")
    stt_backend: str = os.getenv("KVA_STT_BACKEND", "auto")  # auto|faster-whisper|google|none
    whisper_model: str = os.getenv("KVA_WHISPER_MODEL", "base")
    language: str = os.getenv("KVA_LANGUAGE", "en")
    mic_index: int | None = int(os.environ["KVA_MIC_INDEX"]) if os.getenv("KVA_MIC_INDEX") else None
    tts_enabled: bool = os.getenv("KVA_TTS_ENABLED", "true").lower() in ("1", "true", "yes")
    tts_engine: str = os.getenv("KVA_TTS_ENGINE", "auto")  # auto|piper|edge-tts|espeak-ng
    tts_voice: str = os.getenv("KVA_TTS_VOICE", "en_GB-alan-medium")
    tts_speed: float = float(os.getenv("KVA_TTS_SPEED", "1.15"))
    tts_volume: int = int(os.getenv("KVA_TTS_VOLUME", "85"))
    llm_backend: str = os.getenv("KVA_LLM_BACKEND", "offline")  # offline|ollama|gemini
    ollama_url: str = os.getenv("KVA_OLLAMA_URL", "http://localhost:11434/api/generate")
    ollama_model: str = os.getenv("KVA_OLLAMA_MODEL", "qwen2.5:3b")
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("KVA_GEMINI_MODEL", "gemini-2.5-flash")
    remote_host: str = os.getenv("KVA_REMOTE_HOST", "0.0.0.0")
    remote_port: int = int(os.getenv("KVA_REMOTE_PORT", "8765"))
    remote_pin: str = os.getenv("KVA_REMOTE_PIN", "")
    dry_run: bool = False
    auto_confirm: bool = False
    config_file: Path = CONFIG_FILE
    log_dir: Path = DEFAULT_LOG_DIR
    log_file: Path = Path(os.getenv("KVA_LOG_FILE", str(DEFAULT_LOG_DIR / "fox-unified.log"))).expanduser()
    conversations_file: Path = Path(
        os.getenv("KVA_CONVERSATIONS_FILE", str(DEFAULT_LOG_DIR / "conversations.jsonl"))
    ).expanduser()
    notes_file: Path = Path(os.getenv("KVA_NOTES_FILE", str(DEFAULT_LOG_DIR / "notes.txt"))).expanduser()
    knowledge_file: Path = Path(
        os.getenv("KVA_KNOWLEDGE_FILE", str(DEFAULT_LOG_DIR / "knowledge.json"))
    ).expanduser()
    app_aliases: dict[str, list[str]] = field(default_factory=lambda: dict(DEFAULT_APP_ALIASES))
    _loaded_mtime: float = field(default=0.0, init=False, repr=False)

    def __post_init__(self) -> None:
        self._loaded_mtime = self._stat_mtime()

    def _stat_mtime(self) -> float:
        try:
            if self.config_file.exists():
                return self.config_file.stat().st_mtime
        except OSError:
            pass
        return 0.0

    def reload_if_changed(self) -> bool:
        """Hot-reload persisted user settings if config_file changed on disk."""
        mtime = self._stat_mtime()
        if mtime <= 0.0 or mtime == self._loaded_mtime:
            return False
        self._loaded_mtime = mtime
        saved = load_saved_settings(self.config_file)
        if not saved:
            return False
        for key, value in saved.items():
            setattr(self, key, value)
        return True

    @classmethod
    def from_env_and_file(cls, path: Path = CONFIG_FILE) -> Config:
        """Build Config applying saved settings unless explicitly overridden by env vars."""
        cfg = cls(config_file=path)
        saved = load_saved_settings(path)
        env_map = {
            "assistant_name": "KVA_NAME",
            "wake_word": "KVA_WAKE_WORD",
            "stt_backend": "KVA_STT_BACKEND",
            "whisper_model": "KVA_WHISPER_MODEL",
            "language": "KVA_LANGUAGE",
            "mic_index": "KVA_MIC_INDEX",
            "tts_enabled": "KVA_TTS_ENABLED",
            "tts_engine": "KVA_TTS_ENGINE",
            "tts_voice": "KVA_TTS_VOICE",
            "tts_speed": "KVA_TTS_SPEED",
            "tts_volume": "KVA_TTS_VOLUME",
            "llm_backend": "KVA_LLM_BACKEND",
            "gemini_api_key": "GEMINI_API_KEY",
            "auto_confirm": "KVA_AUTO_CONFIRM",
        }
        # Default live desktop user config to Full PC Access unless explicitly saved otherwise
        if path == CONFIG_FILE and "auto_confirm" not in saved and not os.getenv("KVA_AUTO_CONFIRM"):
            cfg.auto_confirm = True
        for key, value in saved.items():
            if not os.getenv(env_map[key]):
                setattr(cfg, key, value)
        return cfg

    def save_user_settings(self) -> bool:
        """Persist user-editable GUI settings to config_file."""
        try:
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            data = {k: getattr(self, k) for k in PERSISTED_FIELDS}
            self.config_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            self._loaded_mtime = self._stat_mtime()
            return True
        except OSError:
            return False

    def llm_status(self) -> tuple[bool, str]:
        """Return ``(ready, message)`` describing the configured AI backend."""
        backend = self.llm_backend.lower()
        if backend == "offline":
            return True, "Offline rule router active."
        if backend == "gemini":
            if not self.gemini_api_key:
                return False, "Gemini selected, but GEMINI_API_KEY is not set."
            return True, f"Gemini ready ({self.gemini_model})."
        if backend == "ollama":
            return True, f"Ollama configured ({self.ollama_model})."
        return False, f"Unknown LLM backend: {self.llm_backend}"
