"""Main orchestrator tying together VoiceIO, CommandRouter, Safety, and KaliActions."""

from __future__ import annotations

import datetime as dt
import html
import platform
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from assistant.actions import ActionResult, KaliActions
from assistant.knowledge import DEFAULT_KNOWLEDGE_FILE, SystemKnowledge
from assistant.mcp_client import MCPManager
from assistant.router import CommandRouter, Intent, parse_offline, suggest_commands
from assistant.safety import confirm_if_needed, risk_details
from assistant.voice import STOP_INTERRUPT_WORDS, VoiceIO, WakeWordListener, classify_interrupt_utterance
from config import Config, load_saved_settings


EXIT_WORDS = {"exit", "quit", "bye", "goodbye", "stop assistant"}
RESET_WORDS = {"forget", "reset chat", "clear memory", "forget everything", "new chat"}
REPEAT_WORDS = {"repeat", "again", "do that again", "run that again"}
CLOSE_IT_WORDS = {"close it", "close that", "shut it", "kill it"}
READ_CONFIRM_WORDS = {"read", "read it", "yes", "yeah", "yep", "sure", "tell me", "go ahead", "please read"}
IGNORE_CONFIRM_WORDS = {"ignore", "ignore it", "no", "nope", "dismiss", "skip", "leave it", "never mind"}
MAX_MEMORY_TURNS = 10


def parse_dbus_notify_block(block: str) -> dict | None:
    """Parse a single `org.freedesktop.Notifications.Notify` block from dbus-monitor.

    Notify signature: (s app_name, u replaces_id, s app_icon, s summary, s body, as actions, ...)
    Stops at the `array [` section and slices each `string "..."` by field boundaries so
    unescaped double quotes inside Chrome/WhatsApp HTML links (e.g. `<a href="...">`)
    never truncate or blank out the message body.
    """
    head = re.split(r"^\s*array\s*\[", block, maxsplit=1, flags=re.MULTILINE)[0]
    field_starts = list(re.finditer(r'^\s*string\s+"', head, flags=re.MULTILINE))
    if len(field_starts) < 3:
        return None

    strings: list[str] = []
    for idx, match in enumerate(field_starts):
        content_start = match.end()
        if idx + 1 < len(field_starts):
            raw_slice = head[content_start : field_starts[idx + 1].start()]
        else:
            raw_slice = head[content_start:]
        # Trim trailing D-Bus scalar fields (e.g. `uint32 0`) and closing quote
        raw_slice = re.split(r"^\s*(?:uint32|int32|boolean|byte|double)\s+", raw_slice, maxsplit=1, flags=re.MULTILINE)[0]
        raw_slice = raw_slice.rstrip()
        if raw_slice.endswith('"'):
            raw_slice = raw_slice[:-1]
        strings.append(raw_slice.strip())

    def _clean_field(raw: str) -> str:
        # Remove anchor wrapper tags and HTML tags, then decode entities
        no_tags = re.sub(r"</?(?:a|b|i|u|span|div|p|br|img|font)\b[^>]*>", " ", raw, flags=re.IGNORECASE)
        no_tags = re.sub(r"<[^>]+>", " ", no_tags)
        unescaped = html.unescape(no_tags)
        return re.sub(r"\s+", " ", unescaped).strip()

    app_name = _clean_field(strings[0])
    summary = _clean_field(strings[2] if len(strings) >= 3 else "")
    body = _clean_field(strings[3] if len(strings) >= 4 else "")
    if body.lower() in ("default", "normal", "low", "critical"):
        body = ""
    if not summary and not body:
        return None
    return {
        "app": app_name or "System",
        "summary": summary,
        "body": body,
    }


def classify_notification_reply(answer: str) -> str:
    """Classify user speech after a notification prompt into 'read', 'ignore', or 'command'."""
    cleaned = re.sub(r"[?!.,]+$", "", answer.strip().lower()).strip()
    for pat in (
        r"^(?:hey\s+fox|ok\s+fox|okay\s+fox|fox)[\s,:-]*",
        r"^(?:i\s+said|please|just|go\s+ahead\s+and)\s+",
    ):
        cleaned = re.sub(pat, "", cleaned).strip()
    if not cleaned:
        return "ignore"
    if (
        cleaned in IGNORE_CONFIRM_WORDS
        or re.search(r"\b(don't read|do not read|ignore|skip|dismiss|not now|later|never mind)\b", cleaned)
    ):
        return "ignore"
    if (
        cleaned in READ_CONFIRM_WORDS
        or re.search(r"\b(read|yes|yeah|yep|sure|tell me|what does it say|go ahead|hear it)\b", cleaned)
    ):
        return "read"
    if parse_offline(answer) is not None:
        return "command"
    return "ignore"


