"""Voice input (PipeWire streaming + adaptive speech-band VAD), wake-word detection, and neural TTS."""

from __future__ import annotations

import array
import collections
import contextlib
import difflib
import hashlib
import math
import os
import queue
import random
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from config import Config


WHISPER_INITIAL_PROMPT = (
    "Hey Fox, open terminal, open Antigravity, check my Antigravity, open WhatsApp Web, "
    "open Firefox, open Google Chrome, open Wireshark, open Burp Suite, inspect yourself, "
    "learn from your logs, system status, network info, wifi status, battery status, "
    "what is my IP, copy my IP, what time is it, volume up, volume down, set volume to 50, "
    "mute, unmute, brightness 70, play, pause, next track, take a screenshot, read clipboard, "
    "show notes, set timer for 5 minutes, explore my system, what have you learned, "
    "sankara pos, solunex, kali-voice-assistant, list files, read file, edit file, delete file, lock screen."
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
            "hey fox", "ok fox", "okay fox", "hi fox", "hello fox",
            "hay fox", "hey folks", "hi folks", "ok folks", "okay folks",
            "a folks", "hey vox", "hey fawks", "hey fax", "hey foxy",
            "hey box", "hey fucks", "hey socks", "hey rocks", "hey docks",
            "hey locks", "hey force", "hey forks", "hey frogs", "hey bucks",
            "a fox", "say fox", "play fox", "pay fox", "xbox",
            "fox you're up", "fox you up", "fox are you up", "are you up fox",
            "you up fox", "fox are you there", "are you there fox",
            "hey fox you're up", "fox wake up", "wake up fox",
            "fox",
        ):
            if alt not in candidates:
                candidates.append(alt)
    if "kali" in target:
        for alt in (
            "hey kali", "ok kali", "okay kali", "hi kali",
            "hey cali", "ok cali", "okay cali", "hi cali",
            "hey carly", "wake up kali", "kali", "cali",
        ):
            if alt not in candidates:
                candidates.append(alt)
    for generic in ("wake up", "awaken"):
        if generic not in candidates:
            candidates.append(generic)

    candidates.sort(key=len, reverse=True)
    for phrase in candidates:
        if len(phrase.split()) == 1:
            pattern = re.compile(rf"^\s*{re.escape(phrase)}(?:[\s,.:;!?-]+(.*)|$)", re.IGNORECASE)
        else:
            pattern = re.compile(rf"^\s*{re.escape(phrase)}[\s,.:;!?-]*(.*)$", re.IGNORECASE)
        m = pattern.match(raw)
        if m:
            return True, (m.group(1) or "").strip()

    for phrase in candidates:
        if len(phrase.split()) >= 2:
            pattern = re.compile(rf"\b{re.escape(phrase)}[\s,.:;!?-]*(.*)$", re.IGNORECASE)
            m = pattern.search(raw)
            if m:
                return True, m.group(1).strip()

    # Fallback: "hey/hi/ok/okay <close match to target name>" (e.g. "hey foks")
    words = raw.split()
    name_part = target.split()[-1] if target else ""
    if name_part and len(words) >= 2:
        greeting = re.sub(r"[^a-z]", "", words[0].lower())
        second = re.sub(r"[^a-z]", "", words[1].lower())
        if greeting in ("hey", "hi", "ok", "okay", "a", "he"):
            import difflib

            if second and difflib.SequenceMatcher(None, second, name_part).ratio() >= 0.55:
                remainder = " ".join(words[2:]).lstrip(" ,.:;!?-")
                return True, remainder

    return False, ""


POPULAR_EDGE_VOICES = [
    "en-GB-RyanNeural",
    "en-GB-SoniaNeural",
    "en-US-AndrewNeural",
    "en-US-AriaNeural",
]


def list_available_voices() -> list[str]:
    """Return local Piper .onnx voice names plus popular edge-tts voices."""
    voices: list[str] = []
    voice_dir = Path("~/.local/share/piper-voices").expanduser()
    if voice_dir.exists():
        for onnx in sorted(voice_dir.glob("*.onnx")):
            if onnx.stat().st_size > 1_000_000:
                voices.append(onnx.stem)
    for ev in POPULAR_EDGE_VOICES:
        if ev not in voices:
            voices.append(ev)
    return voices


