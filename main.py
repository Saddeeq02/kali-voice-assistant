#!/usr/bin/env python3
"""CLI entrypoint for the Kali Linux Voice Assistant."""

from __future__ import annotations

import argparse
import os
import sys

from assistant.core import VoiceAssistant
from config import Config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kali-voice-assistant",
        description="Offline-ready voice-controlled system manager for Kali Linux.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--gui", action="store_true", help="Launch the desktop GUI (default if DISPLAY is set).")
    mode.add_argument("--ui", action="store_true", help="Launch the Fox dark web UI locally on phone/browser.")
    mode.add_argument("--remote", action="store_true", help="Start the mobile phone remote server (PWA).")
    mode.add_argument("--wake", action="store_true", help="Run always-on wake-word listener in terminal ('Hey Fox').")
    mode.add_argument("--voice", action="store_true", help="Run in push-to-talk voice mode in terminal.")
    mode.add_argument("--text", action="store_true", help="Run in interactive text mode (no microphone required).")
    mode.add_argument("--once", metavar="COMMAND", help="Execute a single command string and exit.")

    parser.add_argument("--port", type=int, help="Port for --remote mobile server (default: 8765).")
    parser.add_argument("--pin", help="Pairing PIN for --remote mobile server (default: random 6-digit).")
    parser.add_argument("--android", action="store_true", help="Force Android/Termux mode (auto-detected in Termux).")
    parser.add_argument("--wake-word", help="Custom wake phrase (default: 'hey fox').")
    parser.add_argument("--whisper-model", choices=["tiny", "base", "small"], help="Local faster-whisper model size.")
    parser.add_argument("--mic", type=int, help="Microphone device index (see --list-mics).")
    parser.add_argument("--list-mics", action="store_true", help="List detected microphones and exit.")
    parser.add_argument("--no-tts", action="store_true", help="Disable spoken TTS output.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without executing them.")
    parser.add_argument("--llm", choices=["offline", "ollama", "gemini"], help="Fallback LLM router backend.")
    parser.add_argument("--stt", choices=["auto", "faster-whisper", "google", "none"], help="Speech-to-text backend.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.list_mics:
        from assistant.voice import list_microphones

        mics = list_microphones()
        if not mics:
            print("No microphones detected (or SpeechRecognition/PyAudio not installed).")
            return 1
        for idx, name in mics:
            print(f"[{idx}] {name}")
        return 0

    config = Config.from_env_and_file()
    if args.port is not None:
        config.remote_port = args.port
    if args.pin:
        config.remote_pin = args.pin.strip()
    if args.wake_word:
        config.wake_word = args.wake_word.strip()
    if args.whisper_model:
        config.whisper_model = args.whisper_model
    if args.mic is not None:
        config.mic_index = args.mic
    if args.no_tts:
        config.tts_enabled = False
    if args.dry_run:
        config.dry_run = True
    if args.llm:
        config.llm_backend = args.llm
    if args.stt:
        config.stt_backend = args.stt

    assistant = VoiceAssistant(config, android_mode=True if args.android else None)

    if args.once:
        result = assistant.handle_text(args.once)
        assistant.voice.speak(result.message)
        return 0 if result.ok else 1

    if args.ui:
        import shutil
        import subprocess
        from assistant.mobile import MobileRemoteServer

        server = MobileRemoteServer(assistant, host="127.0.0.1")
        url = f"http://127.0.0.1:{server.port}"
        print(f"[{config.assistant_name}] Local Fox UI running at {url}")
        print(f"  Pairing PIN: {server.pin}")
        if shutil.which("termux-open-url"):
            subprocess.Popen(["termux-open-url", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("  Press Ctrl+C to stop.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped local Fox UI.")
        return 0

    if args.remote:
        from assistant.mobile import MobileRemoteServer

        server = MobileRemoteServer(assistant)
        print(f"[{config.assistant_name}] Mobile Remote Deck running!")
        print(f"  Phone URL : {server.lan_url}")
        print(f"  Pairing PIN: {server.pin}")
        print("  Tip: Open on your phone (same Wi-Fi) and tap 'Add to Home Screen'.")
        print("  Press Ctrl+C to stop.")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopped mobile remote server.")
        return 0

    if args.text:
        assistant.run_text_loop()
        return 0

    if args.wake:
        assistant.run_wake_loop()
        return 0

    if args.voice or assistant.android_mode:
        assistant.run_voice_loop()
        return 0

    # Default: launch GUI when a desktop display is available, else CLI voice/text
    if args.gui or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        try:
            from assistant.gui import launch_gui

            launch_gui(assistant)
            return 0
        except Exception as exc:
            print(f"[{config.assistant_name}] Could not launch GUI ({exc}). Falling back to terminal voice mode.")
            assistant.run_voice_loop()
            return 0

    assistant.run_voice_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
