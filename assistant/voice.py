"""Voice input (STT) and spoken feedback (TTS) with graceful fallbacks."""

from __future__ import annotations

import shutil
import subprocess

from config import Config


class VoiceIO:
    """Handles push-to-talk microphone capture, speech-to-text, and text-to-speech."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._tts_cmd = self._detect_tts()

    def _detect_tts(self) -> list[str] | None:
        if not self.config.tts_enabled:
            return None
        for binary in ("espeak-ng", "espeak"):
            if shutil.which(binary):
                return [binary, "-s", "165"]
        return None

    def speak(self, text: str) -> None:
        """Print text and optionally read it aloud with espeak-ng/espeak."""
        print(f"[{self.config.assistant_name}] {text}")
        if not self._tts_cmd:
            return
        # Keep spoken output concise so long directory listings don't talk forever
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

    def listen_once(self) -> str | None:
        """Capture one utterance using SpeechRecognition (push-to-talk)."""
        try:
            import speech_recognition as sr
        except ImportError:
            self.speak(
                "Voice dependencies aren't installed yet. Run `./install_kali.sh` or use `--text` mode."
            )
            return None

        recognizer = sr.Recognizer()
        try:
            with sr.Microphone() as source:
                print("\n[Mic] Adjusting for ambient noise...")
                recognizer.adjust_for_ambient_noise(source, duration=0.4)
                print("[Mic] Listening... speak your command now.")
                audio = recognizer.listen(source, timeout=6, phrase_time_limit=12)
        except OSError as exc:
            self.speak(f"Microphone error: {exc}. Try `--text` mode.")
            return None
        except sr.WaitTimeoutError:
            print("[Mic] No speech detected.")
            return None

        return self._transcribe(recognizer, audio)

    def _get_whisper_model(self):
        if getattr(self, "_whisper_model", None) is None:
            from faster_whisper import WhisperModel

            self._whisper_model = WhisperModel(
                self.config.whisper_model,
                device="cpu",
                compute_type="int8",
            )
        return self._whisper_model

    def _transcribe(self, recognizer, audio) -> str | None:
        backend = self.config.stt_backend.lower()

        if backend in ("auto", "faster-whisper"):
            try:
                import os
                import tempfile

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