_GENERIC_WINDOW_WORDS: set[str] = {
    "google",
    "chrome",
    "mozilla",
    "firefox",
    "chromium",
    "brave",
    "system",
    "new",
    "message",
    "messages",
    "notification",
    "notifications",
    "alert",
    "www",
    "com",
    "org",
    "net",
    "http",
    "https",
    "web",
}

_NOISY_GENERIC_BODIES: tuple[str, ...] = (
    "you have unseen notifications",
    "desktop notifications are enabled",
    "checking for new messages",
    "connected to phone",
)


def should_suppress_notification(
    note: dict,
    *,
    active_window: str = "",
    in_conversation: bool = False,
    is_muted: bool = False,
    last_sender_ts: float = 0.0,
    now_ts: float = 0.0,
    cooldown_sec: float = 180.0,
) -> tuple[bool, str]:
    """Decide if a desktop notification should stay silent instead of interrupting the user."""
    if is_muted:
        return True, "learned-muted"
    if in_conversation:
        return True, "in-conversation"

    app = str(note.get("app") or "").strip().lower()
    summary = str(note.get("summary") or "").strip().lower()
    body = str(note.get("body") or "").strip().lower()

    for noisy in _NOISY_GENERIC_BODIES:
        if noisy in body and len(body) < len(noisy) + 35:
            return True, "generic-banner"

    win_low = (active_window or "").strip().lower()
    if win_low:
        # If user is actively looking at WhatsApp, Instagram, Gmail, Telegram, Discord, or that specific sender's chat
        for app_kw in ("whatsapp", "instagram", "telegram", "discord", "slack", "gmail", "youtube"):
            if app_kw in win_low and (app_kw in app or app_kw in summary or app_kw in body):
                return True, f"active-{app_kw}"

        # Token match: if sender/contact name (e.g. "Alex", "Saddeeq") is in the focused window title
        clean_sum = re.sub(r"^\(\d+\)\s*", "", summary)
        tokens = [
            t
            for t in re.findall(r"[a-z0-9]{3,}", clean_sum)
            if t not in _GENERIC_WINDOW_WORDS and not t.isdigit()
        ]
        if tokens and any(re.search(rf"\b{re.escape(tok)}\b", win_low) for tok in tokens):
            return True, "active-sender-window"

    if last_sender_ts > 0.0 and now_ts > 0.0 and (now_ts - last_sender_ts) < cooldown_sec:
        return True, "sender-cooldown"

    return False, ""


