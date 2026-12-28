#!/usr/bin/env python3
"""CLI entrypoint for the Kali Linux Voice Assistant."""

from __future__ import annotations

import argparse
import sys

from assistant.core import VoiceAssistant
from config import Config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kali-voice-assistant",
        description="Voice-controlled system manager for Kali Linux.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--text", action="store_true", help="Run in interactive text mode (no microphone required).")
    mode.add_argument("--voice", action="store_true", help="Run in push-to-talk voice mode (default).")
    mode.add_argument("--once", metavar="COMMAND", help="Execute a single command string and exit.")

    parser.add_argument("--no-tts", action="store_true", help="Disable spoken TTS output.")
    parser.add_argument("--dry-run", action="store_true", help="Print actions without executing them.")
    parser.add_argument("--llm", choices=["offline", "ollama", "gemini"], help="Fallback LLM router backend.")
    parser.add_argument("--stt", choices=["auto", "faster-whisper", "google", "none"], help="Speech-to-text backend.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = Config()
    if args.no_tts:
        config.tts_enabled = False
    if args.dry_run:
        config.dry_run = True
    if args.llm:
        config.llm_backend = args.llm
    if args.stt:
        config.stt_backend = args.stt

    assistant = VoiceAssistant(config)

    if args.once:
        result = assistant.handle_text(args.once)
        assistant.voice.speak(result.message)
        return 0 if result.ok else 1

    if args.text:
        assistant.run_text_loop()
        return 0

    assistant.run_voice_loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