class DCBlockerFilter:
    """Stateful 1st-order ~120 Hz high-pass filter eliminating DC & sub-Hz codec drift."""

    def __init__(self, alpha: float = 0.955) -> None:
        self.alpha = alpha
        self.prev_x = 0.0
        self.prev_y = 0.0

    def reset(self) -> None:
        self.prev_x = 0.0
        self.prev_y = 0.0

    def process_frame(self, raw_pcm: bytes) -> tuple[bytes, float]:
        """Filter a 16-bit mono PCM frame and return ``(clean_pcm, vocal_band_rms)``."""
        samples = array.array("h")
        samples.frombytes(raw_pcm[: (len(raw_pcm) // 2) * 2])
        n = len(samples)
        if n == 0:
            return raw_pcm, 0.0

        alpha = self.alpha
        px = self.prev_x
        py = self.prev_y
        out = array.array("h", [0] * n)
        sum_sq = 0.0
        for i in range(n):
            x = float(samples[i])
            y = alpha * (py + x - px)
            px = x
            py = y
            yi = 32767 if y > 32767.0 else (-32768 if y < -32768.0 else int(y))
            out[i] = yi
            sum_sq += y * y
        self.prev_x = px
        self.prev_y = py

        # Refine vocal-band RMS (180-3600 Hz) via numpy FFT when available so fan hiss doesn't false-trigger
        try:
            import numpy as np

            arr = np.frombuffer(out.tobytes(), dtype=np.int16).astype(np.float32)
            spec = np.fft.rfft(arr)
            # At 16 kHz and n=480 (30 ms), 1 bin = 33.33 Hz -> bins 5..108 = 166..3600 Hz
            lo = max(1, int(round(170.0 * n / 16000.0)))
            hi = min(spec.size, int(round(3600.0 * n / 16000.0)) + 1)
            if hi > lo:
                # Parseval's theorem for one-sided rfft
                mag_sq = float(np.sum(np.abs(spec[lo:hi]) ** 2)) * 2.0 / (n * n)
                return out.tobytes(), math.sqrt(max(0.0, mag_sq))
        except Exception:
            pass

        return out.tobytes(), math.sqrt(sum_sq / n)


def clean_audio_pcm(raw_pcm: bytes, sample_rate: int = 16000) -> bytes:
    """Remove DC/infrasonic drift and gently normalize quiet speech without distorting consonants."""
    if not raw_pcm:
        return raw_pcm
    filt = DCBlockerFilter(alpha=0.955)
    filtered, _rms = filt.process_frame(raw_pcm)
    try:
        import numpy as np

        samples = np.frombuffer(filtered, dtype=np.int16).astype(np.float32)
        if samples.size == 0:
            return filtered
        samples = samples - float(np.mean(samples))
        peak = float(np.max(np.abs(samples)))
        if 80.0 < peak < 14000.0:
            samples = samples * (18500.0 / peak)
        return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()
    except ImportError:
        return filtered


def pick_best_google_transcript(result, wake_word: str = "hey fox") -> str | None:
    """Pick the best alternative from Google STT `show_all=True` output."""
    if isinstance(result, str):
        return result.strip() or None
    if not isinstance(result, dict):
        return None
    alts = result.get("alternative") or []
    if not isinstance(alts, list) or not alts:
        return None
    best_text = ""
    best_score = -1.0
    for idx, alt in enumerate(alts[:5]):
        if not isinstance(alt, dict):
            continue
        text = str(alt.get("transcript") or "").strip()
        if not text:
            continue
        conf = float(alt.get("confidence", 0.7 - idx * 0.08))
        matched, _ = match_wake_word(text, wake_word)
        bonus = 0.25 if matched else 0.0
        if wake_word.strip().lower() in text.lower():
            bonus += 0.10
        score = conf + bonus
        if score > best_score:
            best_score = score
            best_text = text
    return best_text or None


def list_microphones() -> list[tuple[int, str]]:
    """Return available microphone ``(index, name)`` pairs via PipeWire/Pulse or SpeechRecognition."""
    if shutil.which("pactl"):
        try:
            proc = subprocess.run(
                ["pactl", "list", "short", "sources"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                out: list[tuple[int, str]] = []
                for line in proc.stdout.splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2 and not parts[1].endswith(".monitor"):
                        idx = int(parts[0]) if parts[0].isdigit() else len(out)
                        out.append((idx, parts[1]))
                if out:
                    return out
        except Exception:
            pass
    try:
        import speech_recognition as sr
    except ImportError:
        return []
    with _suppress_alsa_stderr():
        names = sr.Microphone.list_microphone_names()
    return list(enumerate(names))


_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "\U00002300-\U000023FF"
    "\U00002B00-\U00002BFF"
    "\U0000FE0F"
    "\U0000200D"
    "\U0001F900-\U0001F9FF"
    "]+",
    flags=re.UNICODE,
)


def strip_emojis(text: str) -> str:
    """Remove emojis and pictographs so TTS reads only clean text."""
    return re.sub(r"\s+", " ", _EMOJI_RE.sub(" ", text)).strip()


STOP_INTERRUPT_WORDS: set[str] = {
    "stop",
    "stop talking",
    "quiet",
    "be quiet",
    "silence",
    "shut up",
    "enough",
    "that's enough",
    "thats enough",
    "cancel",
    "mute yourself",
    "hush",
    "ok stop",
    "okay stop",
}

HOLD_INTERRUPT_WORDS: set[str] = {
    "wait",
    "hold on",
    "hang on",
    "one second",
    "one sec",
    "listen",
    "excuse me",
}


_NEVER_ECHO_PHRASES: set[str] = (
    STOP_INTERRUPT_WORDS
    | HOLD_INTERRUPT_WORDS
    | {
        "yes",
        "yeah",
        "yep",
        "no",
        "nope",
        "read",
        "read it",
        "yes read it",
        "please read",
        "ignore",
        "ignore it",
        "skip",
        "dismiss",
    }
)


def _is_self_echo(heard: str, spoken_text: str) -> bool:
    """Return True if a barge-in transcript is Fox's own TTS bleeding into the mic (including Whisper mishearings)."""
    h_clean = re.sub(r"[^a-z0-9\s']", " ", (heard or "").lower())
    h_clean = re.sub(r"\s+", " ", h_clean).strip()
    s_clean = re.sub(r"[^a-z0-9\s']", " ", (spoken_text or "").lower())
    s_clean = re.sub(r"\s+", " ", s_clean).strip()
    if not h_clean or not s_clean:
        return False
    if h_clean in _NEVER_ECHO_PHRASES:
        return False
    matched_wake, rem = match_wake_word(h_clean)
    if matched_wake:
        rem_norm = re.sub(r"\s+", " ", rem).strip()
        if not rem_norm or rem_norm in _NEVER_ECHO_PHRASES:
            return False
        # Explicit "Hey Fox <short command>" where command is not part of spoken_text
        if len(rem_norm.split()) <= 5 and rem_norm not in s_clean:
            return False

    h_words = h_clean.split()
    s_words = s_clean.split()
    if len(h_words) < 2 or not s_words:
        return False
    if " ".join(h_words) in " ".join(s_words):
        return True

    # Exact word-set overlap
    s_vocab = set(s_words)
    overlap = sum(1 for w in h_words if w in s_vocab)
    if len(h_words) >= 3 and (overlap / len(h_words)) >= 0.65:
        return True

    # Distinctive long-word echo (e.g., Whisper catching 'temporary', 'resolution', 'engine', 'config')
    distinctive_s = {w for w in s_words if len(w) >= 6}
    distinctive_hits = sum(
        1
        for hw in h_words
        if len(hw) >= 5 and any(difflib.SequenceMatcher(None, hw, sw).ratio() >= 0.78 for sw in distinctive_s)
    )
    if distinctive_hits >= 2 and len(h_words) >= 4:
        return True

    # Fuzzy phonetic similarity against full spoken text and equal-length sliding windows
    if len(h_words) >= 4 or len(h_clean) >= 22:
        if difflib.SequenceMatcher(None, h_clean, s_clean).ratio() >= 0.42:
            return True
        win = min(len(s_words), max(len(h_words) + 2, 4))
        for i in range(0, max(1, len(s_words) - win + 1)):
            chunk_str = " ".join(s_words[i : i + win])
            if difflib.SequenceMatcher(None, h_clean, chunk_str).ratio() >= 0.48:
                return True
    return False


def classify_interrupt_utterance(text: str, wake_word: str = "hey fox") -> tuple[str, str]:
    """Classify a barge-in utterance into ('stop'|'hold'|'command', cleaned_text)."""
    raw = (text or "").strip()
    if not raw:
        return "stop", ""
    matched, remainder = match_wake_word(raw, wake_word)
    candidate = remainder.strip() if matched else raw
    if matched and not candidate:
        return "hold", ""
    low = re.sub(r"[?!.,]+$", "", candidate.lower()).strip()
    low = re.sub(r"^(?:please|fox|hey)\s+", "", low).strip()
    if not low or low in STOP_INTERRUPT_WORDS:
        return "stop", ""
    if low in HOLD_INTERRUPT_WORDS:
        return "hold", ""
    return "command", candidate


def _ensure_pipewire_aec() -> tuple[str, str]:
    """Load non-intrusive PipeWire WebRTC echo-cancel virtual source/sink if available.

    Preserves the user's global @DEFAULT_SINK@ and @DEFAULT_SOURCE@ while routing Fox's
    own TTS through `fox_ec_sink` and mic capture through `fox_ec_source` so WebRTC AEC
    subtracts Fox's speaker audio in C++ before VAD/STT sees it.
    """
    if not shutil.which("pactl"):
        return "@DEFAULT_SOURCE@", ""
    try:
        srcs = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=2, check=False)
        sinks = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True, timeout=2, check=False)
        if "fox_ec_source" in srcs.stdout and "fox_ec_sink" in sinks.stdout:
            return "fox_ec_source", "fox_ec_sink"

        orig_sink = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=2, check=False).stdout.strip()
        orig_src = subprocess.run(["pactl", "get-default-source"], capture_output=True, text=True, timeout=2, check=False).stdout.strip()
        load = subprocess.run(
            [
                "pactl",
                "load-module",
                "module-echo-cancel",
                "source_name=fox_ec_source",
                "sink_name=fox_ec_sink",
                "aec_method=webrtc",
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if orig_sink and orig_sink != "fox_ec_sink":
            subprocess.run(["pactl", "set-default-sink", orig_sink], capture_output=True, timeout=2, check=False)
        if orig_src and orig_src != "fox_ec_source":
            subprocess.run(["pactl", "set-default-source", orig_src], capture_output=True, timeout=2, check=False)

        if load.returncode == 0:
            srcs2 = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=2, check=False)
            sinks2 = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True, timeout=2, check=False)
            if "fox_ec_source" in srcs2.stdout and "fox_ec_sink" in sinks2.stdout:
                print("[Mic] PipeWire WebRTC echo-cancellation active (fox_ec_source / fox_ec_sink)")
                return "fox_ec_source", "fox_ec_sink"
    except Exception:
        pass
    return "@DEFAULT_SOURCE@", ""


class _PipeWireAudioStream:
    """Continuous shared 16 kHz mono capture via PipeWire/Pulse `parecord` with pre-roll & AC-VAD."""

    SAMPLE_RATE = 16000
    FRAME_MS = 30
    FRAME_SAMPLES = (SAMPLE_RATE * FRAME_MS) // 1000  # 480 samples
    FRAME_BYTES = FRAME_SAMPLES * 2  # 960 bytes

    def __init__(self, source_name: str = "@DEFAULT_SOURCE@") -> None:
        self.source_name = source_name
        self._proc: subprocess.Popen | None = None
        self._frames: queue.Queue[tuple[bytes, float]] = queue.Queue(maxsize=120)
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=12)  # 360 ms pre-roll
        self._reader_thread: threading.Thread | None = None
        self._stop_ev = threading.Event()
        self._filter = DCBlockerFilter(alpha=0.955)
        self.noise_floor: float = 280.0
        self._floor_initialized = False
        self._lock = threading.Lock()
        self.level_cb: Callable[[float], None] | None = None

    @staticmethod
    def is_supported() -> bool:
        return shutil.which("parecord") is not None

    def ensure_running(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            if not self.is_supported():
                return False
            self._stop_ev.clear()
            self._filter.reset()
            cmd = [
                "parecord",
                "--raw",
                "-d",
                self.source_name,
                f"--rate={self.SAMPLE_RATE}",
                "--channels=1",
                "--format=s16le",
                f"--latency-msec={self.FRAME_MS}",
            ]
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=self.FRAME_BYTES * 2,
                )
            except OSError:
                self._proc = None
                return False

            self._reader_thread = threading.Thread(
                target=self._reader_loop,
                args=(self._proc,),
                name="fox-pipewire-capture",
                daemon=True,
            )
            self._reader_thread.start()
            return True

    def _reader_loop(self, proc: subprocess.Popen) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        # Discard initial 150 ms codec settle
        try:
            stdout.read(self.FRAME_BYTES * 5)
        except Exception:
            return

        init_samples: list[float] = []
        while not self._stop_ev.is_set() and proc.poll() is None:
            try:
                chunk = stdout.read(self.FRAME_BYTES)
            except Exception:
                break
            if not chunk or len(chunk) < self.FRAME_BYTES:
                break
            clean_pcm, vocal_rms = self._filter.process_frame(chunk)
            if not self._floor_initialized:
                init_samples.append(vocal_rms)
                if len(init_samples) >= 15:
                    init_samples.sort()
                    # 20th-percentile valley tracks true background floor even if user speaks at startup
                    valley = init_samples[max(0, len(init_samples) // 5)]
                    self.noise_floor = max(90.0, min(valley, 2200.0))
                    self._floor_initialized = True
                    print(f"[Mic] PipeWire stream ready (vocal noise_floor={self.noise_floor:.0f})")

            if self._frames.full():
                try:
                    old_pcm, _ = self._frames.get_nowait()
                    self._preroll.append(old_pcm)
                except queue.Empty:
                    pass
            try:
                self._frames.put_nowait((clean_pcm, vocal_rms))
            except queue.Full:
                pass

    def flush(self) -> None:
        """Drain queued frames (e.g. right after Fox finishes speaking) so TTS never echoes."""
        self._preroll.clear()
        try:
            while True:
                self._frames.get_nowait()
        except queue.Empty:
            pass

    def capture_utterance(
        self,
        *,
        timeout: float = 5.0,
        phrase_time_limit: float = 8.0,
        is_speaking_fn: Callable[[], bool] | None = None,
    ) -> bytes | None:
        """Wait up to `timeout` for voice onset, include 360ms pre-roll, stop 450ms after speech ends."""
        if not self.ensure_running():
            return None

        deadline = time.monotonic() + max(0.5, float(timeout))
        triggered = False
        voiced_frames = 0
        silence_frames = 0
        captured: list[bytes] = []
        onset_streak = 0
        max_frames = max(15, int(round(phrase_time_limit * 1000.0 / self.FRAME_MS)))
        end_silence_frames = 15  # 15 * 30ms = 450ms crisp end-of-speech

        try:
            while True:
                if is_speaking_fn and is_speaking_fn():
                    self.flush()
                    return None
                if not triggered and time.monotonic() >= deadline:
                    return None

                try:
                    pcm, vrms = self._frames.get(timeout=0.15)
                except queue.Empty:
                    if not triggered and time.monotonic() >= deadline:
                        return None
                    if self._proc is None or self._proc.poll() is not None:
                        return None
                    continue

                floor = self.noise_floor
                start_thresh = max(180.0, floor * 1.55 + 90.0)
                keep_thresh = max(130.0, floor * 1.25 + 50.0)

                if self.level_cb is not None:
                    norm_lvl = max(0.0, min(1.0, (vrms - floor) / max(600.0, floor * 2.2)))
                    self.level_cb(norm_lvl if norm_lvl > 0.04 else 0.0)

                if not triggered:
                    self._preroll.append(pcm)
                    if vrms >= start_thresh:
                        onset_streak += 1
                        if onset_streak >= 2:  # 60ms confirmed speech onset
                            triggered = True
                            captured.extend(self._preroll)
                            self._preroll.clear()
                            voiced_frames = onset_streak
                            silence_frames = 0
                    else:
                        onset_streak = 0
                        # Minimum-statistics envelope: drop fast into quiet valleys, rise very slowly
                        alpha = 0.78 if vrms < floor else 0.995
                        self.noise_floor = max(80.0, min(2200.0, alpha * floor + (1.0 - alpha) * vrms))
                else:
                    captured.append(pcm)
                    if vrms >= keep_thresh:
                        voiced_frames += 1
                        silence_frames = 0
                    else:
                        silence_frames += 1
                        if silence_frames >= end_silence_frames:
                            break
                    if len(captured) >= max_frames:
                        break
        finally:
            if self.level_cb is not None:
                self.level_cb(0.0)

        # Require at least 150ms (5 frames) of real vocal energy to skip clicks/umps locally
        if not captured or voiced_frames < 5:
            return None
        return b"".join(captured)

    def capture_barge_in(
        self,
        *,
        is_tts_playing_fn: Callable[[], bool],
        stop_tts_fn: Callable[[], None],
        speech_started_at_fn: Callable[[], float],
        phrase_time_limit: float = 10.0,
    ) -> bytes | None:
        """Monitor mic while Fox speaks; if near-field voice overrides speaker bleed, cut TTS and capture command."""
        if not self.ensure_running():
            return None

        self.flush()
        triggered = False
        onset_streak = 0
        voiced_frames = 0
        silence_frames = 0
        captured: list[bytes] = []
        bleed_env = max(240.0, self.noise_floor * 1.2)
        max_frames = max(20, int(round(phrase_time_limit * 1000.0 / self.FRAME_MS)))
        end_silence_frames = 15  # 450ms end-of-speech after TTS cut

        try:
            while True:
                playing = is_tts_playing_fn()
                if not triggered and not playing:
                    self.flush()
                    return None

                try:
                    pcm, vrms = self._frames.get(timeout=0.08)
                except queue.Empty:
                    if not triggered and not is_tts_playing_fn():
                        return None
                    if self._proc is None or self._proc.poll() is not None:
                        return None
                    continue

                floor = self.noise_floor
                if not triggered:
                    self._preroll.append(pcm)
                    started_at = speech_started_at_fn()
                    elapsed = (time.monotonic() - started_at) if started_at > 0 else 0.5
                    # First 420ms of playback: calibrate initial speaker-to-mic vowel peaks without triggering
                    if elapsed < 0.42:
                        bleed_env = max(bleed_env, min(vrms, 5500.0))
                        continue

                    base_thresh = max(420.0, floor * 2.1 + 200.0)
                    barge_thresh = max(base_thresh * 1.35, bleed_env * 2.25 + 360.0)

                    if vrms >= barge_thresh:
                        onset_streak += 1
                        if onset_streak >= 6:  # 180ms sustained near-field voice above speaker bleed -> interrupt!
                            stop_tts_fn()
                            triggered = True
                            captured.extend(self._preroll)
                            self._preroll.clear()
                            voiced_frames = onset_streak
                            silence_frames = 0
                    else:
                        onset_streak = 0
                        # Continuously track speaker bleed envelope so loud later syllables never self-trigger
                        bleed_env = max(240.0, min(5800.0, max(bleed_env * 0.965, 0.75 * bleed_env + 0.25 * vrms)))
                else:
                    keep_thresh = max(130.0, floor * 1.25 + 50.0)
                    if self.level_cb is not None:
                        norm_lvl = max(0.0, min(1.0, (vrms - floor) / max(600.0, floor * 2.2)))
                        self.level_cb(norm_lvl if norm_lvl > 0.04 else 0.0)
                    captured.append(pcm)
                    if vrms >= keep_thresh:
                        voiced_frames += 1
                        silence_frames = 0
                    else:
                        silence_frames += 1
                        if silence_frames >= end_silence_frames:
                            break
                    if len(captured) >= max_frames:
                        break
        finally:
            if self.level_cb is not None:
                self.level_cb(0.0)

        if not captured or voiced_frames < 5:
            return None
        return b"".join(captured)

    def close(self) -> None:
        self._stop_ev.set()
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=1.0)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
            self._proc = None


def _ensure_unclipped_mic_gain() -> None:
    """Prevent Realtek ALC257 +50dB analog boost saturation (>55%) or muted input (<20%)."""
    if not shutil.which("pactl"):
        return
    try:
        subprocess.run(
            ["pactl", "set-source-mute", "@DEFAULT_SOURCE@", "0"],
            capture_output=True,
            timeout=2,
            check=False,
        )
        proc = subprocess.run(
            ["pactl", "get-source-volume", "@DEFAULT_SOURCE@"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0:
            m = re.search(r"(\d{1,3})%", proc.stdout)
            if m:
                pct = int(m.group(1))
                if pct > 55 or pct < 20:
                    subprocess.run(
                        ["pactl", "set-source-volume", "@DEFAULT_SOURCE@", "38%"],
                        capture_output=True,
                        timeout=2,
                        check=False,
                    )
                    print(f"[Mic] Adjusted PipeWire mic gain {pct}% -> 38% (unclipped 0dB boost)")
    except Exception:
        pass


class VoiceIO:
    """Handles push-to-talk, shared PipeWire wake-word listening, STT, and neural TTS."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._tts_voice = os.getenv("KVA_TTS_VOICE", "en-GB-RyanNeural")
        self._tts_rate = os.getenv("KVA_TTS_RATE", "+0%")
        self._tts_cache_dir = Path(os.getenv("KVA_TTS_CACHE", "~/.cache/kali-voice-assistant/tts")).expanduser()
        self._edge_tts_cooldown_until: float = 0.0
        self._tts_player = self._detect_audio_player()
        self._tts_cmd = self._detect_tts()
        self._tts_proc: subprocess.Popen | None = None
        self._tts_lock = threading.Lock()
        self._speaking_until: float = 0.0
        self._speech_started_at: float = 0.0
        self._last_spoken_text: str = ""
        self._whisper_model = None
        self._loaded_model_name: str | None = None
        self._whisper_lock = threading.Lock()
        self._google_offline_until: float = 0.0
        self._probing_google = False
        self._log_cb: Callable[[str, str], None] | None = None
        self._extra_vocab: str = ""
        self._piper_voice = None
        self._piper_model_loaded: Path | None = None
        self._piper_lock = threading.Lock()
        self._mic_lock = threading.Lock()
        self._recognizer = None
        self._calibrated = False
        self._gain_checked = False
        self._aec_source = "@DEFAULT_SOURCE@"
        self._aec_sink = ""
        if config.tts_enabled and _PipeWireAudioStream.is_supported():
            self._aec_source, self._aec_sink = _ensure_pipewire_aec()
        self._pw_stream = _PipeWireAudioStream(source_name=self._aec_source)
        self._level_cb: Callable[[float], None] | None = None

    def set_log_callback(self, cb: Callable[[str, str], None] | None) -> None:
        self._log_cb = cb

    def set_extra_vocabulary(self, vocab: str) -> None:
        self._extra_vocab = (vocab or "").strip()[:300]

    def _emit_log(self, category: str, text: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(category, text)
            except Exception:
                pass

    def set_level_callback(self, cb: Callable[[float], None] | None) -> None:
        self._level_cb = cb
        self._pw_stream.level_cb = cb

    def _detect_audio_player(self) -> list[str] | None:
        if shutil.which("ffplay"):
            return ["ffplay", "-nodisp", "-autoexit", "-volume", "85", "-loglevel", "quiet"]
        if shutil.which("mpv"):
            return ["mpv", "--no-video", "--volume=85", "--really-quiet"]
        if shutil.which("mpg123"):
            return ["mpg123", "-q", "--no-control", "-o", "pulse"]
        return None

    def _has_edge_tts(self) -> bool:
        try:
            import edge_tts  # noqa: F401
            return self._tts_player is not None
        except ImportError:
            return False

    def _detect_tts(self) -> list[str] | None:
        if not self.config.tts_enabled:
            return None
        if shutil.which("espeak-ng"):
            return ["espeak-ng", "-v", "en-gb", "-s", "160", "-p", "44", "-a", "95"]
        if shutil.which("spd-say"):
            return ["spd-say", "-r", "10", "-p", "0", "--wait"]
        if shutil.which("espeak"):
            return ["espeak", "-v", "en-gb", "-s", "160", "-p", "44", "-a", "95"]
        return None

    def _speak_edge_tts(self, text: str) -> bool:
        """Generate natural JARVIS neural speech via edge-tts with local caching."""
        if not self._has_edge_tts() or not self._tts_player:
            return False
        import asyncio
        import edge_tts

        speed = max(0.7, min(1.8, float(self.config.tts_speed or 1.0)))
        edge_pct = int(round((speed - 1.0) * 100))
        edge_rate = f"{edge_pct:+d}%"
        edge_voice = self.config.tts_voice if "Neural" in (self.config.tts_voice or "") else self._tts_voice
        vol_pct = max(30, min(100, int(self.config.tts_volume)))

        self._tts_cache_dir.mkdir(parents=True, exist_ok=True)
        cache_key = hashlib.sha1(f"{edge_voice}|{edge_rate}|{text}".encode("utf-8")).hexdigest()
        cache_path = self._tts_cache_dir / f"{cache_key}.mp3"

        def _play_mp3() -> bool:
            cmd = list(self._tts_player)
            if cmd and cmd[0] == "ffplay":
                cmd = ["ffplay", "-nodisp", "-autoexit", "-volume", str(vol_pct), "-loglevel", "quiet"]
            elif cmd and cmd[0] == "mpv":
                cmd = ["mpv", "--no-video", f"--volume={vol_pct}", "--really-quiet"]
            env = os.environ.copy()
            if self._aec_sink:
                env["PULSE_SINK"] = self._aec_sink
            proc = subprocess.Popen([*cmd, str(cache_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            self._tts_proc = proc
            self._speech_started_at = time.monotonic()
            proc.wait(timeout=25)
            return proc.returncode == 0

        if cache_path.exists() and cache_path.stat().st_size > 0:
            try:
                return _play_mp3()
            except Exception:
                self._stop_current_speech()
                return False

        if time.monotonic() < self._edge_tts_cooldown_until:
            return False

        try:
            async def _synth() -> None:
                communicate = edge_tts.Communicate(text, edge_voice, rate=edge_rate)
                await asyncio.wait_for(communicate.save(str(cache_path)), timeout=6.0)

            asyncio.run(_synth())
            if not cache_path.exists() or cache_path.stat().st_size == 0:
                self._edge_tts_cooldown_until = time.monotonic() + 60.0
                return False
            return _play_mp3()
        except Exception:
            if cache_path.exists() and cache_path.stat().st_size == 0:
                try:
                    cache_path.unlink()
                except OSError:
                    pass
            self._edge_tts_cooldown_until = time.monotonic() + 60.0
            self._stop_current_speech()
            return False

    def play_wake_chime(self) -> None:
        """Play a soft, instant 0.09s activation chime in memory (no external files)."""
        player = shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")
        if not player:
            return

        def _beep() -> None:
            tmp_path: str | None = None
            try:
                import struct
                import wave

                sr_hz = 24000
                dur = 0.09
                n = int(sr_hz * dur)
                buf = bytearray()
                for i in range(n):
                    t = i / sr_hz
                    env = math.sin(math.pi * (i / n))
                    val = int(4200 * env * (0.65 * math.sin(2 * math.pi * 660 * t) + 0.35 * math.sin(2 * math.pi * 990 * t)))
                    buf.extend(struct.pack("<h", val))
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    tmp_path = tmp.name
                with wave.open(tmp_path, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sr_hz)
                    wf.writeframes(bytes(buf))
                subprocess.run([player, tmp_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2, check=False)
            except Exception:
                pass
            finally:
                if tmp_path:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        threading.Thread(target=_beep, daemon=True).start()

    def preload_piper(self) -> bool:
        """Pre-load the local Piper neural voice into memory so the first reply is instant."""
        if not self.config.tts_enabled:
            return False
        model_path = self._find_piper_model()
        if model_path is None:
            return False
        try:
            with self._piper_lock:
                if self._piper_voice is None or self._piper_model_loaded != model_path:
                    try:
                        from piper_tts import PiperVoice
                    except ImportError:
                        from piper import PiperVoice
                    self._piper_voice = PiperVoice.load(str(model_path))
                    self._piper_model_loaded = model_path
            return True
        except Exception as exc:
            print(f"[Piper preload error] {exc}")
            return False

    def _find_piper_model(self) -> Path | None:
        env_model = os.getenv("KVA_PIPER_MODEL", "").strip()
        if env_model:
            p = Path(env_model).expanduser()
            if p.exists():
                return p
        default_dir = Path("~/.local/share/piper-voices").expanduser()
        if default_dir.exists():
            wanted = (self.config.tts_voice or "").strip()
            if wanted:
                cand = default_dir / (wanted if wanted.endswith(".onnx") else f"{wanted}.onnx")
                if cand.exists() and cand.stat().st_size > 1_000_000:
                    return cand
            preferred = default_dir / "en_GB-alan-medium.onnx"
            if preferred.exists():
                return preferred
            for onnx in sorted(default_dir.glob("*.onnx")):
                if onnx.stat().st_size > 1_000_000:
                    return onnx
        return None

    def _speak_piper(self, text: str) -> bool:
        """100% offline neural TTS via Piper (Python API preferred, binary fallback)."""
        model_path = self._find_piper_model()
        if model_path is None:
            return False
        player = shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")
        if not player and not self._tts_player:
            return False
        tmp_path: str | None = None
        try:
            import wave

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_path = tmp.name

            synthesized = False
            try:
                with self._piper_lock:
                    if self._piper_voice is None or self._piper_model_loaded != model_path:
                        try:
                            from piper_tts import PiperVoice
                        except ImportError:
                            from piper import PiperVoice
                        self._piper_voice = PiperVoice.load(str(model_path))
                        self._piper_model_loaded = model_path
                speed = max(0.7, min(1.8, float(self.config.tts_speed or 1.15)))
                length_scale = round(1.0 / speed, 3)
                syn_config = None
                try:
                    try:
                        from piper_tts import SynthesisConfig
                    except ImportError:
                        from piper import SynthesisConfig
                    syn_config = SynthesisConfig(length_scale=length_scale)
                except Exception:
                    syn_config = None
                with wave.open(tmp_path, "wb") as wav_file:
                    if hasattr(self._piper_voice, "synthesize_wav"):
                        if syn_config is not None:
                            self._piper_voice.synthesize_wav(text, wav_file, syn_config=syn_config)
                        else:
                            self._piper_voice.synthesize_wav(text, wav_file)
                    else:
                        self._piper_voice.synthesize(text, wav_file)
                synthesized = os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 44
            except Exception as exc:
                print(f"[Piper Python error] {exc}")
                synthesized = False

            if not synthesized and shutil.which("piper"):
                proc = subprocess.run(
                    ["piper", "--model", str(model_path), "--output_file", tmp_path],
                    input=text,
                    text=True,
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
                synthesized = proc.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 44

            if not synthesized:
                return False

            play_cmd = [player, tmp_path] if player else [*self._tts_player, tmp_path]
            vol_pct = max(30, min(100, int(self.config.tts_volume)))
            play_env = os.environ.copy()
            if self._aec_sink:
                play_env["PULSE_SINK"] = self._aec_sink
            if shutil.which("ffplay") and player is None:
                play_cmd = ["ffplay", "-nodisp", "-autoexit", "-volume", str(vol_pct), "-loglevel", "quiet", tmp_path]
            elif player and Path(player).name == "pw-play":
                target_args = [f"--target={self._aec_sink}"] if self._aec_sink else []
                play_cmd = [player, *target_args, f"--volume={vol_pct / 100.0:.2f}", tmp_path]
            elif player and Path(player).name == "paplay":
                dev_args = [f"--device={self._aec_sink}"] if self._aec_sink else []
                play_cmd = [player, *dev_args, f"--volume={int(65536 * vol_pct / 100)}", tmp_path]
            play_proc = subprocess.Popen(
                play_cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=play_env,
            )
            self._tts_proc = play_proc
            self._speech_started_at = time.monotonic()
            play_proc.wait(timeout=30)
            return play_proc.returncode == 0
        except Exception as exc:
            print(f"[Piper error] {exc}")
            self._stop_current_speech()
            return False
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def set_tts_enabled(self, enabled: bool) -> None:
        self.config.tts_enabled = enabled
        self._tts_cmd = self._detect_tts() if enabled else None

    def stop_speaking(self) -> None:
        """Immediately stop any active TTS playback (barge-in)."""
        self._stop_current_speech()
        self._speaking_until = 0.0

    def _stop_current_speech(self) -> None:
        proc = self._tts_proc
        self._tts_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def speak(self, text: str, *, wait: bool = False) -> None:
        """Print text and read it aloud cleanly using neural TTS (Piper / edge-tts) with offline fallback."""
        if not text or not text.strip():
            return
        print(f"[{self.config.assistant_name}] {text}")
        self._emit_log("FOX", text)
        if not self.config.tts_enabled:
            return
        spoken = text.splitlines()[0] if "\n" in text else text
        spoken = strip_emojis(spoken)
        if not spoken:
            return
        if len(spoken) > 260:
            spoken = spoken[:260]
        self._last_spoken_text = spoken

        def _play() -> None:
            with self._tts_lock:
                self._stop_current_speech()
                self._speaking_until = time.monotonic() + 12.0
                try:
                    engine = (self.config.tts_engine or "auto").lower()
                    if engine == "piper":
                        if self._speak_piper(spoken):
                            return
                    elif engine == "edge-tts":
                        if self._speak_edge_tts(spoken):
                            return
                    elif engine == "auto":
                        if self._speak_piper(spoken):
                            return
                        if self._speak_edge_tts(spoken):
                            return
                    if self._tts_cmd:
                        speed = max(0.7, min(1.8, float(self.config.tts_speed or 1.0)))
                        vol = max(30, min(100, int(self.config.tts_volume)))
                        cmd = list(self._tts_cmd)
                        if cmd[0] in ("espeak-ng", "espeak"):
                            wpm = str(int(160 * speed))
                            cmd = [cmd[0], "-v", "en-gb", "-s", wpm, "-p", "44", "-a", str(vol)]
                        es_env = os.environ.copy()
                        if self._aec_sink:
                            es_env["PULSE_SINK"] = self._aec_sink
                        es_proc = subprocess.Popen(
                            [*cmd, spoken],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE,
                            env=es_env,
                        )
                        self._tts_proc = es_proc
                        self._speech_started_at = time.monotonic()
                        _out, err = es_proc.communicate(timeout=20)
                        if es_proc.returncode != 0 and err:
                            print(f"[TTS error] {err.decode('utf-8', errors='ignore').strip()}")
                except Exception as exc:
                    print(f"[TTS error] {exc}")
                    self._stop_current_speech()
                finally:
                    if self._speaking_until > 0.0:
                        self._speaking_until = time.monotonic() + 0.55
                        time.sleep(0.18)
                    else:
                        self._speaking_until = 0.0
                    self._pw_stream.flush()

        if wait:
            _play()
        else:
            threading.Thread(target=_play, daemon=True).start()

    def is_tts_playing(self) -> bool:
        proc = self._tts_proc
        return proc is not None and proc.poll() is None

    def is_speaking(self) -> bool:
        return self.is_tts_playing() or time.monotonic() < self._speaking_until

    def monitor_barge_in_while_speaking(
        self,
        *,
        on_status: Callable[[str], None] | None = None,
        startup_wait: float = 1.6,
    ) -> str | None:
        """Listen for user talk-to-interrupt while active TTS plays; returns user's interruption transcript or None."""
        if not self.config.tts_enabled or not _PipeWireAudioStream.is_supported():
            deadline = time.monotonic() + startup_wait
            while not self.is_speaking() and time.monotonic() < deadline:
                time.sleep(0.05)
            while self.is_speaking():
                time.sleep(0.05)
            return None

        try:
            import speech_recognition as sr
        except ImportError:
            return None

        # Wait briefly for synthesis to launch the audio player subprocess
        deadline = time.monotonic() + max(0.2, startup_wait)
        while not self.is_tts_playing() and time.monotonic() < deadline:
            if not self.is_speaking():
                time.sleep(0.04)
            else:
                time.sleep(0.03)
        if not self.is_tts_playing():
            return None

        spoken_ref = self._last_spoken_text
        # Short prompts (< 8 words, e.g. "Online and at your service, sir.", "Read it or ignore it?")
        # finish in ~1.5s; let them complete cleanly without risking self-cutoff, then flush reverb.
        if len(spoken_ref.split()) < 8:
            while self.is_tts_playing():
                time.sleep(0.05)
            time.sleep(0.18)
            self._pw_stream.flush()
            return None

        if not self._mic_lock.acquire(timeout=0.5):
            while self.is_tts_playing():
                time.sleep(0.05)
            return None
        pcm_bytes: bytes | None = None
        try:
            pcm_bytes = self._pw_stream.capture_barge_in(
                is_tts_playing_fn=self.is_tts_playing,
                stop_tts_fn=self.stop_speaking,
                speech_started_at_fn=lambda: self._speech_started_at,
            )
        finally:
            self._mic_lock.release()

        if not pcm_bytes:
            return None
        if on_status:
            on_status("Transcribing interruption...")
        recognizer = self._get_recognizer(sr)
        norm_pcm = clean_audio_pcm(pcm_bytes, 16000)
        audio = sr.AudioData(norm_pcm, 16000, 2)
        heard = self._transcribe(recognizer, audio, fast_mode=False)
        if not heard or _is_self_echo(heard, spoken_ref):
            return None
        print(f"[Barge-in] Interrupted by user: {heard}")
        self._emit_log("BARGE-IN", heard)
        return heard

    def speak_interruptible(
        self,
        text: str,
        *,
        on_status: Callable[[str], None] | None = None,
    ) -> str | None:
        """Speak `text` and allow the user to interrupt mid-sentence by talking."""
        if not text or not text.strip():
            return None
        if not self.config.tts_enabled or not _PipeWireAudioStream.is_supported():
            self.speak(text, wait=True)
            return None
        self.speak(text, wait=False)
        return self.monitor_barge_in_while_speaking(on_status=on_status, startup_wait=2.2)

    def has_microphone_stack(self) -> bool:
        if _PipeWireAudioStream.is_supported():
            return True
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

    def _open_mic(self, sr, *, device_index: int | None = None):
        """Open microphone at its native sample rate so ALSA/PipeWire never rejects 16 kHz."""
        idx = self.config.mic_index if device_index is None else device_index
        return sr.Microphone(device_index=idx, sample_rate=None)

    def _get_recognizer(self, sr):
        if self._recognizer is None:
            self._recognizer = sr.Recognizer()
            self._recognizer.dynamic_energy_threshold = False
            self._recognizer.energy_threshold = 380
            self._recognizer.pause_threshold = 0.55
            self._recognizer.non_speaking_duration = 0.30
            self._recognizer.operation_timeout = 3.2
        return self._recognizer

    def listen_once(
        self,
        *,
        timeout: int = 6,
        phrase_time_limit: int = 10,
        on_status: Callable[[str], None] | None = None,
        ambient_duration: float = 0.5,
        fast_mode: bool = False,
        wait_for_mic: bool = False,
    ) -> str | None:
        """Capture and transcribe a single utterance using shared PipeWire streaming (or PyAudio fallback)."""
        try:
            import speech_recognition as sr
        except ImportError:
            msg = "Voice dependencies aren't installed yet. Run `./install_kali.sh` or use `--text` mode."
            if on_status:
                on_status(msg)
            else:
                self.speak(msg)
            return None

        # Half-duplex guard: wait for Fox's own speech to finish so speakers never bleed into mic.
        self.config.reload_if_changed()
        while self.is_speaking():
            if not wait_for_mic and not self._tts_proc:
                break
            time.sleep(0.05)

        if wait_for_mic:
            if not self._mic_lock.acquire(timeout=10.0):
                if on_status:
                    on_status("Microphone busy")
                return None
        elif not self._mic_lock.acquire(blocking=False):
            return None
        mic_held = True

        try:
            if not self._gain_checked:
                _ensure_unclipped_mic_gain()
                self._gain_checked = True

            recognizer = self._get_recognizer(sr)
            audio = None

            # ── Primary Path: Shared PipeWire stream + adaptive speech-band VAD ──
            if _PipeWireAudioStream.is_supported():
                if self.is_speaking():
                    self._pw_stream.flush()
                if on_status:
                    on_status("Listening...")
                pcm_bytes = self._pw_stream.capture_utterance(
                    timeout=timeout,
                    phrase_time_limit=phrase_time_limit,
                    is_speaking_fn=self.is_speaking,
                )
                if pcm_bytes is None:
                    return None
                norm_pcm = clean_audio_pcm(pcm_bytes, 16000)
                audio = sr.AudioData(norm_pcm, 16000, 2)
            else:
                # ── Fallback Path: PyAudio with real-time DC blocker wrapper ──
                last_err: Exception | None = None
                candidates = [self.config.mic_index]
                if self.config.mic_index is not None:
                    candidates.append(None)
                should_calibrate = ambient_duration > 0 or not self._calibrated
                cal_dur = ambient_duration if ambient_duration > 0 else 0.3

                for cand in candidates:
                    try:
                        with _suppress_alsa_stderr():
                            mic = self._open_mic(sr, device_index=cand)
                            with mic as source:
                                if getattr(source, "stream", None) is None:
                                    raise OSError("Microphone stream failed to open.")
                                dc_filt = DCBlockerFilter(alpha=0.955)
                                orig_read = source.stream.read

                                def _filtered_read(size):
                                    chunk = orig_read(size)
                                    if not chunk:
                                        return chunk
                                    clean_chunk, vrms = dc_filt.process_frame(chunk)
                                    if self._level_cb:
                                        self._level_cb(max(0.0, min(1.0, (vrms - 180.0) / 3500.0)))
                                    return clean_chunk

                                source.stream.read = _filtered_read
                                if should_calibrate:
                                    try:
                                        source.stream.read(int(source.SAMPLE_RATE * 0.25))
                                    except Exception:
                                        pass
                                    if on_status:
                                        on_status("Calibrating mic...")
                                    recognizer.adjust_for_ambient_noise(source, duration=cal_dur)
                                    recognizer.energy_threshold = max(140, min(recognizer.energy_threshold, 550))
                                    self._calibrated = True
                                if on_status:
                                    on_status("Listening...")
                                try:
                                    audio = recognizer.listen(
                                        source,
                                        timeout=timeout,
                                        phrase_time_limit=phrase_time_limit,
                                    )
                                finally:
                                    if self._level_cb is not None:
                                        self._level_cb(0.0)
                        last_err = None
                        break
                    except sr.WaitTimeoutError:
                        return None
                    except (OSError, AssertionError, AttributeError) as exc:
                        last_err = exc
                        continue

                if audio is None:
                    if last_err and on_status:
                        on_status(f"Mic error: {last_err}")
                    elif last_err:
                        self.speak(f"Microphone error: {last_err}. Try `--list-mics` or `--text` mode.")
                    return None

            # Release mic lock BEFORE STT network/model work so the mic is never blocked
            self._mic_lock.release()
            mic_held = False
            if on_status:
                on_status("Transcribing...")
            return self._transcribe(recognizer, audio, fast_mode=fast_mode)
        except Exception as exc:
            if on_status:
                on_status(f"Mic error: {exc}")
            return None
        finally:
            if mic_held:
                self._mic_lock.release()

    def _probe_google_stt_recovery_async(self) -> None:
        if self._probing_google:
            return
        self._probing_google = True

        def _probe() -> None:
            try:
                with socket.create_connection(("www.google.com", 443), timeout=2.0):
                    self._google_offline_until = 0.0
            except OSError:
                pass
            finally:
                self._probing_google = False

        threading.Thread(target=_probe, daemon=True).start()

    def _transcribe_whisper(self, audio, *, fast_mode: bool = False) -> str | None:
        import numpy as np

        model = self._get_whisper_model()
        pcm_bytes = audio.get_raw_data(convert_rate=16000, convert_width=2)
        audio_np = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if audio_np.size == 0:
            return None
        audio_np = audio_np - float(np.mean(audio_np))
        peak = float(np.max(np.abs(audio_np)))
        if 1e-4 < peak < 0.25:
            audio_np = audio_np * (0.5 / peak)
        prompt = f"{WHISPER_INITIAL_PROMPT} {self._extra_vocab}".strip()
        try:
            segments, _info = model.transcribe(
                audio_np,
                language="en",
                initial_prompt=prompt,
                beam_size=3 if fast_mode else 5,
                best_of=3 if fast_mode else 5,
                temperature=0.0,
                no_speech_threshold=0.55,
                compression_ratio_threshold=2.2,
                log_prob_threshold=-0.8,
                vad_filter=True,
                condition_on_previous_text=False,
            )
        except Exception:
            segments, _info = model.transcribe(
                audio_np,
                language="en",
                initial_prompt=prompt,
                beam_size=3 if fast_mode else 5,
                best_of=3 if fast_mode else 5,
                temperature=0.0,
                no_speech_threshold=0.55,
                compression_ratio_threshold=2.2,
                log_prob_threshold=-0.8,
                vad_filter=False,
                condition_on_previous_text=False,
            )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        return text or None

    def _transcribe(self, recognizer, audio, *, fast_mode: bool = False) -> str | None:
        backend = self.config.stt_backend.lower()

        if backend in ("auto", "faster-whisper"):
            try:
                text = self._transcribe_whisper(audio, fast_mode=fast_mode)
                if text:
                    return text
            except Exception as exc:
                if backend == "faster-whisper":
                    self.speak(f"Local faster-whisper transcription failed: {exc}")
                    return None

        if backend in ("auto", "google"):
            lang = self.config.language or "en-US"
            if lang == "en":
                lang = "en-US"
            if time.monotonic() < self._google_offline_until and self.has_faster_whisper():
                self._probe_google_stt_recovery_async()
                try:
                    return self._transcribe_whisper(audio, fast_mode=fast_mode)
                except Exception:
                    return None
            # Single fast attempt: on DNS/timeout/SSL drop, switch straight to local faster-whisper for 90s
            try:
                raw_res = recognizer.recognize_google(audio, language=lang, show_all=True)
                self._google_offline_until = 0.0
                return pick_best_google_transcript(raw_res, self.config.wake_word)
            except Exception as exc:
                err_name = type(exc).__name__
                if err_name == "UnknownValueError":
                    self._google_offline_until = 0.0
                    return None
                print(f"[STT] Google error: {err_name}: {exc}")
                self._emit_log("STT", f"Google offline ({err_name}) -> local faster-whisper")
                self._google_offline_until = time.monotonic() + 90.0
                if self.has_faster_whisper():
                    try:
                        return self._transcribe_whisper(audio, fast_mode=fast_mode)
                    except Exception as w_exc:
                        print(f"[STT] Offline whisper fallback failed: {w_exc}")
                return None

        return None


DONE_WORDS = {
    "no", "no thanks", "no thank you", "nothing", "nope",
    "that's all", "thats all", "all good", "i'm good", "im good",
    "done", "never mind", "nevermind", "thank you", "thanks", "stop",
}

WAKE_GREETINGS = (
    "Yes, sir. I'm listening.",
    "Always here, sir. What's the plan?",
    "Online and at your service, sir.",
    "Right here, sir. What do we need?",
)


class WakeWordListener:
    """Background listener that waits for the wake word and supports hands-free follow-ups."""

    def __init__(
        self,
        voice: VoiceIO,
        *,
        on_command: Callable[[str], None],
        on_status: Callable[[str], None] | None = None,
        on_wake: Callable[[], None] | None = None,
        on_transcript: Callable[[str], None] | None = None,
    ) -> None:
        self.voice = voice
        self.on_command = on_command
        self.on_status = on_status or (lambda _s: None)
        self.on_wake = on_wake or (lambda: None)
        self.on_transcript = on_transcript or (lambda _t: None)
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._in_conversation = False
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def is_in_conversation(self) -> bool:
        return self._in_conversation

    def pause(self) -> None:
        """Temporarily pause wake-word capture (e.g. while Push-to-Talk runs)."""
        self._pause_event.set()

    def resume(self) -> None:
        """Resume wake-word capture after a temporary pause."""
        self.voice._pw_stream.flush()
        self._pause_event.clear()

    def start(self) -> tuple[bool, str]:
        if self.is_running:
            return True, "Wake-word listener already running."
        if not self.voice.has_microphone_stack():
            return False, "Microphone libraries missing. Run `./install_kali.sh` first."
        self._stop_event.clear()
        self._pause_event.clear()
        self._thread = threading.Thread(target=self._loop, name="fox-wake-listener", daemon=True)
        self._thread.start()
        return True, f"Listening for '{self.voice.config.wake_word}'..."

    def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()
        self.voice._pw_stream.close()
        self.on_status("Idle")

    def _wait_for_reply_speech(self) -> str | None:
        """Monitor active reply TTS for talk-to-interrupt; return barge-in utterance if interrupted."""
        return self.voice.monitor_barge_in_while_speaking(on_status=self.on_status, startup_wait=1.8)

    def _follow_up_conversation(self, initial_cmd: str) -> None:
        """Execute a command, allow mid-reply talk-to-interrupt, and hand the mic back hands-free."""
        self._in_conversation = True
        try:
            self._run_follow_up_turns(initial_cmd)
        finally:
            self._in_conversation = False

    def _run_follow_up_turns(self, initial_cmd: str) -> None:
        cmd = initial_cmd
        while not self._stop_event.is_set() and not self._pause_event.is_set():
            self.on_status(f"Heard: {cmd}")
            self.on_command(cmd)
            barge_text = self._wait_for_reply_speech()
            if self._stop_event.is_set() or self._pause_event.is_set():
                break

            if barge_text:
                self.on_transcript(barge_text)
                kind, next_cmd = classify_interrupt_utterance(barge_text, self.voice.config.wake_word)
                if kind == "stop":
                    break
                if kind == "command" and next_cmd:
                    cmd = next_cmd
                    continue
                # kind == "hold": user said "wait" / "hold on" -> listen immediately without TTS prompt
                self.voice.play_wake_chime()
                follow_up = self.voice.listen_once(
                    timeout=7,
                    phrase_time_limit=10,
                    ambient_duration=0.0,
                    on_status=self.on_status,
                    fast_mode=False,
                )
            else:
                prompt_barge = self.voice.speak_interruptible("Anything else you need, sir?", on_status=self.on_status)
                if self._stop_event.is_set() or self._pause_event.is_set():
                    break
                if prompt_barge:
                    follow_up = prompt_barge
                else:
                    self.on_status("Listening (follow-up)...")
                    follow_up = self.voice.listen_once(
                        timeout=7,
                        phrase_time_limit=10,
                        ambient_duration=0.0,
                        on_status=self.on_status,
                        fast_mode=False,
                    )

            if self._stop_event.is_set() or self._pause_event.is_set():
                break
            if not follow_up:
                break

            self.on_transcript(follow_up)
            cleaned = re.sub(r"[?!.,]+$", "", follow_up.strip().lower())
            if cleaned in DONE_WORDS or cleaned in STOP_INTERRUPT_WORDS:
                if cleaned not in STOP_INTERRUPT_WORDS:
                    self.voice.speak_interruptible("Very well, sir. Standing by if you need me.", on_status=self.on_status)
                break
            matched, remainder = match_wake_word(follow_up, self.voice.config.wake_word)
            cmd = remainder if (matched and remainder) else follow_up

    def _loop(self) -> None:
        wake = self.voice.config.wake_word
        if self.voice.config.stt_backend.lower() in ("auto", "faster-whisper") and self.voice.has_faster_whisper():
            self.voice.preload_model(on_status=self.on_status)
        if self._stop_event.is_set():
            return
        self.on_status(f"Wake mode: say '{wake}'")
        first_calibration = True
        while not self._stop_event.is_set():
            if self._pause_event.is_set():
                time.sleep(0.1)
                continue
            if self.voice.is_speaking():
                barge = self.voice.monitor_barge_in_while_speaking(on_status=self.on_status, startup_wait=0.2)
                if barge and not self._stop_event.is_set() and not self._pause_event.is_set():
                    self.on_transcript(barge)
                    kind, next_cmd = classify_interrupt_utterance(barge, self.voice.config.wake_word)
                    if kind == "command" and next_cmd:
                        self._follow_up_conversation(next_cmd)
                    elif kind == "hold":
                        self.voice.play_wake_chime()
                        follow = self.voice.listen_once(timeout=7, phrase_time_limit=10, ambient_duration=0.0, on_status=self.on_status)
                        if follow:
                            self.on_transcript(follow)
                            self._follow_up_conversation(follow)
                    self.on_status(f"Wake mode: say '{self.voice.config.wake_word}'")
                else:
                    time.sleep(0.05)
                continue

            text = self.voice.listen_once(
                timeout=3,
                phrase_time_limit=6,
                ambient_duration=0.3 if first_calibration else 0.0,
                on_status=lambda _s: None,
                fast_mode=True,
            )
            first_calibration = False
            if self._stop_event.is_set() or self._pause_event.is_set():
                continue
            if not text:
                continue

            self.on_transcript(text)
            matched, remainder = match_wake_word(text, self.voice.config.wake_word)
            if not matched:
                continue

            self.on_wake()
            if remainder:
                self._follow_up_conversation(remainder)
                self.on_status(f"Wake mode: say '{self.voice.config.wake_word}'")
                continue

            greet_barge = self.voice.speak_interruptible(random.choice(WAKE_GREETINGS), on_status=self.on_status)
            if greet_barge:
                self.on_transcript(greet_barge)
                kind, next_cmd = classify_interrupt_utterance(greet_barge, self.voice.config.wake_word)
                if kind == "command" and next_cmd:
                    self._follow_up_conversation(next_cmd)
                elif kind == "hold":
                    follow_up = self.voice.listen_once(timeout=7, phrase_time_limit=10, ambient_duration=0.0, on_status=self.on_status)
                    if follow_up:
                        self.on_transcript(follow_up)
                        self._follow_up_conversation(follow_up)
                self.on_status(f"Wake mode: say '{self.voice.config.wake_word}'")
                continue

            self.on_status("Awake — speak your command...")
            follow_up = self.voice.listen_once(
                timeout=7,
                phrase_time_limit=10,
                ambient_duration=0.0,
                on_status=self.on_status,
                fast_mode=False,
            )
            if self._stop_event.is_set():
                break
            if follow_up:
                self.on_transcript(follow_up)
                self._follow_up_conversation(follow_up)
            else:
                self.on_status("No command heard.")
            self.on_status(f"Wake mode: say '{self.voice.config.wake_word}'")
