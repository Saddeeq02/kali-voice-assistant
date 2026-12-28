"""Voice input (STT), offline wake-word detection, and spoken feedback (TTS)."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Callable

from config import Config


WHISPER_INITIAL_PROMPT = (
    "Hey Fox, open terminal, open Firefox, open Wireshark, open Burp Suite, "
    "system status, network info, battery status, what is my IP, what time is it, "
    "volume up, volume down, set volume to 50, mute, unmute, brightness 70, "
    "play, pause, next track, take a screenshot, list files, ping 8.8.8.8, "
    "lock screen, sleep, reboot, shutdown, run command."
)


@contextlib.contextmanager
def _suppress_alsa_stderr():
    """Temporarily silence noisy ALSA/JACK C-library warnings on stderr."""
    try:
        stderr_fd = 2
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        saved_fd = os.dup(stderr_fd)
        os.dup2(devnull_fd, stderr_fd)
        os.close(devnull_fd)
    except OSError:
        yield
        return
    try:
        yield
    finally:
        try:
            os.dup2(saved_fd, stderr_fd)
            os.close(saved_fd)
        except OSError:
            pass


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
    if "fox" in target:
        for alt in (
            "hey fox", "ok fox", "okay fox", "hi fox",
            "hey folks", "hey vox", "hey fawks",
            "fox",
        ):
            if alt not in candidates:
                candidates.append(alt)
    if "kali" in target:
        for alt in (
            "hey kali", "ok kali", "okay kali", "hi kali",
            "hey cali", "ok cali", "okay cali", "hi cali",
            "hey carly", "kali", "cali",
        ):
            if alt not in candidates:
                candidates.append(alt)

    candidates.sort(key=len, reverse=True)
    for phrase in candidates:
        pattern = re.compile(rf"^\s*{re.escape(phrase)}[\s,.:;!?-]*(.*)$", re.IGNORECASE)
        m = pattern.match(raw)
        if m:
            return True, m.group(1).strip()

    for phrase in candidates:
        if len(phrase.split()) >= 2:
            pattern = re.compile(rf"\b{re.escape(phrase)}[\s,.:;!?-]*(.*)$", re.IGNORECASE)
            m = pattern.search(raw)
            if m:
                return True, m.group(1).strip()

    return False, ""


def list_microphones() -> list[tuple[int, str]]:
    """Return available microphone ``(index, name)`` pairs via SpeechRecognition."""
    try:
        import speech_recognition as sr
    except ImportError:
        return []
    with _suppress_alsa_stderr():
        names = sr.Microphone.list_microphone_names()
    return list(enumerate(names))


class VoiceIO:
    """Handles push-to-talk, offline wake-word listening, STT, and clear non-overlapping TTS."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._tts_cmd = self._detect_tts()
        self._tts_proc: subprocess.Popen | None = None
        self._tts_lock = threading.Lock()
        self._speaking_until: float = 0.0
        self._whisper_model = None
        self._loaded_model_name: str | None = None
        self._whisper_lock = threading.Lock()
        self._mic_lock = threading.Lock()

    def _detect_tts(self) -> list[str] | None:
        if not self.config.tts_enabled:
            return None
        if shutil.which("spd-say"):
            return ["spd-say", "-r", "-10", "-p", "0", "--wait"]
        if shutil.which("espeak-ng"):
            return ["espeak-ng", "-v", "en-us+f3", "-s", "148", "-p", "48", "-a", "150"]
        if shutil.which("espeak"):
            return ["espeak", "-v", "en-us+f3", "-s", "148", "-p", "48", "-a", "150"]
        return None

    def set_tts_enabled(self, enabled: bool) -> None:
        self.config.tts_enabled = enabled
        self._tts_cmd = self._detect_tts() if enabled else None

    def _stop_current_speech(self) -> None:
        if self._tts_proc is not None and self._tts_proc.poll() is None:
            try:
                self._tts_proc.terminate()
                self._tts_proc.wait(timeout=0.5)
            except Exception:
                try:
                    self._tts_proc.kill()
                except Exception:
                    pass
        self._tts_proc = None

    def speak(self, text: str, *, wait: bool = False) -> None:
        """Print text and read it aloud cleanly without overlapping previous speech."""
        print(f"[{self.config.assistant_name}] {text}")
        if not self._tts_cmd:
            return
        spoken = text.splitlines()[0] if "\n" in text else text
        spoken = re.sub(r"\s+", " ", spoken).strip()
        if not spoken:
            return
        if len(spoken) > 220:
            spoken = spoken[:220]

        def _play() -> None:
            with self._tts_lock:
                self._stop_current_speech()
                # Estimate duration so wake listener ignores Fox's own voice
                est_sec = max(1.0, len(spoken.split()) / 2.2)
                self._speaking_until = time.monotonic() + est_sec
                try:
                    self._tts_proc = subprocess.Popen(
                        [*self._tts_cmd, spoken],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    self._tts_proc.wait(timeout=20)
                except Exception:
                    self._stop_current_speech()
                finally:
                    self._speaking_until = time.monotonic() + 0.3

        if wait:
            _play()
        else:
            threading.Thread(target=_play, daemon=True).start()

    def is_speaking(self) -> bool:
        return time.monotonic() < self._speaking_until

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

    def _open_mic(self, sr):
        idx = self.config.mic_index
        try:
            return sr.Microphone(device_index=idx, sample_rate=16000)
        except Exception:
            return sr.Microphone(device_index=idx)

    def listen_once(
        self,
        *,
        timeout: int = 6,
        phrase_time_limit: int = 10,
        on_status: Callable[[str], None] | None = None,
        ambient_duration: float = 0.5,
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
            recognizer.pause_threshold = 0.7
            recognizer.non_speaking_duration = 0.4
            with _suppress_alsa_stderr():
                mic = self._open_mic(sr)
                with mic as source:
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
                self.speak(f"Microphone error: {exc}. Try `--list-mics` or `--text` mode.")
            return None
        finally:
            self._mic_lock.release()

    def _transcribe(self, recognizer, audio) -> str | None:
        backend = self.config.stt_backend.lower()

        if backend in ("auto", "faster-whisper"):
            try:
                model = self._get_whisper_model()
                wav_bytes = audio.get_wav_data(convert_rate=16000, convert_width=2)
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    tmp.write(wav_bytes)
                    tmp_path = tmp.name
                try:
                    segments, _info = model.transcribe(
                        tmp_path,
                        language=self.config.language or "en",
                        beam_size=5,
                        vad_filter=False,
                        condition_on_previous_text=False,
                        initial_prompt=WHISPER_INITIAL_PROMPT,
                    )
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
                return recognizer.recognize_google(audio, language=self.config.language or "en-US").strip()
            except Exception:
                return None

        return None


class WakeWordListener:
    """Background listener that continuously waits for the wake word (e.g. 'Hey Fox')."""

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
        self._thread = threading.Thread(target=self._loop, name="fox-wake-listener", daemon=True)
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
            # Don't listen while Fox is speaking so it doesn't trigger itself
            if self.voice.is_speaking():
                time.sleep(0.15)
                continue

            text = self.voice.listen_once(
                timeout=3,
                phrase_time_limit=6,
                ambient_duration=0.6 if first_calibration else 0.0,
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

            self.voice.speak("Yes, I'm listening.", wait=True)
            self.on_status("Awake — speak your command...")
            follow_up = self.voice.listen_once(
                timeout=6,
                phrase_time_limit=10,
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
