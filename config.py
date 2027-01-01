"""Configuration for the Kali Voice Assistant."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_APP_ALIASES: dict[str, list[str]] = {
    "terminal": ["qterminal", "xfce4-terminal", "gnome-terminal", "konsole", "xterm"],
    "browser": ["firefox-esr", "firefox", "chromium", "google-chrome"],
    "firefox": ["firefox-esr", "firefox"],
    "chrome": ["google-chrome", "chromium"],
    "files": ["thunar", "nautilus", "dolphin", "pcmanfm"],
    "file manager": ["thunar", "nautilus", "dolphin", "pcmanfm"],
    "code": ["code", "codium", "mousepad", "gedit"],
    "vs code": ["code", "codium"],
    "vscode": ["code", "codium"],
    "editor": ["mousepad", "gedit", "code", "nano"],
    "wireshark": ["wireshark"],
    "burp": ["burpsuite"],
    "burpsuite": ["burpsuite"],
    "burp suite": ["burpsuite"],
    "settings": ["xfce4-settings-manager", "gnome-control-center"],
    "calculator": ["qalculate-gtk", "gnome-calculator", "galculator", "xcalc"],
}


@dataclass
class Config:
    """Runtime settings, overridable via environment variables."""

    assistant_name: str = os.getenv("KVA_NAME", "Fox")
    wake_word: str = os.getenv("KVA_WAKE_WORD", "hey fox")
    stt_backend: str = os.getenv("KVA_STT_BACKEND", "auto")  # auto|faster-whisper|google|none
    whisper_model: str = os.getenv("KVA_WHISPER_MODEL", "base")
    language: str = os.getenv("KVA_LANGUAGE", "en")
    mic_index: int | None = int(os.environ["KVA_MIC_INDEX"]) if os.getenv("KVA_MIC_INDEX") else None
    tts_enabled: bool = os.getenv("KVA_TTS_ENABLED", "true").lower() in ("1", "true", "yes")
    llm_backend: str = os.getenv("KVA_LLM_BACKEND", "offline")  # offline|ollama|gemini
    ollama_url: str = os.getenv("KVA_OLLAMA_URL", "http://localhost:11434/api/generate")
    ollama_model: str = os.getenv("KVA_OLLAMA_MODEL", "llama3.2:3b")
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("KVA_GEMINI_MODEL", "gemini-2.5-flash")
    remote_host: str = os.getenv("KVA_REMOTE_HOST", "0.0.0.0")
    remote_port: int = int(os.getenv("KVA_REMOTE_PORT", "8765"))
    remote_pin: str = os.getenv("KVA_REMOTE_PIN", "")
    dry_run: bool = False
    auto_confirm: bool = False
    log_file: Path = Path(os.getenv("KVA_LOG_FILE", "~/.local/state/kali-voice-assistant.log")).expanduser()
    app_aliases: dict[str, list[str]] = field(default_factory=lambda: dict(DEFAULT_APP_ALIASES))
