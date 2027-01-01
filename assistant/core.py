"""Main orchestrator tying together VoiceIO, CommandRouter, Safety, and KaliActions."""

from __future__ import annotations

import datetime as dt
import time
from typing import Callable

from assistant.actions import ActionResult, KaliActions
from assistant.router import CommandRouter
from assistant.safety import confirm_if_needed
from assistant.voice import VoiceIO, WakeWordListener
from config import Config


EXIT_WORDS = {"exit", "quit", "bye", "goodbye", "stop assistant"}


class VoiceAssistant:
    def __init__(self, config: Config, *, android_mode: bool | None = None) -> None:
        from assistant.android_actions import AndroidActions, is_termux
        from assistant.android_voice import TermuxVoiceIO

        self.config = config
        self.android_mode = is_termux() if android_mode is None else android_mode
        if self.android_mode:
            self.actions = AndroidActions(config)
            self.voice = TermuxVoiceIO(config)
        else:
            self.actions = KaliActions(config)
            self.voice = VoiceIO(config)
        self.router = CommandRouter(config)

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

    def handle_text(
        self,
        text: str,
        *,
        confirm_fn: Callable[[str], bool] | None = None,
        on_event: Callable[[dict], None] | None = None,
    ) -> ActionResult:
        from assistant.safety import classify_action

        cleaned = text.strip()
        if not cleaned:
            return ActionResult(False, "Empty command.")

        started = time.monotonic()
        self._log(f"INPUT: {cleaned}")
        intent = self.router.route(cleaned)
        if intent is None:
            msg = (
                f"I didn't understand '{cleaned}'. "
                "Say 'help' for examples, or enable Ollama/Gemini in settings."
            )
            self._log(f"UNMATCHED: {cleaned}")
            if on_event:
                on_event({
                    "input": cleaned,
                    "action": "unmatched",
                    "args": {},
                    "risk": "low",
                    "status": "unmatched",
                    "ms": int((time.monotonic() - started) * 1000),
                })
            return ActionResult(False, msg)

        risk = classify_action(intent.action, intent.args).value
        allowed = confirm_if_needed(
            intent.action,
            intent.description or f"{intent.action} {intent.args}",
            intent.args,
            auto_confirm=self.config.auto_confirm,
            prompt_fn=confirm_fn or self._prompt_confirm,
        )
        if not allowed:
            self._log(f"CANCELLED: {intent.action} {intent.args}")
            if on_event:
                on_event({
                    "input": cleaned,
                    "action": intent.action,
                    "args": intent.args,
                    "risk": risk,
                    "status": "cancelled",
                    "ms": int((time.monotonic() - started) * 1000),
                })
            return ActionResult(False, "Cancelled.")

        result = self.actions.execute(intent.action, intent.args)
        self._log(f"ACTION: {intent.action} {intent.args} -> ok={result.ok}")
        if on_event:
            on_event({
                "input": cleaned,
                "action": intent.action,
                "args": intent.args,
                "risk": risk,
                "status": "ok" if result.ok else "error",
                "ms": int((time.monotonic() - started) * 1000),
            })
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

    def run_wake_loop(self) -> None:
        if not self.voice.has_microphone_stack():
            self.voice.speak(
                "Microphone libraries are missing; falling back to text mode. "
                "Run `./install_kali.sh` on Kali for wake-word mode."
            )
            self.run_text_loop()
            return

        stop_flag = False

        def on_command(cmd: str) -> None:
            nonlocal stop_flag
            print(f"\nYou (voice)> {cmd}")
            if cmd.lower().strip(".,!? ") in EXIT_WORDS:
                self.voice.speak("Shutting down wake listener. Goodbye!")
                stop_flag = True
                listener.stop()
                return
            result = self.handle_text(cmd)
            self.voice.speak(result.message)

        listener = WakeWordListener(
            self.voice,
            on_command=on_command,
            on_status=lambda s: print(f"[Status] {s}"),
            on_wake=lambda: print("\n[Wake] Activated!"),
        )
        ok, msg = listener.start()
        self.voice.speak(msg)
        if not ok:
            return
        self.voice.speak(f"Say '{self.config.wake_word}' followed by a command. Press Ctrl+C to stop.")
        try:
            while listener.is_running and not stop_flag:
                time.sleep(0.25)
        except KeyboardInterrupt:
            print()
            listener.stop()
            self.voice.speak("Wake listener stopped.")
