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
        self._has_tts = any(
            shutil.which(bin_name) is not None
            for bin_name in ("piper", "espeak-ng", "espeak", "termux-tts-speak")
        )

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
            # 1) Prefer Piper neural TTS if installed + voice model (.onnx) is available
            piper_bin = shutil.which("piper")
            piper_model = self._find_piper_model()
            if piper_bin and piper_model:
                import os
                import tempfile

                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    wav_path = tmp.name
                try:
                    proc = subprocess.run(
                        [piper_bin, "--model", piper_model, "--output_file", wav_path],
                        input=spoken,
                        text=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=20,
                        check=False,
                    )
                    if proc.returncode == 0:
                        player = shutil.which("termux-media-player")
                        if player:
                            subprocess.run([player, "play", wav_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
                            return
                        aplay = shutil.which("aplay") or shutil.which("play-audio")
                        if aplay:
                            subprocess.run([aplay, wav_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
                            return
                finally:
                    try:
                        os.unlink(wav_path)
                    except OSError:
                        pass

            # 2) Prefer natural Android Termux:API TTS (Samsung/Google neural voice)
            if shutil.which("termux-tts-speak"):
                cmd = ["termux-tts-speak", "-r", "1.0", "-p", "1.0", spoken]
            else:
                # 3) Last-resort fallback to espeak-ng or espeak
                for binary in ("espeak-ng", "espeak"):
                    if shutil.which(binary):
                        cmd = [binary, "-v", "en-us", "-s", "155", "-p", "50", spoken]
                        break
                else:
                    return
            if wait:
                subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    check=False,
                )
            else:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
        except Exception:
            pass

    def _find_piper_model(self) -> str | None:
        import os
        from pathlib import Path

        env_model = os.getenv("KVA_PIPER_MODEL", "").strip()
        if env_model and Path(env_model).expanduser().exists():
            return str(Path(env_model).expanduser())
        piper_dir = Path("~/.local/share/piper").expanduser()
        if piper_dir.exists():
            models = sorted(piper_dir.glob("*.onnx"))
            if models:
                return str(models[0])
        return None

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
        else:
            print("[Mic] Opening Android speech recognition... speak now.")
        try:
            proc = subprocess.run(
                ["termux-speech-to-text"],
                capture_output=True,
                text=True,
                timeout=max(12, timeout + 8),
                check=False,
            )
            err = (proc.stderr or "").strip()
            text = (proc.stdout or "").strip()
            if proc.returncode != 0:
                msg = f"termux-speech-to-text failed (exit {proc.returncode}): {err or 'unknown error'}"
                if on_status:
                    on_status(msg)
                else:
                    print(f"[Mic ERROR] {msg}")
                return None
            if not text:
                if err:
                    print(f"[Mic] {err}")
                else:
                    print(
                        "[Mic] No speech returned. Check: (1) Termux:API app from F-Droid is installed, "
                        "(2) Microphone permission is ON, (3) Google/Samsung speech service is enabled."
                    )
                return None
            return text
        except subprocess.TimeoutExpired:
            print(
                "[Mic TIMEOUT] termux-speech-to-text timed out. "
                "Make sure the Termux:API companion app (F-Droid) is installed, opened once, and set to Unrestricted battery."
            )
            return None
        except OSError as exc:
            print(f"[Mic ERROR] Could not run termux-speech-to-text: {exc}")
            return None
