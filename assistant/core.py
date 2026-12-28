"""Main orchestrator tying together VoiceIO, CommandRouter, Safety, and KaliActions."""

from __future__ import annotations

import datetime as dt

from assistant.actions import ActionResult, KaliActions
from assistant.router import CommandRouter
from assistant.safety import confirm_if_needed
from assistant.voice import VoiceIO
from config import Config


EXIT_WORDS = {"exit", "quit", "bye", "goodbye", "stop assistant"}


class VoiceAssistant:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.actions = KaliActions(config)
        self.router = CommandRouter(config)
        self.voice = VoiceIO(config)

    def _log(self, text: str) -> None:
        try:
            self.config.log_file.parent.mkdir(parents=True, exist_ok=True)
            stamp = dt.datetime.now().isoformat(timespec="seconds")
            with self.config.log_file.open("a", encoding="utf-8") as fh:
                fh.write(f"[{stamp}] {text}\n")
        except OSError:
            pass

    def _prompt_confirm(self, prompt: str) -> bool:
        try:
            answer = input(prompt).strip().lower()
            return answer in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            return False

    def handle_text(self, text: str) -> ActionResult:
        cleaned = text.strip()
        if not cleaned:
            return ActionResult(False, "Empty command.")

        self._log(f"INPUT: {cleaned}")
        intent = self.router.route(cleaned)
        if intent is None:
            msg = (
                f"I didn't understand '{cleaned}'. "
                "Say 'help' for examples, or enable Ollama/Gemini in config."
            )
            self._log(f"UNMATCHED: {cleaned}")
            return ActionResult(False, msg)

        allowed = confirm_if_needed(
            intent.action,
            intent.description or f"{intent.action} {intent.args}",
            intent.args,
            auto_confirm=self.config.auto_confirm,
            prompt_fn=self._prompt_confirm,
        )
        if not allowed:
            self._log(f"CANCELLED: {intent.action} {intent.args}")
            return ActionResult(False, "Cancelled.")

        result = self.actions.execute(intent.action, intent.args)
        self._log(f"ACTION: {intent.action} {intent.args} -> ok={result.ok}")
        return result

    def run_text_loop(self) -> None:
        self.voice.speak("Ready in text mode. Type a command (or 'help' / 'exit').")
        while True:
            try:
                user_text = input("\nYou> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if not user_text:
                continue
            if user_text.lower() in EXIT_WORDS:
                self.voice.speak("Shutting down assistant. See you!")
                break
            result = self.handle_text(user_text)
            self.voice.speak(result.message)

    def run_voice_loop(self) -> None:
        if not self.voice.has_microphone_stack():
            self.voice.speak(
                "Microphone libraries are missing; falling back to text mode. "
                "Run `./install_kali.sh` on Kali for voice input."
            )
            self.run_text_loop()
            return

        self.voice.speak("Ready in push-to-talk mode. Press Enter to speak, or type 'quit'.")
        while True:
            try:
                trigger = input("\n[Press Enter to talk, or type a command] ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if trigger.lower() in EXIT_WORDS:
                self.voice.speak("Goodbye!")
                break
            if trigger:
                utterance = trigger
            else:
                utterance = self.voice.listen_once() or ""
                if not utterance:
                    continue
                print(f"You (voice)> {utterance}")

            if utterance.lower() in EXIT_WORDS:
                self.voice.speak("Goodbye!")
                break

            result = self.handle_text(utterance)
            self.voice.speak(result.message)