def spoken_summary(text: str, *, max_chars: int = 200) -> str:
    """Shorten verbose command output into a crisp spoken reply."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    first = lines[0]
    if len(lines) > 2 and (first.endswith(":") or first.startswith("Exit ")):
        return f"{first} Showing full details on screen."
    combined = re.sub(r"\s+", " ", " ".join(lines[:2])).strip()
    if len(combined) > max_chars:
        return combined[: max_chars - 3].rstrip() + "..."
    return combined


class VoiceAssistant:
    def __init__(self, config: Config, *, android_mode: bool | None = None) -> None:
        from assistant.android_actions import AndroidActions, is_termux
        from assistant.android_voice import TermuxVoiceIO

        self.config = config
        self.android_mode = is_termux() if android_mode is None else android_mode
        self.mcp = MCPManager()
        self.knowledge = SystemKnowledge(
            config.knowledge_file,
            conversations_path=config.conversations_file,
            unified_log_path=config.log_file,
        )
        if self.android_mode:
            self.actions = AndroidActions(config)
            self.voice = TermuxVoiceIO(config)
        else:
            self.actions = KaliActions(config, mcp=self.mcp, knowledge=self.knowledge)
            self.voice = VoiceIO(config)
        self.router = CommandRouter(
            config,
            knowledge=self.knowledge if self._persist_logs_enabled() else None,
        )
        if self._persist_logs_enabled() and hasattr(self.voice, "set_log_callback"):
            self.voice.set_log_callback(self.knowledge.append_unified_log)
        proj_names = ", ".join(p.get("name", "") for p in list(self.knowledge.data.get("projects", {}).values())[:15])
        if proj_names and hasattr(self.voice, "set_extra_vocabulary"):
            self.voice.set_extra_vocabulary(proj_names)
        if hasattr(self.actions, "set_notify_callback"):
            self.actions.set_notify_callback(self._on_background_notify)
        self.memory: list[dict] = []
        self.last_app: str | None = None
        self.last_command: str | None = None
        self.last_notification: dict | None = None
        self._last_notif_sig: tuple[str, str, str] = ("", "", "")
        self._last_notif_ts: float = 0.0
        self._sender_notif_ts: dict[tuple[str, str], float] = {}
        self._monitor_stop = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._alert_cooldowns: dict[str, float] = {}
        self._last_online: bool | None = None
        self._config_mtime: float = self._stat_config_mtime()
        # Load MCP servers, background system explorer, and Piper neural voice in background (PC mode)
        if self.config.tts_enabled and not self.android_mode:
            threading.Thread(target=self._init_mcp_quietly, daemon=True).start()
            threading.Thread(target=self.voice.preload_piper, daemon=True).start()
            if not self.config.dry_run:
                self.knowledge.start_background_explorer(interval_sec=900.0)

    def _stat_config_mtime(self) -> float:
        try:
            if self.config.config_file.exists():
                return self.config.config_file.stat().st_mtime
        except OSError:
            pass
        return 0.0

    def reload_config_if_changed(self) -> bool:
        """Hot-reload GUI-saved settings from config.json when modified on disk."""
        mtime = self._stat_config_mtime()
        if mtime <= 0.0 or mtime == self._config_mtime:
            return False
        self._config_mtime = mtime
        saved = load_saved_settings(self.config.config_file)
        if not saved:
            return False
        for key, value in saved.items():
            setattr(self.config, key, value)
        self.voice.set_tts_enabled(bool(self.config.tts_enabled))
        return True

    def _init_mcp_quietly(self) -> None:
        try:
            self.mcp.refresh_tools()
        except Exception:
            pass

    def _should_alert(self, key: str, cooldown_sec: float = 1200.0) -> bool:
        now = time.monotonic()
        if now - self._alert_cooldowns.get(key, 0.0) < cooldown_sec:
            return False
        self._alert_cooldowns[key] = now
        return True

    def check_health_alerts(self) -> list[str]:
        """Return proactive JARVIS-style system alerts (with per-alert cooldowns)."""
        alerts: list[str] = []
        # Battery
        power_dir = Path("/sys/class/power_supply")
        if power_dir.exists():
            for bat in sorted(power_dir.glob("BAT*")):
                cap, st = bat / "capacity", bat / "status"
                if cap.exists() and st.exists():
                    try:
                        pct = int(cap.read_text().strip())
                        status = st.read_text().strip().lower()
                        if pct <= 20 and "discharg" in status and self._should_alert("low_battery", 900.0):
                            alerts.append(f"Sir, battery is down to {pct} percent. I'd recommend plugging in soon.")
                    except (OSError, ValueError):
                        pass
                    break
        # Disk
        try:
            usage = shutil.disk_usage("/")
            if usage.total > 0:
                pct = (usage.used / usage.total) * 100.0
                if pct >= 90.0 and self._should_alert("high_disk", 1800.0):
                    alerts.append(f"Heads up, sir — your root disk is {pct:.0f} percent full.")
        except OSError:
            pass
        # Memory
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            try:
                kv: dict[str, int] = {}
                for line in meminfo.read_text().splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        first = v.strip().split()[0]
                        if first.isdigit():
                            kv[k.strip()] = int(first)
                total = kv.get("MemTotal", 0)
                avail = kv.get("MemAvailable", 0)
                if total > 0:
                    used_pct = ((total - avail) / total) * 100.0
                    if used_pct >= 92.0 and self._should_alert("high_ram", 900.0):
                        alerts.append(f"Sir, memory usage just spiked to {used_pct:.0f} percent.")
            except OSError:
                pass
        return alerts

    def start_monitor(self, interval: float = 60.0) -> None:
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        self._monitor_stop.clear()

        def _watch() -> None:
            while not self._monitor_stop.wait(interval):
                if self.config.tts_enabled and not self.config.dry_run:
                    win = self._active_window_title()
                    if win:
                        self.knowledge.record_active_window(win)
                for alert in self.check_health_alerts():
                    self._on_background_notify(alert)

        self._monitor_thread = threading.Thread(target=_watch, name="fox-health-monitor", daemon=True)
        self._monitor_thread.start()

    def stop_monitor(self) -> None:
        self._monitor_stop.set()
        self.knowledge.stop()

    def _on_background_notify(self, message: str) -> None:
        self._log(f"NOTIFY: {message}")
        self.voice.speak(message)

    def _persist_logs_enabled(self) -> bool:
        return not self.config.dry_run and (
            self.config.tts_enabled or self.config.knowledge_file != DEFAULT_KNOWLEDGE_FILE
        )

    def _log(self, text: str) -> None:
        if not self._persist_logs_enabled():
            return
        self.knowledge.append_unified_log("CORE", text)

    def _remember(self, user_text: str, action: str, args: dict, ok: bool, reply: str) -> None:
        snippet = re.sub(r"\s+", " ", reply).strip()[:180]
        self.memory.append(
            {
                "user": user_text,
                "action": action,
                "args": args,
                "ok": ok,
                "reply": snippet,
            }
        )
        if len(self.memory) > MAX_MEMORY_TURNS:
            self.memory = self.memory[-MAX_MEMORY_TURNS:]

        if ok and action == "open_app" and args.get("app"):
            self.last_app = str(args["app"])
        elif ok and action == "close_app" and self.last_app and str(args.get("app", "")).lower() == self.last_app.lower():
            self.last_app = None

    def reset_memory(self) -> None:
        self.memory.clear()
        self.last_app = None
        self.last_command = None

    def _active_window_title(self) -> str:
        if not shutil.which("xdotool"):
            return ""
        try:
            import subprocess

            proc = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowname"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            return proc.stdout.strip()[:90] if proc.returncode == 0 else ""
        except Exception:
            return ""

    def build_context(self, query: str = "") -> str:
        """Build a concise Kali + live system + conversation context block for the AI brain."""
        now = dt.datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
        parts = [
            f"Time: {now}",
            f"Host: {platform.node()} ({platform.system()} {platform.release()})",
        ]
        win = self._active_window_title()
        if win:
            parts.append(f"Active window: {win}")
        try:
            parts.append(self.actions.system_status().message)
        except Exception:
            pass
        if self.last_app:
            parts.append(f"Last opened app: {self.last_app}")
        know_ctx = self.knowledge.prompt_context(query=query)
        if know_ctx:
            parts.append(know_ctx)
        mcp_summary = self.mcp.tool_prompt_summary()
        if mcp_summary:
            parts.append(mcp_summary)
        if self.memory:
            parts.append("Recent conversation:")
            for turn in self.memory[-6:]:
                status = "ok" if turn["ok"] else "error"
                parts.append(
                    f"- User: {turn['user']} -> {turn['action']}({status}): {turn['reply']}"
                )
        return "\n".join(parts)

    def _prompt_confirm(self, prompt: str) -> bool:
        try:
            answer = input(prompt).strip().lower()
            return answer in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            return False

    def _execute_single(
        self,
        cleaned: str,
        action: str,
        args: dict,
        description: str,
        *,
        started: float,
        confirm_fn: Callable[[str], bool] | None,
        on_event: Callable[[dict], None] | None,
    ) -> ActionResult:
        risk_enum, risk_reason = risk_details(action, args)
        risk = risk_enum.value
        allowed = confirm_if_needed(
            action,
            description or f"{action} {args}",
            args,
            auto_confirm=self.config.auto_confirm,
            prompt_fn=confirm_fn or self._prompt_confirm,
        )
        if not allowed:
            self._log(f"CANCELLED: {action} {args}")
            if on_event:
                on_event({
                    "input": cleaned,
                    "action": action,
                    "args": args,
                    "risk": risk,
                    "reason": risk_reason,
                    "status": "cancelled",
                    "ms": int((time.monotonic() - started) * 1000),
                })
            return ActionResult(False, "Cancelled.")

        result = self.actions.execute(action, args)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        self._log(f"ACTION: {action} {args} -> ok={result.ok}")
        self._remember(cleaned, action, args, result.ok, result.message)
        if self._persist_logs_enabled():
            usage_target = str(args.get("app") or args.get("target") or args.get("url") or "")
            if result.ok:
                self.knowledge.record_usage(action, usage_target)
            self.knowledge.append_conversation_turn(
                user_text=cleaned,
                action=action,
                args=args,
                ok=result.ok,
                reply=result.message,
                latency_ms=elapsed_ms,
            )
        if on_event:
            on_event({
                "input": cleaned,
                "action": action,
                "args": args,
                "risk": risk,
                "reason": risk_reason,
                "status": "ok" if result.ok else "error",
                "ms": int((time.monotonic() - started) * 1000),
            })
        return result

    def handle_text(
        self,
        text: str,
        *,
        confirm_fn: Callable[[str], bool] | None = None,
        on_event: Callable[[dict], None] | None = None,
    ) -> ActionResult:
        cleaned = text.strip()
        if not cleaned:
            return ActionResult(False, "Empty command.")

        self.reload_config_if_changed()
        low = re.sub(r"[?!.,]+$", "", cleaned.lower()).strip()
        started = time.monotonic()
        self._log(f"INPUT: {cleaned}")

        # Instant silence / stop-talking words (never misrouted to 'shutdown' or 'unmatched')
        if low in STOP_INTERRUPT_WORDS:
            self.voice.stop_speaking()
            return ActionResult(True, "")

        # Built-in memory & follow-up shortcuts (work offline too)
        if low in RESET_WORDS:
            self.reset_memory()
            return ActionResult(True, "Memory cleared, sir. Fresh context ready.")

        if low in REPEAT_WORDS:
            if not self.last_command:
                return ActionResult(False, "Nothing to repeat yet, sir.")
            cleaned = self.last_command

        if re.search(r"\b(read (?:my )?last (?:notification|message)|any new messages|what was that notification)\b", low):
            if not self.last_notification:
                return ActionResult(True, "No recent notifications, sir.")
            n = self.last_notification
            msg = f"From {n['summary']} on {n['app']}: {n['body']}" if n["body"] else f"From {n['app']}: {n['summary']}"
            return ActionResult(True, msg)

        intent: Intent | None = None
        if low in CLOSE_IT_WORDS and self.last_app:
            intent = Intent("close_app", {"app": self.last_app}, f"Close {self.last_app}")
        else:
            intent = self.router.route(cleaned, context=self.build_context(query=cleaned))

        if intent is None:
            if self.router.last_error:
                err_low = self.router.last_error.lower()
                if any(
                    k in err_low
                    for k in (
                        "name resolution",
                        "errno -3",
                        "network is unreachable",
                        "timed out",
                        "ssl",
                        "eof",
                        "connection",
                    )
                ):
                    msg = "My internet connection is offline right now, sir. Local commands and offline AI are standing by."
                else:
                    msg = f"{self.router.last_error} Try again or switch LLM backend in Engine Config."
            else:
                hints = suggest_commands(cleaned)
                hint_str = f" Did you mean: {', '.join(repr(h) for h in hints)}?" if hints else ""
                msg = (
                    f"I didn't understand '{cleaned}'.{hint_str} "
                    "Say 'help' for examples, or enable Ollama/Gemini in settings."
                )
            self._log(f"UNMATCHED: {cleaned}")
            self._remember(cleaned, "unmatched", {}, False, msg)
            if self._persist_logs_enabled():
                self.knowledge.append_conversation_turn(
                    user_text=cleaned,
                    action="unmatched",
                    args={},
                    ok=False,
                    reply=msg,
                    latency_ms=int((time.monotonic() - started) * 1000),
                )
            if on_event:
                on_event({
                    "input": cleaned,
                    "action": "unmatched",
                    "args": {},
                    "risk": "low",
                    "reason": self.router.last_error or "",
                    "status": "unmatched",
                    "ms": int((time.monotonic() - started) * 1000),
                })
            return ActionResult(False, msg)

        if low not in REPEAT_WORDS:
            self.last_command = cleaned

        if intent.learn:
            if self.knowledge.learn_fact(intent.learn):
                self._log(f"LEARNED: {intent.learn}")

        # Multi-step plan execution (safely confirms each high-risk step)
        if len(intent.steps) > 1:
            messages: list[str] = []
            all_ok = True
            for step in intent.steps:
                res = self._execute_single(
                    cleaned,
                    step["action"],
                    step.get("args", {}),
                    f"{step['action']} {step.get('args', {})}",
                    started=started,
                    confirm_fn=confirm_fn,
                    on_event=on_event,
                )
                messages.append(res.message)
                if not res.ok:
                    all_ok = False
                    if res.message == "Cancelled.":
                        break
            if all_ok and intent.reply:
                return ActionResult(True, intent.reply, data="\n".join(messages))
            return ActionResult(all_ok, "\n".join(messages))

        res = self._execute_single(
            cleaned,
            intent.action,
            intent.args,
            intent.description or f"{intent.action} {intent.args}",
            started=started,
            confirm_fn=confirm_fn,
            on_event=on_event,
        )
        if intent.action == "run_shell" and res.data:
            smart = self.router.summarize_output(cleaned, res.data, ok=res.ok)
            if smart:
                return ActionResult(res.ok, smart, data=res.data)
        if res.ok and intent.reply and intent.action not in (
            "answer",
            "network_info",
            "list_files",
            "find_files",
            "read_file_content",
            "list_notes",
            "read_clipboard",
            "see_screen",
            "screen_agent",
            "open_whatsapp",
            "antigravity_status",
            "inspect_self",
            "list_open_windows",
            "help",
            "run_shell",
            "ask_antigravity",
            "explore_system",
            "list_learned",
        ):
            return ActionResult(True, intent.reply, data=res.message)
        return res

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
                self.voice.speak("Shutting down assistant, sir. See you!")
                break
            result = self.handle_text(user_text)
            self.voice.speak(spoken_summary(result.message))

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
            self.voice.speak(spoken_summary(result.message))

    def _start_unlock_watcher(self, on_unlock: Callable[[], None]) -> threading.Event:
        """Watch desktop screen-unlock signals via dbus-monitor and invoke on_unlock."""
        import shutil
        import subprocess

        stop_ev = threading.Event()
        if not shutil.which("dbus-monitor"):
            return stop_ev

        def _watch() -> None:
            cmd = [
                "dbus-monitor",
                "--session",
                "type='signal',interface='org.freedesktop.ScreenSaver',member='ActiveChanged'",
                "type='signal',interface='org.gnome.ScreenSaver',member='ActiveChanged'",
                "type='signal',interface='org.xfce.ScreenSaver',member='ActiveChanged'",
            ]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            except OSError:
                return
            try:
                assert proc.stdout is not None
                saw_active_changed = False
                for line in proc.stdout:
                    if stop_ev.is_set():
                        break
                    if "member=ActiveChanged" in line:
                        saw_active_changed = True
                        continue
                    if saw_active_changed and "boolean false" in line:
                        saw_active_changed = False
                        on_unlock()
                    elif saw_active_changed and "boolean true" in line:
                        saw_active_changed = False
            finally:
                try:
                    proc.terminate()
                except Exception:
                    pass

        threading.Thread(target=_watch, name="fox-unlock-watcher", daemon=True).start()
        return stop_ev

    def _start_notification_watcher(self, on_notification: Callable[[dict], None]) -> threading.Event:
        """Watch desktop notifications (WhatsApp, email, social, system alerts) via dbus-monitor."""
        import subprocess

        stop_ev = threading.Event()
        if not shutil.which("dbus-monitor"):
            return stop_ev

        def _watch() -> None:
            cmd = [
                "dbus-monitor",
                "--session",
                "type='method_call',interface='org.freedesktop.Notifications',member='Notify'",
            ]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            except OSError:
                return
            try:
                assert proc.stdout is not None
                lines: list[str] = []
                in_notify = False
                for line in proc.stdout:
                    if stop_ev.is_set():
                        break
                    if "member=Notify" in line:
                        if in_notify and lines:
                            parsed = parse_dbus_notify_block("\n".join(lines))
                            if parsed:
                                on_notification(parsed)
                        lines = []
                        in_notify = True
                        continue
                    if in_notify:
                        if line.startswith(("method call ", "method return ", "signal ", "error ")):
                            parsed = parse_dbus_notify_block("\n".join(lines))
                            if parsed:
                                on_notification(parsed)
                            lines = []
                            in_notify = False
                        else:
                            lines.append(line)
            finally:
                try:
                    proc.terminate()
                except Exception:
                    pass

        threading.Thread(target=_watch, name="fox-notif-watcher", daemon=True).start()
        return stop_ev

    def run_wake_loop(self) -> None:
        import os

        if not self.voice.has_microphone_stack():
            self.voice.speak(
                "Microphone libraries are missing; falling back to text mode. "
                "Run `./install_kali.sh` on Kali for wake-word mode."
            )
            self.run_text_loop()
            return

        stop_flag = False
        hud = None

        def voice_confirm(prompt: str) -> bool:
            short = re.sub(r"^\[CONFIRM [A-Z]+\]\s*|\s*—\s*proceed\?\s*\[y/N\]:\s*$", "", prompt).strip()
            spoken_q = f"Sir, please confirm: {short}. Say yes or cancel."
            if hud:
                hud.show_status("CONFIRM?")
                hud.show_reply(spoken_q)
            self.voice.speak(spoken_q, wait=True)
            self.voice.play_wake_chime()
            reply = self.voice.listen_once(timeout=6, phrase_time_limit=4, ambient_duration=0.0, wait_for_mic=True)
            if not reply:
                return False
            ans = re.sub(r"[?!.,]+$", "", reply.strip().lower())
            if hud:
                hud.show_heard(reply)
            return bool(re.search(r"\b(yes|yeah|yep|sure|confirm|authorize|proceed|do it|go ahead)\b", ans))

        def on_command(cmd: str) -> None:
            nonlocal stop_flag
            print(f"\nYou (voice)> {cmd}")
            if hud:
                hud.show_heard(cmd)
                hud.show_status("THINKING...")
            if cmd.lower().strip(".,!? ") in EXIT_WORDS:
                msg = "Shutting down wake listener, sir. Goodbye!"
                if hud:
                    hud.show_reply(msg)
                self.voice.speak(msg)
                stop_flag = True
                listener.stop()
                return
            result = self.handle_text(cmd, confirm_fn=voice_confirm)
            if not result.message.strip():
                if hud:
                    hud.show_reply("Standing by, sir.")
                return
            summary = spoken_summary(result.message)
            if hud:
                hud.show_reply(summary)
            self.voice.speak(summary)

        def on_status(s: str) -> None:
            print(f"[Status] {s}")
            if hud:
                hud.show_status(s)

        def on_wake() -> None:
            print("\n[Wake] Activated!")
            self.voice.play_wake_chime()
            if hud:
                hud.show_status("AWAKE")
                hud.show_heard("Listening, sir...")

        def on_transcript(t: str) -> None:
            print(f"[Heard] {t}")
            self._log(f"HEARD: {t}")
            if hud:
                hud.show_heard(t)

        interaction_lock = threading.Lock()

        def _mic_listen_unlocked() -> None:
            listener.pause()
            try:
                if hud:
                    hud.show_status("LISTENING...")
                heard = self.voice.listen_once(on_status=on_status, wait_for_mic=True)
                if heard:
                    on_command(heard)
                else:
                    if hud:
                        hud.show_status("NO SPEECH")
                        hud.show_reply("I didn't catch that, sir.")
            finally:
                listener.resume()
                on_status(f"Wake mode: say '{self.config.wake_word}'")

        def hud_mic_tap() -> None:
            self.voice.stop_speaking()
            if not interaction_lock.acquire(timeout=1.0):
                return
            try:
                _mic_listen_unlocked()
            finally:
                interaction_lock.release()

        def hud_look_tap() -> None:
            on_command("what's on my screen")

        def hud_stop_tap() -> None:
            self.voice.stop_speaking()
            if hud:
                hud.hide()

        def on_unlock() -> None:
            if not interaction_lock.acquire(blocking=False):
                return
            try:
                now = dt.datetime.now()
                time_str = now.strftime("%I:%M %p").lstrip("0")
                date_str = now.strftime("%A, %B %d")
                greeting = f"Welcome back, sir. It's {time_str} on {date_str}. What are we up to?"
                if hud:
                    hud.show_status("WELCOME BACK")
                    hud.show_reply(greeting)
                listener.pause()
                try:
                    barge = self.voice.speak_interruptible(greeting, on_status=on_status)
                finally:
                    listener.resume()
                if barge:
                    if hud:
                        hud.show_heard(barge)
                    kind, next_cmd = classify_interrupt_utterance(barge, self.config.wake_word)
                    if kind == "stop":
                        return
                    if kind == "command" and next_cmd:
                        on_command(next_cmd)
                        return
                _mic_listen_unlocked()
            finally:
                interaction_lock.release()

        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            try:
                from assistant.hud_popup import MiniWakeHUD

                hud = MiniWakeHUD(
                    self.config.assistant_name,
                    on_mic=hud_mic_tap,
                    on_look=hud_look_tap,
                    on_stop=hud_stop_tap,
                    on_chip=on_command,
                )
                hud.start()
                self.voice.set_level_callback(hud.show_level)
            except Exception:
                hud = None

        import queue as _queue

        notif_queue: _queue.Queue[dict] = _queue.Queue()

        def _process_notification(note: dict) -> None:
            app = note.get("app", "System")
            summary = note.get("summary", "")
            body = note.get("body", "")
            sig = (app.lower(), summary.lower(), body.lower())
            now_ts = time.monotonic()
            if sig == self._last_notif_sig and now_ts - self._last_notif_ts < 30.0:
                return
            self._last_notif_sig = sig
            self._last_notif_ts = now_ts
            # Always keep latest notification available for 'read last notification'
            self.last_notification = note

            sender_key = (app.strip().lower(), re.sub(r"^\(\d+\)\s*", "", summary.strip().lower()))
            active_win = self._active_window_title()
            suppressed, reason = should_suppress_notification(
                note,
                active_window=active_win,
                in_conversation=listener.is_in_conversation,
                is_muted=self.knowledge.is_notification_muted(app, summary),
                last_sender_ts=self._sender_notif_ts.get(sender_key, 0.0),
                now_ts=now_ts,
                cooldown_sec=180.0,
            )
            if suppressed:
                print(f"[Notification suppressed ({reason})] {app} | {summary}")
                return

            self._sender_notif_ts[sender_key] = now_ts
            if body:
                prompt = f"Sir, new message on {app} from {summary}. Read it or ignore it?"
            else:
                prompt = f"Sir, new notification on {app} from {summary}. Read or ignore?"
            print(f"[Notification] {app} | {summary} | {body[:120]}")
            if not interaction_lock.acquire(timeout=1.0):
                return
            listener.pause()
            try:
                if hud:
                    hud.show_status("NOTIFICATION")
                    hud.show_reply(f"{app}: {summary}")
                answer = self.voice.speak_interruptible(prompt, on_status=on_status)
                if not answer:
                    time.sleep(0.2)
                    self.voice.play_wake_chime()
                    for attempt in range(2):
                        answer = self.voice.listen_once(
                            timeout=7 if attempt == 0 else 5,
                            phrase_time_limit=5,
                            ambient_duration=0.0,
                            on_status=on_status,
                            wait_for_mic=True,
                        )
                        if answer:
                            break
                        if attempt == 0:
                            print("[Notification] First listen missed — retrying once...")
                            self.voice.play_wake_chime()
                if not answer:
                    self.knowledge.record_notification_outcome(app, summary, was_read=False)
                    if hud:
                        hud.show_status("NO SPEECH")
                    return
                print(f"[Notification reply] {answer}")
                if hud:
                    hud.show_heard(answer)
                decision = classify_notification_reply(answer)
                if decision == "read":
                    self.knowledge.record_notification_outcome(app, summary, was_read=True)
                    if body:
                        full_msg = f"{summary} says: {body}"
                    else:
                        full_msg = f"The notification from {summary} on {app} had no message text, sir."
                    if hud:
                        hud.show_reply(full_msg)
                    read_barge = self.voice.speak_interruptible(full_msg, on_status=on_status)
                    if read_barge:
                        if hud:
                            hud.show_heard(read_barge)
                        kind, next_cmd = classify_interrupt_utterance(read_barge, self.config.wake_word)
                        if kind == "command" and next_cmd:
                            on_command(next_cmd)
                elif decision == "command":
                    on_command(answer)
                else:
                    newly_muted = self.knowledge.record_notification_outcome(app, summary, was_read=False)
                    if hud:
                        hud.show_reply(
                            f"Ignored and auto-muted {summary or app}, sir." if newly_muted else "Ignored, sir."
                        )
            finally:
                listener.resume()
                on_status(f"Wake mode: say '{self.config.wake_word}'")
                interaction_lock.release()

        def _notif_worker() -> None:
            while not stop_flag:
                try:
                    item = notif_queue.get(timeout=0.5)
                except _queue.Empty:
                    continue
                _process_notification(item)

        threading.Thread(target=_notif_worker, name="fox-notif-queue", daemon=True).start()

        def on_notification(note: dict) -> None:
            app = note.get("app", "System")
            # Ignore Fox's own notifications, IDE pings, and noisy power-manager popups
            if app.lower() in (self.config.assistant_name.lower(), "fox", "antigravity", "xfce4-power-manager"):
                return
            notif_queue.put(note)

        listener = WakeWordListener(
            self.voice,
            on_command=on_command,
            on_status=on_status,
            on_wake=on_wake,
            on_transcript=on_transcript,
        )
        ok, msg = listener.start()
        print(f"[Fox] {msg}")
        if not ok:
            if hud:
                hud.stop()
            return
        self.start_monitor()
        unlock_stop = self._start_unlock_watcher(on_unlock)
        notif_stop = self._start_notification_watcher(on_notification)
        print(f"[Fox] Silent background mode active. Waiting for '{self.config.wake_word}'...")
        try:
            while listener.is_running and not stop_flag:
                time.sleep(0.25)
        except KeyboardInterrupt:
            print()
        finally:
            unlock_stop.set()
            notif_stop.set()
            self.stop_monitor()
            listener.stop()
            if hud:
                hud.stop()
            if not stop_flag:
                print("[Fox] Wake listener stopped.")
