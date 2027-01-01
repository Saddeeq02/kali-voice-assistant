"""Native Android voice I/O using Termux:API (crisp built-in STT & TTS, zero compiling)."""

from __future__ import annotations

import shutil
import subprocess
from typing import Callable

from config import Config


class TermuxVoiceIO:
    """Uses Android's built-in speech recognizer and TTS via Termux:API."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._has_stt = shutil.which("termux-speech-to-text") is not None
        self._has_tts = shutil.which("termux-tts-speak") is not None

    def set_tts_enabled(self, enabled: bool) -> None:
        self.config.tts_enabled = enabled

    def is_speaking(self) -> bool:
        return False

    def has_microphone_stack(self) -> bool:
        return self._has_stt

    def has_faster_whisper(self) -> bool:
        return False

    def preload_model(self, on_status: Callable[[str], None] | None = None) -> tuple[bool, str]:
        if on_status:
            on_status("Android uses built-in speech engine.")
        return True, "Android uses native Termux speech-to-text (no model download needed)."

    def _show_popup(self, text: str, *, title: str = "FOX") -> None:
        if not shutil.which("termux-notification"):
            return
        body = (text or "").splitlines()[0].strip()[:96]
        if not body:
            return
        try:
            subprocess.Popen(
                [
                    "termux-notification",
                    "--id", "fox-hud",
                    "--title", f"[{title.upper()}]",
                    "--content", f"> {body}",
                    "--priority", "low",
                    "--alert-once",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    def speak(self, text: str, *, wait: bool = False) -> None:
        print(f"[{self.config.assistant_name}] {text}")
        self._show_popup(text, title=f"{self.config.assistant_name} // Status")
        if not self.config.tts_enabled or not self._has_tts:
            return
        spoken = text.splitlines()[0] if "\n" in text else text
        spoken = spoken.strip()[:220]
        if not spoken:
            return
        try:
            if wait:
                subprocess.run(
                    ["termux-tts-speak", "-r", "1.0", spoken],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    check=False,
                )
            else:
                subprocess.Popen(
                    ["termux-tts-speak", "-r", "1.0", spoken],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception:
            pass

    def listen_once(
        self,
        *,
        timeout: int = 10,
        phrase_time_limit: int = 12,
        on_status: Callable[[str], None] | None = None,
        ambient_duration: float = 0.0,
    ) -> str | None:
        del phrase_time_limit, ambient_duration
        if not self._has_stt:
            msg = "termux-speech-to-text not found. Run `pkg install termux-api` + install Termux:API app."
            if on_status:
                on_status(msg)
            else:
                self.speak(msg)
            return None
        if on_status:
            on_status("Listening (Android mic)...")
        try:
            proc = subprocess.run(
                ["termux-speech-to-text"],
                capture_output=True,
                text=True,
                timeout=max(10, timeout + 5),
                check=False,
            )
            text = (proc.stdout or "").strip()
            return text or None
        except subprocess.TimeoutExpired:
            return None
        except OSError:
            return None
