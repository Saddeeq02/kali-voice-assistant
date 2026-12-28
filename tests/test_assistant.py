"""Unit tests for the Kali Linux Voice Assistant."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from assistant.actions import KaliActions
from assistant.core import VoiceAssistant
from assistant.router import parse_offline
from assistant.safety import RiskLevel, classify_action, confirm_if_needed
from config import Config


class TestRouter(unittest.TestCase):
    def test_system_status(self) -> None:
        intent = parse_offline("check my system status")
        self.assertIsNotNone(intent)
        self.assertEqual(intent.action, "system_status")

    def test_open_app_kali(self) -> None:
        intent = parse_offline("open wireshark")
        self.assertIsNotNone(intent)
        self.assertEqual(intent.action, "open_app")
        self.assertEqual(intent.args["app"], "wireshark")

    def test_open_known_folder(self) -> None:
        intent = parse_offline("open downloads")
        self.assertIsNotNone(intent)
        self.assertEqual(intent.action, "open_path")
        self.assertEqual(intent.args["path"], "~/Downloads")

    def test_volume_commands(self) -> None:
        self.assertEqual(parse_offline("set volume to 65").args["level"], 65)
        self.assertEqual(parse_offline("turn volume up by 15").args["delta"], 15)
        self.assertEqual(parse_offline("turn volume down").args["delta"], -10)
        self.assertTrue(parse_offline("mute").args["mute"])
        self.assertFalse(parse_offline("unmute").args["mute"])

    def test_shell_command(self) -> None:
        intent = parse_offline("run command uname -a")
        self.assertIsNotNone(intent)
        self.assertEqual(intent.action, "run_shell")
        self.assertEqual(intent.args["command"], "uname -a")

    def test_power_commands(self) -> None:
        self.assertEqual(parse_offline("lock screen").args["mode"], "lock")
        self.assertEqual(parse_offline("reboot").args["mode"], "reboot")
        self.assertEqual(parse_offline("shut down").args["mode"], "shutdown")


class TestSafety(unittest.TestCase):
    def test_risk_levels(self) -> None:
        self.assertEqual(classify_action("system_status"), RiskLevel.LOW)
        self.assertEqual(classify_action("power_action", {"mode": "lock"}), RiskLevel.LOW)
        self.assertEqual(classify_action("power_action", {"mode": "shutdown"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("run_shell", {"command": "ls"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("run_shell", {"command": "rm -rf /tmp/foo"}), RiskLevel.HIGH)

    def test_confirm_blocks_high_risk_when_declined(self) -> None:
        allowed = confirm_if_needed(
            "run_shell",
            "Run ls",
            {"command": "ls"},
            prompt_fn=lambda _p: False,
        )
        self.assertFalse(allowed)

    def test_confirm_allows_low_risk_without_prompt(self) -> None:
        called = False

        def fail_if_called(_p: str) -> bool:
            nonlocal called
            called = True
            return False

        allowed = confirm_if_needed("system_status", "Status", prompt_fn=fail_if_called)
        self.assertTrue(allowed)
        self.assertFalse(called)


class TestActionsAndCore(unittest.TestCase):
    def test_system_status_and_time(self) -> None:
        cfg = Config(tts_enabled=False)
        actions = KaliActions(cfg)
        self.assertTrue(actions.system_status().ok)
        self.assertTrue(actions.tell_time().ok)
        self.assertTrue(actions.help().ok)

    def test_create_list_find_files(self) -> None:
        cfg = Config(tts_enabled=False)
        actions = KaliActions(cfg)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "kali_demo"
            self.assertTrue(actions.create_folder(str(target)).ok)
            (target / "notes.txt").write_text("hello", encoding="utf-8")
            listed = actions.list_files(str(target))
            self.assertTrue(listed.ok)
            self.assertIn("notes.txt", listed.message)
            found = actions.find_files("notes", str(target))
            self.assertTrue(found.ok)
            self.assertIn("notes.txt", found.message)

    def test_dry_run_mode(self) -> None:
        cfg = Config(tts_enabled=False, dry_run=True)
        assistant = VoiceAssistant(cfg)
        result = assistant.handle_text("open wireshark")
        self.assertTrue(result.ok)
        self.assertIn("DRY RUN", result.message)

    def test_custom_confirm_fn_blocks_shell(self) -> None:
        cfg = Config(tts_enabled=False)
        assistant = VoiceAssistant(cfg)
        called = False

        def deny(_prompt: str) -> bool:
            nonlocal called
            called = True
            return False

        result = assistant.handle_text("run command whoami", confirm_fn=deny)
        self.assertTrue(called)
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "Cancelled.")


class TestWakeWord(unittest.TestCase):
    def test_wake_word_with_command(self) -> None:
        from assistant.voice import match_wake_word

        matched, rem = match_wake_word("Hey Kali, open terminal", "hey kali")
        self.assertTrue(matched)
        self.assertEqual(rem, "open terminal")

    def test_wake_word_only(self) -> None:
        from assistant.voice import match_wake_word

        matched, rem = match_wake_word("Hey Kali!", "hey kali")
        self.assertTrue(matched)
        self.assertEqual(rem, "")

    def test_wake_word_phonetic_alias(self) -> None:
        from assistant.voice import match_wake_word

        matched, rem = match_wake_word("Okay Cali, mute audio", "hey kali")
        self.assertTrue(matched)
        self.assertEqual(rem, "mute audio")

    def test_fox_wake_word_default(self) -> None:
        from assistant.voice import match_wake_word

        matched, rem = match_wake_word("Hey Fox, open terminal")
        self.assertTrue(matched)
        self.assertEqual(rem, "open terminal")

    def test_fox_wake_word_phonetic_alias(self) -> None:
        from assistant.voice import match_wake_word

        matched, rem = match_wake_word("Hey folks, system status", "hey fox")
        self.assertTrue(matched)
        self.assertEqual(rem, "system status")

    def test_non_wake_phrase(self) -> None:
        from assistant.voice import match_wake_word

        matched, rem = match_wake_word("what is the weather today", "hey fox")
        self.assertFalse(matched)
        self.assertEqual(rem, "")


if __name__ == "__main__":
    unittest.main()
