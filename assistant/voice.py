"""Voice input (STT), offline wake-word detection, and spoken feedback (TTS)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from typing import Callable

from config import Config


def match_wake_word(text: str, wake_word: str = "hey fox") -> tuple[bool, str]:
    """Check if an utterance starts with (or contains) the wake word.

    Returns ``(matched, remainder_command)``.
    Example: ``("Hey Fox, open terminal", "hey fox") -> (True, "open terminal")``.
    """
    raw = text.strip()
    if not raw:
        return False, ""

    target = re.sub(r"\s+", " ", wake_word.strip().lower())
    candidates = [target]
    # Common phonetic/STT variations for "fox"
    if "fox" in target:
        for alt in (
            "hey fox", "ok fox", "okay fox", "hi fox",
            "hey folks", "hey vox", "hey fawks",
            "fox",
        ):
            if alt not in candidates:
                candidates.append(alt)
    # Common phonetic/STT variations for "kali"
    if "kali" in target:
        for alt in (
            "hey kali", "ok kali", "okay kali", "hi kali",
            "hey cali", "ok cali", "okay cali", "hi cali",
            "hey carly", "kali", "cali",
        ):
            if alt not in candidates:
                candidates.append(alt)

    # Sort longest first so "hey kali" matches before bare "kali"
    candidates.sort(key=len, reverse=True)
    for phrase in candidates:
        pattern = re.compile(rf"^\s*{re.escape(phrase)}[\s,.:;!?-]*(.*)$", re.IGNORECASE)
        m = pattern.match(raw)
        if m:
            return True, m.group(1).strip()

    # Also match if preceded by a short filler word like "um hey kali ..."
    for phrase in candidates:
        if len(phrase.split()) >= 2:
            pattern = re.compile(rf"\b{re.escape(phrase)}[\s,.:;!?-]*(.*)$", re.IGNORECASE)
            m = pattern.search(raw)
            if m:
                return True, m.group(1).strip()

    return False, ""


class VoiceIO:
    """Handles push-to-talk, offline wake-word listening, STT, and TTS."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._tts_cmd = self._detect_tts()
        self._whisper_model = None
        self._loaded_model_name: str | None = None
        self._whisper_lock = threading.Lock()
        self._mic_lock = threading.Lock()

    def _detect_tts(self) -> list[str] | None:
        if not self.config.tts_enabled:
            return None
        for binary in ("espeak-ng", "espeak"):
            if shutil.which(binary):
                return [binary, "-s", "165"]
        return None

    def set_tts_enabled(self, enabled: bool) -> None:
        self.config.tts_enabled = enabled
        self._tts_cmd = self._detect_tts() if enabled else None

    def speak(self, text: str) -> None:
        """Print text and optionally read it aloud with espeak-ng/espeak."""
        print(f"[{self.config.assistant_name}] {text}")
        if not self._tts_cmd:
            return
        spoken = text.splitlines()[0] if "\n" in text else text
        if len(spoken) > 240:
            spoken = spoken[:240]
        try:
            subprocess.Popen(
                [*self._tts_cmd, spoken],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass

    def has_microphone_stack(self) -> bool:
        try:
            import speech_recognition  # noqa: F401
            return True
        except ImportError:
            return False

    def has_faster_whisper(self) -> bool:
        try:
            import faster_whisper  # noqa: F401
            return True
        except ImportError:
            return False

    def _get_whisper_model(self):
        with self._whisper_lock:
            if self._whisper_model is None or self._loaded_model_name != self.config.whisper_model:
                from faster_whisper import WhisperModel

                self._whisper_model = WhisperModel(
                    self.config.whisper_model,
                    device="cpu",
                    compute_type="int8",
                )
                self._loaded_model_name = self.config.whisper_model
            return self._whisper_model

    def preload_model(self, on_status: Callable[[str], None] | None = None) -> tuple[bool, str]:
        """Pre-load the local faster-whisper model (useful for offline readiness)."""
        if not self.has_faster_whisper():
            return False, "faster-whisper is not installed."
        try:
            if on_status:
                on_status(f"Loading Whisper '{self.config.whisper_model}' model...")
            self._get_whisper_model()
            return True, f"Offline Whisper model '{self.config.whisper_model}' is ready."
        except Exception as exc:
            return False, f"Failed to load Whisper model: {exc}"

    def listen_once(
        self,
        *,
        timeout: int = 6,
        phrase_time_limit: int = 12,
        on_status: Callable[[str], None] | None = None,
        ambient_duration: float = 0.35,
    ) -> str | None:
        """Capture and transcribe a single utterance from the microphone."""
        try:
            import speech_recognition as sr
        except ImportError:
            msg = "Voice dependencies aren't installed yet. Run `./install_kali.sh` or use `--text` mode."
            if on_status:
                on_status(msg)
            else:
                self.speak(msg)
            return None

        if not self._mic_lock.acquire(blocking=False):
            return None

        try:
            recognizer = sr.Recognizer()
            recognizer.dynamic_energy_threshold = True
            with sr.Microphone() as source:
                if ambient_duration > 0:
                    if on_status:
                        on_status("Calibrating mic...")
                    recognizer.adjust_for_ambient_noise(source, duration=ambient_duration)
                if on_status:
                    on_status("Listening...")
                audio = recognizer.listen(
                    source,
                    timeout=timeout,
                    phrase_time_limit=phrase_time_limit,
                )
            if on_status:
                on_status("Transcribing...")
            return self._transcribe(recognizer, audio)
        except sr.WaitTimeoutError:
            return None
        except OSError as exc:
            if on_status:
                on_status(f"Mic error: {exc}")
            else:
                self.speak(f"Microphone error: {exc}. Try `--text` mode.")
            return None
        finally:
            self._mic_lock.release()

    def _transcribe(self, recognizer, audio) -> str | None:
        backend = self.config.stt_backend.lower()

        if backend in ("auto", "faster-whisper"):
            try:
                model = self._get_whisper_model()
                wav_bytes = audio.get_wav_data()
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    tmp.write(wav_bytes)
                    tmp_path = tmp.name
                try:
                    segments, _info = model.transcribe(tmp_path, vad_filter=True)
                    text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
                finally:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                if text:
                    return text
            except Exception as exc:
                if backend == "faster-whisper":
                    self.speak(f"Local faster-whisper transcription failed: {exc}")
                    return None

        if backend in ("auto", "google"):
            try:
                return recognizer.recognize_google(audio).strip()
            except Exception:
                return None

        return None


class WakeWordListener:
    """Background listener that continuously waits for the wake word (e.g. 'Hey Kali')."""

    def __init__(
        self,
        voice: VoiceIO,
        *,
        on_command: Callable[[str], None],
        on_status: Callable[[str], None] | None = None,
        on_wake: Callable[[], None] | None = None,
    ) -> None:
        self.voice = voice
        self.on_command = on_command
        self.on_status = on_status or (lambda _s: None)
        self.on_wake = on_wake or (lambda: None)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> tuple[bool, str]:
        if self.is_running:
            return True, "Wake-word listener already running."
        if not self.voice.has_microphone_stack():
            return False, "Microphone libraries missing. Run `./install_kali.sh` first."
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="kali-wake-listener", daemon=True)
        self._thread.start()
        return True, f"Listening for '{self.voice.config.wake_word}'..."

    def stop(self) -> None:
        self._stop_event.set()
        self.on_status("Idle")

    def _loop(self) -> None:
        wake = self.voice.config.wake_word
        self.on_status(f"Wake mode: say '{wake}'")
        first_calibration = True
        while not self._stop_event.is_set():
            text = self.voice.listen_once(
                timeout=3,
                phrase_time_limit=6,
                ambient_duration=0.4 if first_calibration else 0.0,
                on_status=lambda _s: None,
            )
            first_calibration = False
            if self._stop_event.is_set():
                break
            if not text:
                continue

            matched, remainder = match_wake_word(text, self.voice.config.wake_word)
            if not matched:
                continue

            self.on_wake()
            if remainder:
                self.on_status(f"Heard: {remainder}")
                self.on_command(remainder)
                self.on_status(f"Wake mode: say '{self.voice.config.wake_word}'")
                continue

            # User said just the wake word — ask for the command next
            self.voice.speak("Yes, I'm listening.")
            self.on_status("Awake — speak your command...")
            follow_up = self.voice.listen_once(
                timeout=6,
                phrase_time_limit=12,
                ambient_duration=0.0,
                on_status=self.on_status,
            )
            if self._stop_event.is_set():
                break
            if follow_up:
                self.on_command(follow_up)
            else:
                self.on_status("No command heard.")
            self.on_status(f"Wake mode: say '{self.voice.config.wake_word}'")
