"""Unit tests for the Kali Linux Voice Assistant."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from assistant.actions import KaliActions, _is_destructive_ui_step, scale_norm_coords
from assistant.core import (
    VoiceAssistant,
    classify_notification_reply,
    should_suppress_notification,
    spoken_summary,
)
from assistant.knowledge import SystemKnowledge
from assistant.router import _validated_intent, is_question_like, parse_offline, should_prefer_ai, suggest_commands
from assistant.safety import RiskLevel, classify_action, confirm_if_needed, risk_details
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

    def test_polite_fillers_and_new_commands(self) -> None:
        self.assertEqual(parse_offline("Please can you open terminal?").action, "open_app")
        self.assertEqual(parse_offline("Hey Fox, what's my ip").action, "network_info")
        self.assertEqual(parse_offline("copy my ip").action, "copy_ip")
        self.assertEqual(parse_offline("wifi status").action, "wifi_status")
        self.assertFalse(parse_offline("turn wifi off").args["enabled"])
        self.assertEqual(parse_offline("note check lab subnet").args["text"], "check lab subnet")
        self.assertEqual(parse_offline("show notes").action, "list_notes")
        timer = parse_offline("set timer for 2 minutes called recon")
        self.assertEqual(timer.action, "set_timer")
        self.assertEqual(timer.args["seconds"], 120)
        self.assertEqual(timer.args["label"], "recon")
        self.assertEqual(parse_offline("open github.com").action, "open_url")
        self.assertEqual(parse_offline("search nmap cheat sheet").action, "web_search")
        self.assertEqual(parse_offline("close firefox").action, "close_app")
        self.assertEqual(parse_offline("dim the screen").args["level"], 30)

    def test_fuzzy_suggestions_and_llm_validation(self) -> None:
        hints = suggest_commands("systm stats")
        self.assertIn("system status", hints)
        self.assertIsNone(_validated_intent({"action": "drop_db", "args": {}}, "bad", 0.9))
        valid = _validated_intent({"action": "answer", "args": {"text": "Nmap scans ports."}}, "q", 0.9)
        self.assertIsNotNone(valid)
        self.assertEqual(valid.action, "answer")
        plan = _validated_intent(
            {
                "steps": [
                    {"action": "network_info", "args": {}},
                    {"action": "copy_ip", "args": {}},
                    {"action": "invalid_step", "args": {}},
                ],
                "description": "Check and copy IP",
            },
            "check and copy ip",
            0.9,
        )
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan.steps), 2)
        self.assertEqual(plan.steps[1]["action"], "copy_ip")

    def test_question_first_detection(self) -> None:
        self.assertTrue(is_question_like("how do I free up RAM on Kali?"))
        self.assertTrue(is_question_like("explain what nmap -sV does"))
        self.assertFalse(is_question_like("what time is it?"))
        self.assertFalse(is_question_like("open firefox"))


class TestSafety(unittest.TestCase):
    def test_risk_levels(self) -> None:
        self.assertEqual(classify_action("system_status"), RiskLevel.LOW)
        self.assertEqual(classify_action("power_action", {"mode": "lock"}), RiskLevel.LOW)
        self.assertEqual(classify_action("power_action", {"mode": "shutdown"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("run_shell", {"command": "ls -la"}), RiskLevel.LOW)
        self.assertEqual(classify_action("run_shell", {"command": "ps -eo comm,%cpu,%mem --sort=-%mem | head -n 10"}), RiskLevel.LOW)
        self.assertEqual(classify_action("run_shell", {"command": "ps aux | rm -rf /tmp/x"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("run_shell", {"command": "ls; whoami"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("run_shell", {"command": "echo hi > /tmp/x"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("run_shell", {"command": "rm -rf /tmp/foo"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("close_app", {"app": "firefox"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("toggle_wifi", {"enabled": False}), RiskLevel.HIGH)
        lvl, reason = risk_details("run_shell", {"command": "rm -rf /tmp/foo"})
        self.assertEqual(lvl, RiskLevel.HIGH)
        self.assertIn("CRITICAL", reason)

    def test_confirm_blocks_high_risk_when_declined(self) -> None:
        allowed = confirm_if_needed(
            "run_shell",
            "Run touch",
            {"command": "touch /tmp/demo"},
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

        result = assistant.handle_text("run command touch /tmp/fox_test_file", confirm_fn=deny)
        self.assertTrue(called)
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "Cancelled.")

    def test_config_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = Config(
                config_file=cfg_path,
                wake_word="hey cyber",
                whisper_model="tiny",
                tts_enabled=False,
                tts_engine="piper",
                tts_voice="en_GB-alan-medium",
                tts_speed=1.15,
                tts_volume=80,
            )
            self.assertTrue(cfg.save_user_settings())
            loaded = Config.from_env_and_file(cfg_path)
            self.assertEqual(loaded.wake_word, "hey cyber")
            self.assertEqual(loaded.whisper_model, "tiny")
            self.assertFalse(loaded.tts_enabled)
            self.assertEqual(loaded.tts_engine, "piper")
            self.assertEqual(loaded.tts_voice, "en_GB-alan-medium")
            self.assertEqual(loaded.tts_speed, 1.15)
            self.assertEqual(loaded.tts_volume, 80)

    def test_notes_and_ping_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(tts_enabled=False, notes_file=Path(tmp) / "notes.txt")
            actions = KaliActions(cfg)
            self.assertTrue(actions.add_note("test lab").ok)
            listed = actions.list_notes()
            self.assertTrue(listed.ok)
            self.assertIn("test lab", listed.message)
            self.assertFalse(actions.ping_host("-i 0.01 8.8.8.8").ok)
            self.assertFalse(actions.ping_host("8.8.8.8; ls").ok)

    def test_unmatched_suggests_close_command(self) -> None:
        cfg = Config(tts_enabled=False)
        assistant = VoiceAssistant(cfg)
        res = assistant.handle_text("systm statu")
        self.assertFalse(res.ok)
        self.assertIn("Did you mean", res.message)

    def test_memory_reset_and_llm_missing_key(self) -> None:
        cfg = Config(tts_enabled=False, llm_backend="gemini", gemini_api_key="")
        ok, msg = cfg.llm_status()
        self.assertFalse(ok)
        self.assertIn("GEMINI_API_KEY", msg)

        assistant = VoiceAssistant(cfg)
        res = assistant.handle_text("explain what nmap -sV does")
        self.assertFalse(res.ok)
        self.assertIn("GEMINI_API_KEY", res.message)

        assistant.last_app = "firefox"
        self.assertIn("firefox", assistant.build_context())
        cleared = assistant.handle_text("reset chat")
        self.assertTrue(cleared.ok)
        self.assertIsNone(assistant.last_app)
        self.assertEqual(len(assistant.memory), 0)

    def test_spoken_summary(self) -> None:
        verbose = "Exit 0:\nline 1\nline 2\nline 3"
        self.assertEqual(spoken_summary(verbose), "Exit 0: Showing full details on screen.")
        short = "Launched firefox-esr."
        self.assertEqual(spoken_summary(short), "Launched firefox-esr.")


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

    def test_bare_word_does_not_match_substring(self) -> None:
        from assistant.voice import match_wake_word

        matched, rem = match_wake_word("firefox open tab", "hey fox")
        self.assertFalse(matched)
        self.assertEqual(rem, "")

    def test_awaken_and_mishearing_aliases(self) -> None:
        from assistant.voice import match_wake_word

        self.assertEqual(match_wake_word("Awaken, open terminal", "hey fox"), (True, "open terminal"))
        self.assertEqual(match_wake_word("Wake up, system status", "hey fox"), (True, "system status"))
        self.assertEqual(match_wake_word("Hey fax, mute", "hey fox"), (True, "mute"))
        self.assertEqual(match_wake_word("Hey box, open firefox", "hey fox"), (True, "open firefox"))
        self.assertEqual(match_wake_word("Hey foks, open terminal", "hey fox"), (True, "open terminal"))
        self.assertEqual(match_wake_word("Fox you're up", "hey fox"), (True, ""))
        self.assertEqual(match_wake_word("Are you there fox, check status", "hey fox"), (True, "check status"))

    def test_mcp_config_and_desktop_scan(self) -> None:
        import json
        from assistant.actions import scan_desktop_apps
        from assistant.mcp_client import load_mcp_configs

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "mcp_servers.json"
            p.write_text(json.dumps({"servers": {"demo": {"command": "python3", "args": ["-V"]}}}), encoding="utf-8")
            cfgs = load_mcp_configs(p)
            self.assertEqual(len(cfgs), 1)
            self.assertEqual(cfgs[0].name, "demo")

            desk = Path(tmp) / "myapp.desktop"
            desk.write_text("[Desktop Entry]\nName=My Demo App\nExec=/bin/true %U\n", encoding="utf-8")
            found = scan_desktop_apps((Path(tmp),))
            self.assertIn("my demo app", found)

        self.assertEqual(classify_action("mcp_call", {"server": "demo", "tool": "run"}), RiskLevel.HIGH)
        self.assertEqual(parse_offline("list mcp tools").action, "list_mcp_tools")
        self.assertEqual(parse_offline("reload mcp").action, "reload_mcp")
        self.assertIsNotNone(
            _validated_intent({"action": "mcp_call", "args": {"server": "demo", "tool": "ping"}}, "mcp", 0.9)
        )
        with_reply = _validated_intent(
            {
                "action": "open_url",
                "args": {"url": "https://www.netflix.com"},
                "reply": "Opening Netflix for you, sir. Enjoy the show.",
            },
            "netflix",
            0.9,
        )
        self.assertEqual(with_reply.reply, "Opening Netflix for you, sir. Enjoy the show.")

    def test_vision_and_navigation_routes_and_safety(self) -> None:
        self.assertEqual(parse_offline("what's on my screen").action, "see_screen")
        self.assertEqual(parse_offline("scroll down").action, "scroll_screen")
        self.assertEqual(parse_offline("scroll up").args["direction"], "up")
        self.assertEqual(parse_offline("next tab").args["key"], "ctrl+Tab")
        self.assertEqual(classify_action("see_screen"), RiskLevel.LOW)
        self.assertEqual(classify_action("scroll_screen"), RiskLevel.LOW)
        self.assertEqual(classify_action("press_key", {"key": "Return"}), RiskLevel.LOW)
        self.assertEqual(classify_action("click_at", {"x": 100, "y": 200}), RiskLevel.HIGH)
        self.assertEqual(classify_action("type_text", {"text": "hello"}), RiskLevel.HIGH)

    def test_notification_parser_and_read_last(self) -> None:
        from assistant.core import parse_dbus_notify_block

        sample = (
            '   string "WhatsApp"\n'
            "   uint32 0\n"
            '   string "whatsapp"\n'
            '   string "Alex"\n'
            '   string "Hey, are you free?"\n'
        )
        parsed = parse_dbus_notify_block(sample)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["app"], "WhatsApp")
        self.assertEqual(parsed["summary"], "Alex")
        self.assertEqual(parsed["body"], "Hey, are you free?")

        # Multi-line Chrome/WhatsApp body + trailing actions array with "default"
        chrome_sample = (
            '   string "Google Chrome"\n'
            "   uint32 0\n"
            '   string ""\n'
            '   string "Saddeeq"\n'
            '   string "Hey bro\n'
            'are you coming today?"\n'
            "   array [\n"
            '      string "default"\n'
            '      string "View"\n'
            "   ]\n"
        )
        cparsed = parse_dbus_notify_block(chrome_sample)
        self.assertEqual(cparsed["app"], "Google Chrome")
        self.assertEqual(cparsed["summary"], "Saddeeq")
        self.assertEqual(cparsed["body"], "Hey bro are you coming today?")

        # Chrome HTML anchor link with unescaped inner quotes (previously truncated to "<a href=")
        html_link_sample = (
            '   string "Google Chrome"\n'
            "   uint32 0\n"
            '   string ""\n'
            '   string "www.youtube.com"\n'
            '   string "<a href="https://www.youtube.com">www.youtube.com</a>\n'
            'New upload: Kali Linux Tips"\n'
            "   array [\n"
            '      string "default"\n'
            "   ]\n"
        )
        hparsed = parse_dbus_notify_block(html_link_sample)
        self.assertEqual(hparsed["app"], "Google Chrome")
        self.assertEqual(hparsed["summary"], "www.youtube.com")
        self.assertIn("New upload: Kali Linux Tips", hparsed["body"])
        self.assertNotIn("href", hparsed["body"])

        assistant = VoiceAssistant(Config(tts_enabled=False))
        assistant.last_notification = parsed
        res = assistant.handle_text("read last notification")
        self.assertTrue(res.ok)
        self.assertIn("Alex", res.message)
        self.assertIn("Hey, are you free?", res.message)

    def test_clean_audio_and_google_picker(self) -> None:
        from assistant.voice import clean_audio_pcm, pick_best_google_transcript
        import struct

        # DC-shifted tone + silence should clean cleanly and stay non-empty
        samples = [5000] * 400 + [5000 + (800 if i % 2 == 0 else -800) for i in range(800)] + [5000] * 400
        raw = struct.pack(f"<{len(samples)}h", *samples)
        cleaned = clean_audio_pcm(raw, 16000)
        self.assertGreater(len(cleaned), 0)
        self.assertLessEqual(len(cleaned), len(raw))

        google_res = {
            "alternative": [
                {"transcript": "hey box open terminal", "confidence": 0.72},
                {"transcript": "hey fox open terminal", "confidence": 0.70},
            ]
        }
        self.assertEqual(pick_best_google_transcript(google_res, "hey fox"), "hey fox open terminal")

    def test_strip_emojis_for_tts(self) -> None:
        from assistant.voice import strip_emojis

        self.assertEqual(strip_emojis("Hey bro 😂🔥 are you free? ❤️✅"), "Hey bro are you free?")
        self.assertEqual(strip_emojis("🔥🔥"), "")

    def test_open_mic_uses_native_sample_rate(self) -> None:
        from assistant.voice import VoiceIO

        class FakeSR:
            last_kwargs = None

            @staticmethod
            def Microphone(**kwargs):
                FakeSR.last_kwargs = kwargs
                return object()

        vio = VoiceIO(Config(tts_enabled=False))
        vio._open_mic(FakeSR)
        self.assertIsNone(FakeSR.last_kwargs["sample_rate"])

    def test_dc_blocker_filter_strips_offset_and_detects_speech_band(self) -> None:
        import math
        import struct
        from assistant.voice import DCBlockerFilter

        filt = DCBlockerFilter(alpha=0.955)
        # Settle filter on strong -2600 DC bias (simulating ALC257 sub-Hz offset)
        dc_frame = struct.pack("<480h", *([-2600] * 480))
        for _ in range(8):
            _, quiet_rms = filt.process_frame(dc_frame)
        self.assertLess(quiet_rms, 40.0)

        # Now feed a 440 Hz vocal-band sine wave on top of -2600 DC offset
        speech_samples = [
            int(-2600 + 2200 * math.sin(2.0 * math.pi * 440.0 * (i / 16000.0)))
            for i in range(480)
        ]
        _, speech_rms = filt.process_frame(struct.pack("<480h", *speech_samples))
        self.assertGreater(speech_rms, 900.0)

    def test_system_knowledge_explorer_and_learning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "sankara-pos"
            (proj / ".git").mkdir(parents=True)
            (proj / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (proj / "package.json").write_text('{"name":"sankara-pos"}', encoding="utf-8")

            kfile = root / "fox-knowledge.json"
            kn = SystemKnowledge(kfile, search_roots=(root,))
            stats = kn.explore_once()
            self.assertGreaterEqual(stats["projects_count"], 1)
            resolved = kn.resolve_project_path("sankara pos")
            self.assertEqual(resolved, proj)

            self.assertTrue(kn.learn_fact("User prefers Google Chrome for testing"))
            # Must reject secret-looking strings
            self.assertFalse(kn.learn_fact("gemini_api_key = SECRET12345"))
            ctx = kn.prompt_context()
            self.assertIn("sankara-pos", ctx)
            self.assertIn("Google Chrome", ctx)
            self.assertEqual(kn.forget_fact("google chrome"), 1)
            self.assertEqual(kn.list_facts(), [])

    def test_antigravity_learning_routes_and_ai_first_detection(self) -> None:
        ag_open = parse_offline("open sankara-pos in antigravity")
        self.assertIsNotNone(ag_open)
        self.assertEqual(ag_open.action, "open_in_antigravity")
        self.assertEqual(ag_open.args["target"], "sankara-pos")

        ag_plain = parse_offline("open antigravity")
        self.assertIsNotNone(ag_plain)
        self.assertEqual(ag_plain.action, "open_in_antigravity")
        self.assertEqual(ag_plain.args["target"], "")

        ag_ask = parse_offline("ask antigravity to explain main.py")
        self.assertIsNotNone(ag_ask)
        self.assertEqual(ag_ask.action, "ask_antigravity")
        self.assertEqual(ag_ask.args["prompt"], "explain main.py")

        self.assertEqual(parse_offline("explore my system").action, "explore_system")
        self.assertEqual(parse_offline("what have you learned").action, "list_learned")
        self.assertEqual(
            parse_offline("remember that I prefer Chrome").args["fact"],
            "I prefer Chrome",
        )
        self.assertEqual(parse_offline("forget fact Chrome").args["query"], "Chrome")

        self.assertEqual(classify_action("open_in_antigravity", {"target": "sankara-pos"}), RiskLevel.LOW)
        self.assertEqual(classify_action("explore_system"), RiskLevel.LOW)
        self.assertEqual(classify_action("learn_fact", {"fact": "prefers dark mode"}), RiskLevel.LOW)
        self.assertEqual(classify_action("ask_antigravity", {"prompt": "check git status"}), RiskLevel.HIGH)

        with_learn = _validated_intent(
            {
                "action": "answer",
                "args": {"text": "Noted, sir."},
                "learn": "Prefers concise morning briefings",
            },
            "note",
            0.9,
        )
        self.assertIsNotNone(with_learn)
        self.assertEqual(with_learn.learn, "Prefers concise morning briefings")

        # AI-first routing triggers on compound & analytical prompts, stays fast on 1-step commands
        self.assertTrue(should_prefer_ai("find the biggest files on my disk"))
        self.assertTrue(should_prefer_ai("open chrome and search kali linux"))
        self.assertTrue(should_prefer_ai("which process is using port 8080"))
        self.assertFalse(should_prefer_ai("open firefox"))
        self.assertFalse(should_prefer_ai("check ram and disk"))
        self.assertFalse(should_prefer_ai("open sankara-pos in antigravity"))
        self.assertFalse(should_prefer_ai("ask antigravity to check git status and run tests"))

    def test_notification_reply_classifier_and_hot_reload(self) -> None:
        import time

        self.assertEqual(classify_notification_reply("read it"), "read")
        self.assertEqual(classify_notification_reply("I said read please!"), "read")
        self.assertEqual(classify_notification_reply("yes"), "read")
        self.assertEqual(classify_notification_reply("don't read it"), "ignore")
        self.assertEqual(classify_notification_reply("ignore"), "ignore")
        self.assertEqual(classify_notification_reply("mute"), "command")

        with tempfile.TemporaryDirectory() as tmp:
            cpath = Path(tmp) / "config.json"
            c1 = Config(config_file=cpath, tts_enabled=False, tts_speed=1.10)
            c1.save_user_settings()

            c2 = Config.from_env_and_file(cpath)
            self.assertEqual(c2.tts_speed, 1.10)
            time.sleep(0.02)
            c1.tts_speed = 1.35
            c1.save_user_settings()
            self.assertTrue(c2.reload_if_changed())
            self.assertEqual(c2.tts_speed, 1.35)

    def test_whatsapp_and_screen_agent_routes_safety_and_coords(self) -> None:
        wa_plain = parse_offline("open whatsapp")
        self.assertIsNotNone(wa_plain)
        self.assertEqual(wa_plain.action, "open_whatsapp")
        self.assertFalse(wa_plain.args["read_messages"])

        wa_read = parse_offline("open whatsapp and read my latest message")
        self.assertIsNotNone(wa_read)
        self.assertEqual(wa_read.action, "open_whatsapp")
        self.assertTrue(wa_read.args["read_messages"])

        wa_from = parse_offline("read my whatsapp messages from Alex")
        self.assertIsNotNone(wa_from)
        self.assertEqual(wa_from.action, "open_whatsapp")
        self.assertEqual(wa_from.args["contact"], "Alex")
        self.assertTrue(wa_from.args["read_messages"])

        nav = parse_offline("navigate on screen and click the first search result")
        self.assertIsNotNone(nav)
        self.assertEqual(nav.action, "screen_agent")
        self.assertIn("first search result", nav.args["goal"])

        self.assertEqual(classify_action("open_whatsapp", {"contact": "Alex", "read_messages": True}), RiskLevel.LOW)
        self.assertEqual(classify_action("screen_agent", {"goal": "click first video"}), RiskLevel.HIGH)

        # Normalized 0..1000 coordinate scaling and edge clamping
        self.assertEqual(scale_norm_coords(500, 500, 1920, 1080), (960, 540))
        self.assertEqual(scale_norm_coords(0, 1000, 1920, 1080), (3, 1076))

        # Destructive step guard blocks unrequested Send/Delete during read-only goal
        self.assertTrue(
            _is_destructive_ui_step(
                {"op": "click", "thought": "Click Send message button"},
                "open whatsapp and read my latest message",
            )
        )
        self.assertFalse(
            _is_destructive_ui_step(
                {"op": "click", "thought": "Click Send message button"},
                "send a message to Alex saying hello",
            )
        )

    def test_talk_to_interrupt_classifier_echo_filter_and_barge_in_stream(self) -> None:
        import time
        from assistant.voice import (
            _PipeWireAudioStream,
            _is_self_echo,
            classify_interrupt_utterance,
        )

        # Interrupt utterance classification: stop vs hold vs new command
        self.assertEqual(classify_interrupt_utterance("stop"), ("stop", ""))
        self.assertEqual(classify_interrupt_utterance("shut up!"), ("stop", ""))
        self.assertEqual(classify_interrupt_utterance("Hey Fox, stop talking"), ("stop", ""))
        self.assertEqual(classify_interrupt_utterance("wait"), ("hold", ""))
        self.assertEqual(classify_interrupt_utterance("Hey Fox!"), ("hold", ""))
        self.assertEqual(
            classify_interrupt_utterance("Hey Fox, open whatsapp"),
            ("command", "open whatsapp"),
        )
        self.assertEqual(
            classify_interrupt_utterance("open chrome instead"),
            ("command", "open chrome instead"),
        )

        # Self-echo guard blocks Fox's own spoken words (including Whisper phonetic mishearings!)
        fox_speech = "Welcome back, sir. It's 9:15 PM on Wednesday. What are we up to?"
        self.assertTrue(_is_self_echo("welcome back sir", fox_speech))
        self.assertTrue(_is_self_echo("what are we up to", fox_speech))
        self.assertFalse(_is_self_echo("stop", fox_speech))
        self.assertFalse(_is_self_echo("yes read it", "Sir, new message from Alex. Read it or ignore it?"))
        self.assertFalse(_is_self_echo("open whatsapp and read my latest message", fox_speech))

        fox_err = "Gemini unavailable ([Errno -3] Temporary failure in name resolution). Try again or switch LLM backend in Engine Config."
        whisper_echo = "Kevin, I am available, there will be no minus freak temporarily with the name Revolution. Try again off which I will embark on this engine config."
        self.assertTrue(_is_self_echo(whisper_echo, fox_err))

        # VoiceAssistant.handle_text handles 'shut up' / 'stop' silently without 'Did you mean shutdown?'
        assistant = VoiceAssistant(Config(tts_enabled=False))
        quiet_res = assistant.handle_text("shut up")
        self.assertTrue(quiet_res.ok)
        self.assertEqual(quiet_res.message, "")

        # Simulated _PipeWireAudioStream barge-in above TTS speaker bleed cuts TTS and captures user speech
        stream = _PipeWireAudioStream()
        stream.ensure_running = lambda: True  # type: ignore[method-assign]
        stream.flush = lambda: None  # type: ignore[method-assign]
        stream.noise_floor = 400.0
        tts_playing = [True]
        stopped_called = [False]
        started_ts = time.monotonic() - 0.6  # Past initial 420ms calibration grace window

        dummy_pcm = b"\x10\x00" * stream.FRAME_SAMPLES
        # 4 frames of mild speaker bleed (1000 RMS), 7 frames of loud user barge-in (6500 RMS), 15 frames of silence (200 RMS)
        for _ in range(4):
            stream._frames.put_nowait((dummy_pcm, 1000.0))
        for _ in range(7):
            stream._frames.put_nowait((dummy_pcm, 6500.0))
        for _ in range(15):
            stream._frames.put_nowait((dummy_pcm, 200.0))

        def stop_tts() -> None:
            stopped_called[0] = True
            tts_playing[0] = False

        captured = stream.capture_barge_in(
            is_tts_playing_fn=lambda: tts_playing[0],
            stop_tts_fn=stop_tts,
            speech_started_at_fn=lambda: started_ts,
        )
        self.assertTrue(stopped_called[0])
        self.assertIsNotNone(captured)
        self.assertGreater(len(captured), stream.FRAME_BYTES * 5)

    def test_active_chat_notification_suppression_learning_and_natural_greeting(self) -> None:
        # 1) Suppressed when user is already looking at WhatsApp or that contact's chat
        wa_note = {"app": "Google Chrome", "summary": "Alex", "body": "web.whatsapp.com Hey are you online?"}
        sup, reason = should_suppress_notification(wa_note, active_window="(2) WhatsApp - Google Chrome")
        self.assertTrue(sup)
        self.assertEqual(reason, "active-whatsapp")

        sender_note = {"app": "Telegram", "summary": "Saddeeq", "body": "Let's deploy"}
        sup2, reason2 = should_suppress_notification(sender_note, active_window="Saddeeq - Telegram Desktop")
        self.assertTrue(sup2)
        self.assertIn("active-", reason2)

        # 2) Suppressed during active voice conversation or within 3-minute per-sender cooldown
        self.assertTrue(should_suppress_notification(sender_note, in_conversation=True)[0])
        self.assertTrue(
            should_suppress_notification(sender_note, last_sender_ts=100.0, now_ts=210.0, cooldown_sec=180.0)[0]
        )
        self.assertFalse(
            should_suppress_notification(
                sender_note,
                active_window="kali-voice-assistant - Antigravity IDE",
                last_sender_ts=100.0,
                now_ts=320.0,
                cooldown_sec=180.0,
            )[0]
        )

        # 3) Auto-learns to silence a notification source after being ignored 3 times in a row
        with tempfile.TemporaryDirectory() as tmp:
            kn = SystemKnowledge(Path(tmp) / "kn.json", search_roots=(Path(tmp),))
            self.assertFalse(kn.is_notification_muted("Google Chrome", "Instagram"))
            self.assertFalse(kn.record_notification_outcome("Google Chrome", "Instagram", was_read=False))
            self.assertFalse(kn.record_notification_outcome("Google Chrome", "Instagram", was_read=False))
            self.assertTrue(kn.record_notification_outcome("Google Chrome", "Instagram", was_read=False))
            self.assertTrue(kn.is_notification_muted("Google Chrome", "Instagram"))
            self.assertEqual(kn.unmute_notification_source("Instagram"), 1)
            self.assertFalse(kn.is_notification_muted("Google Chrome", "Instagram"))

            kn.record_active_window("WhatsApp - Google Chrome")
            self.assertIn("WhatsApp Web", kn.prompt_context())

        # 4) Conversational 'how are you doing' returns natural greeting, NOT system_status
        greet = parse_offline("how are you doing")
        self.assertIsNotNone(greet)
        self.assertIn(greet.action, ("answer", "chat_reply"))
        self.assertIn("sir", greet.args["text"].lower())

        mute_cmd = parse_offline("mute notifications from Instagram")
        self.assertIsNotNone(mute_cmd)
        self.assertEqual(mute_cmd.action, "mute_notifications")
        self.assertEqual(mute_cmd.args["source"], "Instagram")

    def test_full_pc_file_crud_antigravity_status_and_reply_fallback(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trash_dir = root / "trash"
            old_trash = os.environ.get("KVA_TRASH_DIR")
            os.environ["KVA_TRASH_DIR"] = str(trash_dir)
            try:
                kn = SystemKnowledge(root / "kn.json", search_roots=(root,))
                actions = KaliActions(Config(tts_enabled=False), knowledge=kn)

                # 1) Create / write -> read -> edit -> rename/move -> delete to Trash
                demo_file = root / "notes" / "plan.txt"
                w_res = actions.write_file_content(str(demo_file), "alpha = 1\nbeta = 2\n")
                self.assertTrue(w_res.ok)
                self.assertTrue(demo_file.exists())

                r_res = actions.read_file_content(str(demo_file))
                self.assertTrue(r_res.ok)
                self.assertIn("alpha = 1", r_res.message)

                e_res = actions.edit_file_content(str(demo_file), "beta = 2", "beta = 99")
                self.assertTrue(e_res.ok)
                self.assertIn("beta = 99", demo_file.read_text(encoding="utf-8"))

                renamed = root / "notes" / "plan_v2.txt"
                m_res = actions.move_or_rename(str(demo_file), "plan_v2.txt")
                self.assertTrue(m_res.ok)
                self.assertTrue(renamed.exists())

                # Trash delete is recoverable (not permanent)
                d_res = actions.delete_path(str(renamed), permanent=False)
                self.assertTrue(d_res.ok)
                self.assertFalse(renamed.exists())

                # Antigravity status executes cleanly
                ag_status = actions.antigravity_status()
                self.assertTrue(ag_status.ok)
            finally:
                if old_trash is None:
                    os.environ.pop("KVA_TRASH_DIR", None)
                else:
                    os.environ["KVA_TRASH_DIR"] = old_trash

        # 2) 'open WhatsApp web' routes to open_whatsapp (not generic open_app)
        wa_web = parse_offline("open WhatsApp web")
        self.assertIsNotNone(wa_web)
        self.assertEqual(wa_web.action, "open_whatsapp")

        # 3) 'check my anti-gravity' routes to antigravity_status
        ag_q = parse_offline("check my anti-gravity")
        self.assertIsNotNone(ag_q)
        self.assertEqual(ag_q.action, "antigravity_status")

        # 4) Graceful reply fallback when Gemini sends a conversational reply without action name
        graceful = _validated_intent(
            {"reply": "My apologies, sir — checking Antigravity right away."},
            "correction",
            0.9,
        )
        self.assertIsNotNone(graceful)
        self.assertEqual(graceful.action, "answer")
        self.assertIn("Antigravity", graceful.args["text"])

        # 5) Full PC Access (auto_confirm=True) allows normal HIGH actions without blocking,
        #    while STILL requiring confirmation on CRITICAL OS-destructive actions!
        self.assertTrue(
            confirm_if_needed(
                "write_file_content",
                "Write user file",
                {"path": "/home/saddeeq/demo.txt"},
                auto_confirm=True,
                prompt_fn=lambda _p: False,
            )
        )
        self.assertFalse(
            confirm_if_needed(
                "run_shell",
                "Wipe tmp",
                {"command": "rm -rf /tmp/demo"},
                auto_confirm=True,
                prompt_fn=lambda _p: False,
            )
        )
        self.assertFalse(
            confirm_if_needed(
                "delete_path",
                "Permanent delete",
                {"path": "/home/saddeeq/demo.txt", "permanent": True},
                auto_confirm=True,
                prompt_fn=lambda _p: False,
            )
        )

    def test_unified_logs_self_learning_retrieval_and_inspect_self(self) -> None:
        from assistant.router import CommandRouter

        cfg_default = Config(tts_enabled=False)
        # All log, conversation, notes, and knowledge files live together under kali-voice-assistant/logs/
        self.assertEqual(cfg_default.log_file.parent.name, "logs")
        self.assertEqual(cfg_default.conversations_file.parent, cfg_default.log_file.parent)
        self.assertEqual(cfg_default.knowledge_file.parent, cfg_default.log_file.parent)
        self.assertEqual(cfg_default.notes_file.parent, cfg_default.log_file.parent)

        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            kn = SystemKnowledge(
                logs_dir / "knowledge.json",
                conversations_path=logs_dir / "conversations.jsonl",
                unified_log_path=logs_dir / "fox-unified.log",
                search_roots=(Path(tmp),),
            )
            kn.append_unified_log("HEARD", "open sankara pos")
            self.assertTrue((logs_dir / "fox-unified.log").exists())

            # Simulate an STT mishearing followed immediately by the corrected command
            kn.append_conversation_turn(
                user_text="open wireshrk",
                action="unmatched",
                args={},
                ok=False,
                reply="Did you mean open wireshark?",
            )
            kn.append_conversation_turn(
                user_text="open wireshark",
                action="open_app",
                args={"app": "wireshark"},
                ok=True,
                reply="wireshark is up, sir.",
            )
            # Router now recognizes the learned mishearing in 0ms offline!
            router = CommandRouter(Config(tts_enabled=False, llm_backend="offline"), knowledge=kn)
            learned_intent = router.route("open wireshrk")
            self.assertIsNotNone(learned_intent)
            self.assertEqual(learned_intent.action, "open_app")
            self.assertEqual(learned_intent.args["app"], "wireshark")

            # Few-shot retrieval finds relevant past turns
            kn.append_conversation_turn(
                user_text="how do we deploy solunex backend",
                action="answer",
                args={"text": "Use Docker Compose on port 8080, sir."},
                ok=True,
                reply="Use Docker Compose on port 8080, sir.",
            )
            sim = kn.retrieve_similar_turns("deploy solunex backend today")
            self.assertGreaterEqual(len(sim), 1)
            self.assertIn("Docker Compose", sim[0]["reply"])

            # inspect_self routes both clean and Whisper-misheard ('insect yourself') and runs cleanly
            self.assertEqual(parse_offline("can you inspect yourself").action, "inspect_self")
            self.assertEqual(parse_offline("yeah can you insect yourself").action, "inspect_self")
            act = KaliActions(Config(tts_enabled=False), knowledge=kn)
            diag = act.inspect_self()
            self.assertTrue(diag.ok)
            self.assertIn("Self-inspection complete", diag.message)

            # answer() never crashes when Gemini omits args['text'] and puts reply in 'reply'
            fixed_ans = _validated_intent({"action": "answer", "args": {}, "reply": "Standing by, sir."}, "hi", 0.9)
            self.assertIsNotNone(fixed_ans)
            self.assertEqual(fixed_ans.args["text"], "Standing by, sir.")
            self.assertTrue(act.answer().ok)


class TestMobileRemote(unittest.TestCase):
    def _req(self, url: str, method: str = "GET", body: dict | None = None, token: str = "") -> tuple[int, str]:
        import json
        import urllib.error
        import urllib.request

        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_auth_telemetry_and_confirmation_flow(self) -> None:
        import json
        from assistant.mobile import MobileRemoteServer

        cfg = Config(tts_enabled=False, remote_host="127.0.0.1", remote_port=0, remote_pin="246810")
        assistant = VoiceAssistant(cfg)
        server = MobileRemoteServer(assistant)
        _host, port = server.start_background()
        base = f"http://127.0.0.1:{port}"
        try:
            # Public PWA assets
            code, html = self._req(f"{base}/")
            self.assertEqual(code, 200)
            self.assertIn("FOX // MOBILE DECK", html)

            code, manifest_raw = self._req(f"{base}/manifest.json")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(manifest_raw)["display"], "standalone")

            # Protected endpoint rejects unauthenticated call
            code, _ = self._req(f"{base}/api/telemetry")
            self.assertEqual(code, 401)

            # Wrong PIN rejected
            code, _ = self._req(f"{base}/api/auth", "POST", {"pin": "000000"})
            self.assertEqual(code, 403)

            # Valid PIN issues token
            code, auth_raw = self._req(f"{base}/api/auth", "POST", {"pin": "246810"})
            self.assertEqual(code, 200)
            token = json.loads(auth_raw)["token"]

            # Telemetry works with token
            code, tel_raw = self._req(f"{base}/api/telemetry", token=token)
            self.assertEqual(code, 200)
            self.assertIn("ram_pct", json.loads(tel_raw))

            # Safe command executes immediately
            code, cmd_raw = self._req(f"{base}/api/command", "POST", {"command": "what time is it"}, token=token)
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(cmd_raw)["ok"])

            # High-risk command requires confirmation and can be cancelled
            code, risky_raw = self._req(
                f"{base}/api/command",
                "POST",
                {"command": "run command touch /tmp/fox_mobile_confirm_test"},
                token=token,
            )
            risky = json.loads(risky_raw)
            self.assertEqual(code, 200)
            self.assertTrue(risky["needs_confirmation"])

            code, cancel_raw = self._req(
                f"{base}/api/confirm",
                "POST",
                {"pending_id": risky["pending_id"], "approve": False},
                token=token,
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(cancel_raw)["message"], "Cancelled.")
        finally:
            server.stop()


class TestAndroidMode(unittest.TestCase):
    def test_android_intents(self) -> None:
        self.assertEqual(parse_offline("turn on flashlight").action, "torch")
        self.assertTrue(parse_offline("turn on flashlight").args["on"])
        self.assertFalse(parse_offline("flashlight off").args["on"])
        self.assertEqual(parse_offline("vibrate").action, "vibrate")
        self.assertEqual(parse_offline("read clipboard").action, "read_clipboard")
        self.assertEqual(parse_offline("notify hello world").args["message"], "hello world")
        self.assertEqual(parse_offline("open youtube.com").action, "open_url")
        self.assertIn(parse_offline("search google for kali").action, ("open_url", "web_search"))
        self.assertEqual(parse_offline("call +2348012345678").action, "make_call")

    def test_natural_speech_prefixes(self) -> None:
        intent = parse_offline("Hey Fox, can you please open whatsapp?")
        self.assertIsNotNone(intent)
        self.assertIn(intent.action, ("open_app", "open_whatsapp"))

    def test_conversational_replies(self) -> None:
        intent = parse_offline("how are you")
        self.assertIsNotNone(intent)
        self.assertEqual(intent.action, "chat_reply")
        cfg = Config(tts_enabled=False)
        res = VoiceAssistant(cfg).handle_text("how are you")
        self.assertTrue(res.ok)
        self.assertIn("systems", res.message.lower())

    def test_android_message_and_nav_intents(self) -> None:
        self.assertEqual(parse_offline("read my latest messages").action, "read_messages")
        self.assertEqual(parse_offline("check notifications").action, "read_notifications")
        sms = parse_offline("send sms 08012345678 saying I am on my way")
        self.assertEqual(sms.action, "send_sms")
        self.assertEqual(sms.args["number"], "08012345678")
        self.assertIn("on my way", sms.args["message"])
        wa = parse_offline("whatsapp 2348012345678 saying Hello there")
        self.assertEqual(wa.action, "whatsapp_message")
        self.assertIn(parse_offline("read my screen").action, ("see_screen", "read_screen"))
        self.assertEqual(parse_offline("go home").args["action"], "home")
        back_res = parse_offline("go back")
        self.assertIn(back_res.action, ("press_key", "screen_nav"))
        scroll_res = parse_offline("scroll down")
        self.assertIn(scroll_res.action, ("scroll_screen", "screen_nav"))
        self.assertEqual(parse_offline("tap 540 1200").args, {"x": 540, "y": 1200})
        self.assertEqual(parse_offline("type hello fox").args["text"], "hello fox")

    def test_android_risk_levels(self) -> None:
        self.assertEqual(classify_action("torch", {"on": True}), RiskLevel.LOW)
        self.assertEqual(classify_action("vibrate"), RiskLevel.LOW)
        self.assertEqual(classify_action("read_messages"), RiskLevel.LOW)
        self.assertEqual(classify_action("read_screen"), RiskLevel.LOW)
        self.assertEqual(classify_action("screen_nav", {"action": "home"}), RiskLevel.LOW)
        self.assertEqual(classify_action("tap_screen", {"x": 1, "y": 2}), RiskLevel.MEDIUM)
        self.assertEqual(classify_action("make_call", {"number": "12345"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("send_sms", {"number": "12345", "message": "hi"}), RiskLevel.HIGH)
        self.assertEqual(classify_action("whatsapp_message", {"number": "12345", "message": "hi"}), RiskLevel.HIGH)

    def test_android_mode_init_and_help(self) -> None:
        cfg = Config(tts_enabled=False)
        assistant = VoiceAssistant(cfg, android_mode=True)
        self.assertTrue(assistant.android_mode)
        res = assistant.handle_text("help")
        self.assertTrue(res.ok)
        self.assertIn("a52 5g", res.message.lower())

        # Call & SMS must ask confirmation
        res_call = assistant.handle_text("call 08012345678", confirm_fn=lambda _p: False)
        self.assertFalse(res_call.ok)
        self.assertEqual(res_call.message, "Cancelled.")
        res_sms = assistant.handle_text("send sms 08012345678 saying hi", confirm_fn=lambda _p: False)
        self.assertFalse(res_sms.ok)
        self.assertEqual(res_sms.message, "Cancelled.")


if __name__ == "__main__":
    unittest.main()
