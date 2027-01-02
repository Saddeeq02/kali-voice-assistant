"""Intent router: offline rule-based parser with optional Ollama or Gemini fallback."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from config import Config


KNOWN_FOLDERS: dict[str, str] = {
    "home": "~",
    "downloads": "~/Downloads",
    "download": "~/Downloads",
    "documents": "~/Documents",
    "docs": "~/Documents",
    "desktop": "~/Desktop",
    "pictures": "~/Pictures",
    "music": "~/Music",
    "videos": "~/Videos",
}


@dataclass
class Intent:
    action: str
    args: dict = field(default_factory=dict)
    description: str = ""
    confidence: float = 1.0


def _resolve_folder(raw: str) -> str:
    cleaned = raw.strip().strip("\"'").lower()
    if cleaned in KNOWN_FOLDERS:
        return KNOWN_FOLDERS[cleaned]
    if cleaned.startswith(("/", "~", "./")):
        return raw.strip().strip("\"'")
    return str(Path("~") / raw.strip().strip("\"'"))


def parse_offline(text: str) -> Intent | None:
    """Parse natural English voice commands into structured actions without an LLM."""
    raw = text.strip()
    if not raw:
        return None
    # Strip leading wake words and stacked polite conversational prefixes
    cleaned = re.sub(
        r"^(?:(?:hey|ok|okay|hi)\s+(?:fox|kali|cali|folks|vox)|fox)[\s,.:;!?-]+",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    cleaned = re.sub(
        r"^(?:(?:please|can you|could you|would you|will you|just|go ahead and)\s+)+",
        "",
        cleaned,
        flags=re.IGNORECASE,
    ).strip()
    raw = re.sub(r"[?!.,]+$", "", cleaned or raw).strip()
    low = raw.lower()

    # Help
    if low in ("help", "what can you do", "commands", "list commands"):
        return Intent("help", {}, "Show available commands")

    # Friendly conversation
    if re.search(r"\b(how are you|how's it going|how you doing)\b", low):
        return Intent("chat_reply", {"text": "Doing great and all systems are online! What should we do?"}, "Reply to greeting")
    if low in ("hi", "hello", "hey", "yo", "good morning", "good afternoon", "good evening"):
        return Intent("chat_reply", {"text": "Hey! Ready whenever you are."}, "Reply to greeting")
    if re.search(r"\b(who are you|what is your name|your name)\b", low):
        return Intent("chat_reply", {"text": "I'm Fox, your voice-controlled system assistant."}, "Introduce assistant")
    if re.search(r"\b(thank you|thanks|appreciate it)\b", low):
        return Intent("chat_reply", {"text": "Anytime!"}, "Reply to thanks")

    # Time
    if re.search(r"\b(what time|current time|tell me the time|what's the time)\b", low):
        return Intent("tell_time", {}, "Tell the current time")

    # System status / battery / network
    if re.search(r"\b(system status|ram|memory|disk|storage|cpu|load|stats)\b", low):
        return Intent("system_status", {}, "Check system status")
    if re.search(r"\b(battery|charge|charging)\b", low):
        return Intent("battery_status", {}, "Check battery status")
    if re.search(r"\b(my ip|ip address|network info|network status|interfaces|wifi status)\b", low):
        return Intent("network_info", {}, "Show network interfaces and IPs")

    # Explicit shell command
    m = re.match(r"^(?:run command|execute|shell|terminal command)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        cmd = m.group(1).strip()
        return Intent("run_shell", {"command": cmd}, f"Run shell command: {cmd}")

    # Volume controls
    if re.search(r"\bunmute\b", low):
        return Intent("mute_volume", {"mute": False}, "Unmute audio")
    if re.search(r"\bmute\b", low):
        return Intent("mute_volume", {"mute": True}, "Mute audio")
    m = re.search(r"\b(?:set )?volume(?: to)?\s+(\d{1,3})\s*%?\b", low)
    if m:
        lvl = int(m.group(1))
        return Intent("set_volume", {"level": lvl}, f"Set volume to {lvl}%")
    if re.search(r"\b(turn (?:the )?(?:volume |it )?up|volume up|louder|increase volume)\b", low):
        m_num = re.search(r"\bby\s+(\d{1,2})\b", low)
        step = int(m_num.group(1)) if m_num else 10
        return Intent("adjust_volume", {"delta": step}, f"Increase volume by {step}%")
    if re.search(r"\b(turn (?:the )?(?:volume |it )?down|volume down|quieter|softer|lower volume|decrease volume)\b", low):
        m_num = re.search(r"\bby\s+(\d{1,2})\b", low)
        step = int(m_num.group(1)) if m_num else 10
        return Intent("adjust_volume", {"delta": -step}, f"Decrease volume by {step}%")

    # Brightness
    m = re.search(r"\b(?:set )?brightness(?: to)?\s+(\d{1,3})\s*%?\b", low)
    if m:
        lvl = int(m.group(1))
        return Intent("set_brightness", {"level": lvl}, f"Set brightness to {lvl}%")

    # Media controls
    if re.search(r"\b(next track|next song|skip track|skip song|next)\b", low):
        return Intent("media_control", {"command": "next"}, "Skip to next track")
    if re.search(r"\b(previous track|previous song|prev track)\b", low):
        return Intent("media_control", {"command": "previous"}, "Go to previous track")
    if re.search(r"\b(pause music|pause media|pause)\b", low):
        return Intent("media_control", {"command": "pause"}, "Pause media")
    if re.search(r"\b(play music|resume music|resume media|play)\b", low):
        return Intent("media_control", {"command": "play"}, "Play media")
    if re.search(r"\b(stop music|stop media)\b", low):
        return Intent("media_control", {"command": "stop"}, "Stop media")

    # Screenshot
    if re.search(r"\b(screenshot|screen shot|capture screen)\b", low):
        return Intent("take_screenshot", {}, "Take a screenshot")

    # Ping
    m = re.match(r"^ping\s+([a-zA-Z0-9.\-:]+)$", low)
    if m:
        host = m.group(1)
        return Intent("ping_host", {"host": host}, f"Ping {host}")

    # Power actions
    if re.search(r"\b(lock screen|lock my screen|lock computer|lock)\b", low):
        return Intent("power_action", {"mode": "lock"}, "Lock the screen")
    if re.search(r"\b(suspend|sleep|go to sleep)\b", low):
        return Intent("power_action", {"mode": "sleep"}, "Suspend the system")
    if re.search(r"\b(reboot|restart)\b", low):
        return Intent("power_action", {"mode": "reboot"}, "Reboot the system")
    if re.search(r"\b(shutdown|shut down|power off|turn off computer)\b", low):
        return Intent("power_action", {"mode": "shutdown"}, "Shut down the system")

    # File operations
    m = re.match(r"^(?:create|make)(?: a)?(?: new)? (?:folder|directory)(?: called| named)?\s+(.+)$", raw, re.IGNORECASE)
    if m:
        folder = _resolve_folder(m.group(1))
        return Intent("create_folder", {"path": folder}, f"Create folder {folder}")

    m = re.match(r"^(?:list|show)(?: files)?(?: in)?\s*(.*)$", raw, re.IGNORECASE)
    if m:
        tail = m.group(1).strip()
        directory = _resolve_folder(tail) if tail else "~"
        return Intent("list_files", {"directory": directory}, f"List files in {directory}")

    m = re.match(r"^(?:find|search for|locate)(?: file| files)?\s+(.+?)(?:\s+in\s+(.+))?$", raw, re.IGNORECASE)
    if m:
        query = m.group(1).strip()
        directory = _resolve_folder(m.group(2)) if m.group(2) else "~"
        return Intent("find_files", {"query": query, "directory": directory}, f"Find '{query}' in {directory}")

    # Android / Termux intents
    if re.search(r"\b(turn on (?:the )?(?:flashlight|torch)|(?:flashlight|torch) on|light on)\b", low):
        return Intent("torch", {"on": True}, "Turn on flashlight")
    if re.search(r"\b(turn off (?:the )?(?:flashlight|torch)|(?:flashlight|torch) off|light off)\b", low):
        return Intent("torch", {"on": False}, "Turn off flashlight")
    if re.search(r"\b(vibrate|buzz)\b", low):
        return Intent("vibrate", {}, "Vibrate phone")
    if re.search(r"\b(read clipboard|what(?:'s| is) (?:on|in) (?:my )?clipboard|paste clipboard)\b", low):
        return Intent("read_clipboard", {}, "Read clipboard")

    # Messages & notifications
    if re.search(r"\b(read|check|show)(?: my)?(?: latest| recent)? (?:messages|sms|texts)\b", low):
        return Intent("read_messages", {}, "Read latest SMS messages")
    if re.search(r"\b(read|check|show)(?: my)? notifications\b", low):
        return Intent("read_notifications", {}, "Read active notifications")

    m = re.match(r"^(?:send )?(?:sms|text|reply(?: to)?)\s+([+\d\s\-()]{5,})\s+(?:saying|message|with|:)?\s*(.+)$", raw, re.IGNORECASE)
    if m:
        num, msg = m.group(1).strip(), m.group(2).strip()
        return Intent("send_sms", {"number": num, "message": msg}, f"Send SMS to {num}: {msg}")

    m = re.match(r"^(?:whatsapp|message on whatsapp)\s+([+\d\s\-()]{5,})\s+(?:saying|with|:)?\s*(.+)$", raw, re.IGNORECASE)
    if m:
        num, msg = m.group(1).strip(), m.group(2).strip()
        return Intent("whatsapp_message", {"number": num, "message": msg}, f"WhatsApp {num}: {msg}")

    # Screen reading & navigation
    if re.search(r"\b(read (?:my )?screen|what(?:'s| is) on (?:my )?screen|see (?:my )?screen|scan screen)\b", low):
        return Intent("read_screen", {}, "Read text visible on screen")
    if low in ("go home", "home screen", "home"):
        return Intent("screen_nav", {"action": "home"}, "Go to home screen")
    if low in ("go back", "back"):
        return Intent("screen_nav", {"action": "back"}, "Navigate back")
    if re.search(r"\b(recent apps|recents|app switcher)\b", low):
        return Intent("screen_nav", {"action": "recents"}, "Open recent apps")
    if re.search(r"\b(open notifications|show notifications|pull down notifications)\b", low):
        return Intent("screen_nav", {"action": "notifications"}, "Open notification shade")
    if re.search(r"\b(quick settings|control center)\b", low):
        return Intent("screen_nav", {"action": "quick_settings"}, "Open quick settings")
    if re.search(r"\b(scroll down|swipe up)\b", low):
        return Intent("screen_nav", {"action": "scroll_down"}, "Scroll down")
    if re.search(r"\b(scroll up|swipe down)\b", low):
        return Intent("screen_nav", {"action": "scroll_up"}, "Scroll up")
    if re.search(r"\b(swipe left)\b", low):
        return Intent("screen_nav", {"action": "swipe_left"}, "Swipe left")
    if re.search(r"\b(swipe right)\b", low):
        return Intent("screen_nav", {"action": "swipe_right"}, "Swipe right")
    m = re.match(r"^tap\s+(\d+)\s*[,\s]\s*(\d+)$", low)
    if m:
        return Intent("tap_screen", {"x": int(m.group(1)), "y": int(m.group(2))}, f"Tap ({m.group(1)}, {m.group(2)})")
    m = re.match(r"^type\s+(.+)$", raw, re.IGNORECASE)
    if m:
        txt = m.group(1).strip()
        return Intent("type_text", {"text": txt}, f"Type '{txt}'")

    m = re.match(r"^(?:notify|notification|remind me)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        msg = m.group(1).strip()
        return Intent("notify", {"message": msg}, f"Send notification: {msg}")
    m = re.match(r"^(?:search(?: google)? for|google)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        from urllib.parse import quote_plus

        q = m.group(1).strip()
        return Intent("open_url", {"url": f"https://www.google.com/search?q={quote_plus(q)}"}, f"Search Google for '{q}'")
    m = re.match(r"^call\s+([+\d\s\-()]{5,})$", raw, re.IGNORECASE)
    if m:
        num = m.group(1).strip()
        return Intent("make_call", {"number": num}, f"Call {num}")

    # Open folder, URL, or app
    m = re.match(r"^(?:open|launch|start)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        target = m.group(1).strip()
        target_low = target.lower()
        if target_low.startswith(("http://", "https://")) or re.match(r"^[a-z0-9\-]+\.(com|org|net|io|ng|dev|ai)(/.*)?$", target_low):
            return Intent("open_url", {"url": target}, f"Open URL {target}")
        if target_low in KNOWN_FOLDERS or target_low.startswith(("/", "~", "./")):
            path = _resolve_folder(target)
            return Intent("open_path", {"path": path}, f"Open {path}")
        return Intent("open_app", {"app": target}, f"Launch {target}")

    return None


SYSTEM_PROMPT = (
    "You are Fox, a smart voice assistant for Kali Linux and Android (Termux). "
    "Convert the user's request into a single JSON object with keys: "
    '"action", "args", "description". '
    "Allowed actions: system_status, network_info, battery_status, tell_time, "
    "open_app (app), open_path (path), open_url (url), list_files (directory), find_files (query, directory), "
    "create_folder (path), set_volume (level), adjust_volume (delta), mute_volume (mute), "
    "set_brightness (level), media_control (command), take_screenshot, ping_host (host), "
    "torch (on), vibrate, notify (message), read_clipboard, read_messages, read_notifications, "
    "send_sms (number, message), whatsapp_message (number, message), make_call (number), "
    "read_screen, screen_nav (action), tap_screen (x, y), type_text (text), "
    "power_action (mode: lock|sleep|reboot|shutdown), run_shell (command), "
    "chat_reply (text — use this to answer general questions or chat concisely), help. "
    "Respond ONLY with valid JSON, no markdown fences."
)


def _extract_json(text: str) -> dict | None:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", stripped, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", stripped, re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
    return None


class CommandRouter:
    """Routes user utterances to structured Intent objects."""

    def __init__(self, config: Config) -> None:
        self.config = config

    def route(self, text: str) -> Intent | None:
        intent = parse_offline(text)
        if intent is not None:
            return intent

        backend = self.config.llm_backend.lower()
        if backend == "ollama":
            return self._route_ollama(text)
        if backend == "gemini" and self.config.gemini_api_key:
            return self._route_gemini(text)
        return None

    def _route_ollama(self, text: str) -> Intent | None:
        payload = json.dumps(
            {
                "model": self.config.ollama_model,
                "prompt": f"{SYSTEM_PROMPT}\n\nUser: {text}",
                "stream": False,
                "format": "json",
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self.config.ollama_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                parsed = _extract_json(data.get("response", ""))
                if parsed and parsed.get("action"):
                    return Intent(
                        action=str(parsed["action"]),
                        args=parsed.get("args") or {},
                        description=str(parsed.get("description") or text),
                        confidence=0.85,
                    )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None
        return None

    def _route_gemini(self, text: str) -> Intent | None:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.config.gemini_model}:generateContent?key={self.config.gemini_api_key}"
        )
        payload = json.dumps(
            {
                "contents": [
                    {
                        "parts": [{"text": f"{SYSTEM_PROMPT}\n\nUser: {text}"}],
                    }
                ]
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                if not candidates:
                    return None
                parts = candidates[0].get("content", {}).get("parts") or []
                if not parts:
                    return None
                parsed = _extract_json(parts[0].get("text", ""))
                if parsed and parsed.get("action"):
                    return Intent(
                        action=str(parsed["action"]),
                        args=parsed.get("args") or {},
                        description=str(parsed.get("description") or text),
                        confidence=0.9,
                    )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError):
            return None
        return None
