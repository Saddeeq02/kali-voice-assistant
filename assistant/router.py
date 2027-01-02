"""Intent router: offline rule-based parser with optional Ollama or Gemini fallback."""

from __future__ import annotations

import datetime as dt
import difflib
import http.client
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from config import Config

if TYPE_CHECKING:
    from assistant.knowledge import SystemKnowledge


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

ALLOWED_ACTIONS: set[str] = {
    "system_status",
    "network_info",
    "wifi_status",
    "toggle_wifi",
    "battery_status",
    "tell_time",
    "open_app",
    "close_app",
    "open_path",
    "open_url",
    "web_search",
    "list_files",
    "find_files",
    "create_folder",
    "read_file_content",
    "write_file_content",
    "edit_file_content",
    "move_or_rename",
    "delete_path",
    "set_volume",
    "adjust_volume",
    "mute_volume",
    "set_brightness",
    "media_control",
    "take_screenshot",
    "read_clipboard",
    "copy_text",
    "copy_ip",
    "add_note",
    "list_notes",
    "set_timer",
    "ping_host",
    "power_action",
    "run_shell",
    "list_mcp_tools",
    "reload_mcp",
    "mcp_call",
    "see_screen",
    "screen_agent",
    "open_whatsapp",
    "scroll_screen",
    "press_key",
    "click_at",
    "type_text",
    "open_in_antigravity",
    "ask_antigravity",
    "antigravity_status",
    "inspect_self",
    "list_open_windows",
    "focus_window",
    "explore_system",
    "learn_fact",
    "forget_fact",
    "list_learned",
    "mute_notifications",
    "unmute_notifications",
    "answer",
    "chat_reply",
    "help",
}

SUGGESTION_CORPUS: list[str] = [
    "system status",
    "network info",
    "wifi status",
    "battery status",
    "what is my ip",
    "copy my ip",
    "what time is it",
    "open terminal",
    "open whatsapp",
    "open antigravity",
    "open firefox",
    "open wireshark",
    "open burp",
    "open downloads",
    "explore my system",
    "what have you learned",
    "inspect yourself",
    "volume 50",
    "turn volume up",
    "turn volume down",
    "mute",
    "unmute",
    "brightness 70",
    "play",
    "pause",
    "next track",
    "previous track",
    "take a screenshot",
    "read clipboard",
    "show notes",
    "set timer for 5 minutes",
    "list files in downloads",
    "create folder projects",
    "ping 8.8.8.8",
    "lock screen",
    "reboot",
    "shutdown",
    "help",
]


@dataclass
class Intent:
    action: str
    args: dict = field(default_factory=dict)
    description: str = ""
    confidence: float = 1.0
    steps: list[dict] = field(default_factory=list)
    reply: str = ""
    learn: str = ""


_SIMPLE_DIRECT_QUESTIONS = re.compile(
    r"^(?:what(?:'s|s| is) (?:the |my )?(?:time|ip|ip address|battery|wifi)|what time is it|current time|tell me the time|what can you do)\??$",
    re.IGNORECASE,
)

_QUESTION_STARTERS = re.compile(
    r"^(?:how|why|explain|describe|compare|summarize|summarise|translate|write|draft|fix|debug|analyze|analyse|"
    r"what (?:does|is|are|was|were|happened|should|can|do|did)|"
    r"who (?:is|are|was)|when (?:is|did|should)|where (?:is|are|can)|"
    r"can you (?:explain|help|tell me why|tell me how|summarize|summarise|compare|write)|"
    r"tell me (?:about|why|how|more))\b",
    re.IGNORECASE,
)


def is_question_like(text: str) -> bool:
    """Return True for conversational/reasoning questions that should go to the AI brain first."""
    raw = _strip_fillers(text).strip()
    if not raw:
        return False
    if _SIMPLE_DIRECT_QUESTIONS.match(raw):
        return False
    if _QUESTION_STARTERS.match(raw):
        return True
    if raw.endswith("?") and len(raw.split()) >= 4:
        return True
    return False


_VERBATIM_PREFIXES = re.compile(
    r"^(?:run command|execute|shell|terminal command|note|take a note|save note|"
    r"remember that|learn that|keep in mind|forget (?:learned )?fact|forget that|"
    r"(?:ask|tell|have)\s+antigravity|(?:set (?:a )?)?timer)\b",
    re.IGNORECASE,
)

_COMPOUND_CONNECTORS = re.compile(
    r"\b(?:and then|and also|after that|then|while|because|unless)\b",
    re.IGNORECASE,
)

_COMPOUND_AND_VERB = re.compile(
    r"\band\s+(?:then\s+|also\s+)?(?:open|launch|start|close|kill|search|google|look up|"
    r"mute|unmute|lock|set|turn|copy|take|run|check|list|show|scroll|ping|tell|read|create|make|ask|explore)\b",
    re.IGNORECASE,
)

_ANALYTICAL_TERMS = re.compile(
    r"\b(?:biggest|largest|heaviest|oldest|newest|slow|eating|hogging|consuming|"
    r"listening on|using port|port\s+\d+|which process|top processes|"
    r"free up|clean up|optimize|diagnose|troubleshoot|audit|summarize|summarise|"
    r"unread|latest message|open message|read message|click on|click the|select the|fill in|navigate)\b",
    re.IGNORECASE,
)


def should_prefer_ai(text: str) -> bool:
    """Return True when an utterance needs Gemini/Ollama reasoning instead of simple 1-step regex."""
    raw = _strip_fillers(text).strip()
    if not raw:
        return False
    if is_question_like(raw):
        return True
    if _VERBATIM_PREFIXES.match(raw):
        return False
    if _COMPOUND_CONNECTORS.search(raw) or _COMPOUND_AND_VERB.search(raw):
        return True
    if _ANALYTICAL_TERMS.search(raw):
        return True
    if len(raw.split()) >= 10:
        return True
    return False


def _resolve_folder(raw: str) -> str:
    cleaned = raw.strip().strip("\"'").lower()
    if cleaned in KNOWN_FOLDERS:
        return KNOWN_FOLDERS[cleaned]
    if cleaned.startswith(("/", "~", "./")):
        return raw.strip().strip("\"'")
    return str(Path("~") / raw.strip().strip("\"'"))


def _strip_fillers(text: str) -> str:
    """Strip polite prefixes or accidental wake-phrase echoes."""
    cleaned = text.strip()
    patterns = (
        r"^(?:hey|ok|okay|hi)\s+(?:fox|kali|cali)[\s,.:;!?-]*",
        r"^(?:please|pls)\s+",
        r"^(?:can|could|would)\s+you\s+(?:please\s+)?",
        r"^(?:go ahead and\s+)",
    )
    for _ in range(3):
        prev = cleaned
        for pat in patterns:
            cleaned = re.sub(pat, "", cleaned, flags=re.IGNORECASE).strip()
        if cleaned == prev:
            break
    return cleaned


def suggest_commands(text: str, *, n: int = 3) -> list[str]:
    """Return close valid example commands for unmatched input."""
    cleaned = re.sub(r"[?!.,]+$", "", text.strip().lower())
    if not cleaned:
        return []
    return difflib.get_close_matches(cleaned, SUGGESTION_CORPUS, n=n, cutoff=0.45)


def _parse_duration_seconds(amount_str: str, unit: str) -> int:
    amount = max(1, int(amount_str))
    u = unit.lower()
    if u.startswith("h"):
        return amount * 3600
    if u.startswith("m"):
        return amount * 60
    return amount


def parse_offline(text: str) -> Intent | None:
    """Parse natural English voice commands into structured actions without an LLM."""
    raw = _strip_fillers(text)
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

    # Natural conversational greetings & small talk (works offline and prevents system_status hijack)
    if re.fullmatch(
        r"(?:how are you(?: doing| today)?|how(?:'s|s| is) it going|how do you feel|you good|are you (?:okay|good|alright|there|online|awake))",
        low,
    ):
        return Intent(
            "chat_reply",
            {"text": "Doing very well and running smoothly, sir. All background systems are nominal — what are we working on?"},
            "Conversational greeting",
        )
    if re.search(r"\b(just checking on you|checking in on you)\b", low):
        return Intent(
            "chat_reply",
            {"text": "Always right here on standby for you, sir — online or offline."},
            "Check-in reply",
        )
    if re.search(r"\b(thank you|thanks a lot|thanks|appreciate it|good job|well done|love you)\b", low) and len(low.split()) <= 10:
        return Intent(
            "chat_reply",
            {"text": "Always a pleasure, sir. Standing by whenever you need me."},
            "Polite acknowledgement",
        )
    if re.fullmatch(r"(?:good (?:morning|afternoon|evening)|hello|hi|hey|yo|hi there|hey there)", low):
        hr = dt.datetime.now().hour
        part = "morning" if hr < 12 else ("afternoon" if hr < 18 else "evening")
        return Intent("chat_reply", {"text": f"Good {part}, sir. At your service."}, "Greeting")
    if re.fullmatch(r"(?:who are you|what(?:'s|s| is) your name|your name|introduce yourself)", low):
        return Intent(
            "chat_reply",
            {"text": "I'm Fox, sir — your Kali Linux and Android voice assistant, continuously learning your workflow."},
            "Introduce Fox",
        )
    if re.search(r"\b(are you learning|do you learn|how do you learn)\b", low):
        return Intent("list_learned", {}, "Show learned system knowledge")

    # Notification source mute / unmute learning commands
    m = re.match(
        r"^(?:unmute|allow|enable|resume)\s+(?:voice\s+)?notifications?\s+(?:from|on|for)\s+(.+)$",
        raw,
        re.IGNORECASE,
    )
    if m:
        src = m.group(1).strip()
        return Intent("unmute_notifications", {"source": src}, f"Unmute notifications from {src}")
    m = re.match(
        r"^(?:(?:mute|silence|block|stop(?: reading)?|disable)\s+(?:voice\s+)?notifications?\s+(?:from|on|for)\s+(.+)|always ignore\s+(.+?)\s+notifications?)$",
        raw,
        re.IGNORECASE,
    )
    if m:
        src = (m.group(1) or m.group(2) or "").strip()
        return Intent("mute_notifications", {"source": src}, f"Mute notifications from {src}")

    # Time
    if re.search(r"\b(what time|current time|tell me the time|what's the time|whats the time)\b", low):
        return Intent("tell_time", {}, "Tell the current time")

    # System status / battery / wifi / network
    if re.search(r"\b(system status|ram|memory|disk|storage|cpu|load|stats|how(?:'s| is) my (?:system|pc|ram|disk))\b", low):
        return Intent("system_status", {}, "Check system status")
    if re.search(r"\b(battery|charge|charging)\b", low):
        return Intent("battery_status", {}, "Check battery status")
    if re.search(r"\b(copy (?:my )?ip|copy ip address)\b", low):
        return Intent("copy_ip", {}, "Copy primary IP to clipboard")
    if re.search(r"\b(turn|switch)\s+wifi\s+(on|off)\b", low):
        state = re.search(r"\b(on|off)\b", low).group(1)
        return Intent("toggle_wifi", {"enabled": state == "on"}, f"Turn Wi-Fi {state}")
    if re.search(r"\b(enable|disable)\s+wifi\b", low):
        enabled = low.startswith("enable") or " enable " in f" {low} "
        return Intent("toggle_wifi", {"enabled": enabled}, f"{'Enable' if enabled else 'Disable'} Wi-Fi")
    if re.search(r"\b(wifi status|what wifi|connected wifi|wifi)\b", low):
        return Intent("wifi_status", {}, "Check Wi-Fi status")
    if re.search(r"\b(my ip|what(?:'s|s| is) my ip|ip address|network info|network status|interfaces)\b", low):
        return Intent("network_info", {}, "Show network interfaces and IPs")

    # Clipboard
    if re.search(r"\b(read clipboard|show clipboard|what(?:'s| is) in (?:my )?clipboard|paste clipboard)\b", low):
        return Intent("read_clipboard", {}, "Read clipboard contents")

    # Screen vision
    if re.search(r"\b(what(?:'s| is) on my screen|look at my screen|see my screen|read my screen|describe my screen)\b", low):
        return Intent("see_screen", {"question": raw}, "Analyze current screen")

    # WhatsApp Web navigation & message reading
    if re.fullmatch(r"(?:(?:open|launch|start|go to)\s+)?whatsapp(?:\s+web)?", low):
        return Intent("open_whatsapp", {"contact": "", "read_messages": False}, "Open WhatsApp Web")
    m = re.match(
        r"^(?:(?:open|go to) whatsapp(?:\s+web)? and )?(?:read|check)(?: my)?(?: latest| last| new| unread)? whatsapp(?:\s+web)?(?: messages?| chats?)?(?:\s+(?:from|with)\s+(.+))?$",
        raw,
        re.IGNORECASE,
    )
    if m:
        who = (m.group(1) or "").strip()
        return Intent("open_whatsapp", {"contact": who, "read_messages": True}, "Read WhatsApp messages")
    m = re.match(
        r"^(?:open|go to) whatsapp(?:\s+web)? and (?:read|check|open)(?: my)?(?: latest| last| new| unread)? messages?(?:\s+(?:from|with)\s+(.+))?$",
        raw,
        re.IGNORECASE,
    )
    if m:
        who = (m.group(1) or "").strip()
        return Intent("open_whatsapp", {"contact": who, "read_messages": True}, "Open WhatsApp and read messages")
    m = re.match(
        r"^(?:open|go to) whatsapp(?:\s+web)? (?:and open )?(?:chat |conversation |messages? )?(?:with|from|for)\s+(.+)$",
        raw,
        re.IGNORECASE,
    )
    if m:
        who = m.group(1).strip()
        return Intent("open_whatsapp", {"contact": who, "read_messages": "read" in low}, f"Open WhatsApp chat with {who}")

    # Autonomous visual screen navigation
    m = re.match(
        r"^(?:navigate (?:on screen (?:and |to )?|to )|(?:use|control) my screen to )(.+)$",
        raw,
        re.IGNORECASE,
    )
    if m:
        goal = m.group(1).strip()
        return Intent("screen_agent", {"goal": goal}, f"Navigate on screen: {goal[:50]}")

    # Screen navigation
    if re.search(r"\bscroll down\b", low):
        return Intent("scroll_screen", {"direction": "down", "amount": 5}, "Scroll down")
    if re.search(r"\bscroll up\b", low):
        return Intent("scroll_screen", {"direction": "up", "amount": 5}, "Scroll up")
    if re.search(r"\b(next tab|switch tab)\b", low):
        return Intent("press_key", {"key": "ctrl+Tab"}, "Switch to next tab")
    if re.search(r"\b(previous tab|prev tab)\b", low):
        return Intent("press_key", {"key": "ctrl+Shift+Tab"}, "Switch to previous tab")
    if re.search(r"\b(switch window|alt tab)\b", low):
        return Intent("press_key", {"key": "alt+Tab"}, "Switch active window")
    if re.search(r"\b(press enter|hit enter)\b", low):
        return Intent("press_key", {"key": "Return"}, "Press Enter")
    if re.search(r"\b(press escape|hit escape)\b", low):
        return Intent("press_key", {"key": "Escape"}, "Press Escape")
    if re.search(r"\b(go back|browser back)\b", low):
        return Intent("press_key", {"key": "alt+Left"}, "Go back")

    # MCP management
    if re.search(r"\b(reload mcp|refresh mcp|reconnect mcp)\b", low):
        return Intent("reload_mcp", {}, "Reload MCP servers and tools")
    if re.search(r"\b(list mcp|mcp tools|show mcp|connected tools)\b", low):
        return Intent("list_mcp_tools", {}, "List connected MCP tools")

    # System exploration, self-inspection & continuous learning memory
    if re.search(
        r"\b((?:inspect|insect|diagnose|audit|check) yourself|self[- ]?(?:check|diagnos\w+|inspect\w*)|"
        r"learn from (?:your )?logs|analyze (?:your )?logs|how are (?:your )?logs)\b",
        low,
    ):
        return Intent("inspect_self", {}, "Run self-inspection and learn from logs")
    if re.search(
        r"\b(explore (?:my )?(?:system|pc|computer)|scan (?:my )?(?:system|projects|pc)|index (?:my )?system)\b",
        low,
    ):
        return Intent("explore_system", {}, "Explore and index system")
    if re.search(
        r"\b(what have you learned|what do you know about my (?:system|pc)|show learned|list learned|learned facts|system knowledge)\b",
        low,
    ):
        return Intent("list_learned", {}, "Show learned system knowledge")
    m = re.match(r"^(?:remember that|learn that|keep in mind(?: that)?)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        fact = m.group(1).strip()
        return Intent("learn_fact", {"fact": fact}, f"Remember fact: {fact}")
    m = re.match(r"^(?:forget (?:learned )?fact|forget that)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        query = m.group(1).strip()
        return Intent("forget_fact", {"query": query}, f"Forget fact: {query}")

    # Antigravity IDE status, open, & agy CLI delegation
    if re.search(
        r"\b(antigravity status|anti-gravity status|check (?:my )?anti-?gravity|(?:which|what) project.*anti-?gravity)\b",
        low,
    ):
        return Intent("antigravity_status", {}, "Inspect active Antigravity projects")
    m = re.match(r"^(?:ask|tell|have)\s+anti-?gravity\s+in\s+(\S+)\s+(?:to\s+)?(.+)$", raw, re.IGNORECASE)
    if m:
        proj, prompt = m.group(1).strip(), m.group(2).strip()
        return Intent("ask_antigravity", {"prompt": prompt, "directory": proj}, f"Ask Antigravity in {proj}: {prompt[:40]}")
    m = re.match(r"^(?:ask|tell|have)\s+anti-?gravity\s+(?:to\s+)?(.+)$", raw, re.IGNORECASE)
    if m:
        prompt = m.group(1).strip()
        return Intent("ask_antigravity", {"prompt": prompt}, f"Ask Antigravity: {prompt[:50]}")
    m = re.match(r"^(?:open|launch)\s+(.+?)\s+in\s+anti-?gravity(?:\s+ide)?$", raw, re.IGNORECASE)
    if m:
        target = m.group(1).strip()
        return Intent("open_in_antigravity", {"target": target}, f"Open {target} in Antigravity")
    m = re.match(r"^(?:open|launch|start)\s+anti-?gravity(?:\s+ide)?(?:\s+(?:on|for|with)\s+(.+))?$", raw, re.IGNORECASE)
    if m:
        target = (m.group(1) or "").strip()
        return Intent("open_in_antigravity", {"target": target}, "Open Antigravity IDE")

    # Desktop window listing & focus
    if re.search(r"\b(list (?:open )?windows|what windows are open|show open windows)\b", low):
        return Intent("list_open_windows", {}, "List open desktop windows")
    m = re.match(r"^(?:focus|bring to front|switch to window)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        return Intent("focus_window", {"name": m.group(1).strip()}, f"Focus window {m.group(1).strip()}")

    # Notes
    if re.search(r"\b(show notes|list notes|read notes|my notes)\b", low):
        return Intent("list_notes", {}, "Show saved notes")
    m = re.match(r"^(?:note|take a note|save note|remember)\s*:?\s+(.+)$", raw, re.IGNORECASE)
    if m:
        note = m.group(1).strip()
        return Intent("add_note", {"text": note}, f"Save note: {note}")

    # Timers
    m = re.match(
        r"^(?:set (?:a )?)?timer(?: for)?\s+(\d+)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)(?:\s+(?:called|named|for)\s+(.+))?$",
        raw,
        re.IGNORECASE,
    )
    if m:
        secs = _parse_duration_seconds(m.group(1), m.group(2))
        label = (m.group(3) or "Timer").strip()
        return Intent("set_timer", {"seconds": secs, "label": label}, f"Set {label} for {secs}s")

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
    if re.search(r"\b(volume max|max volume|full volume)\b", low):
        return Intent("set_volume", {"level": 100}, "Set volume to 100%")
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
    if re.search(r"\b(dim (?:the )?screen|lower brightness)\b", low):
        return Intent("set_brightness", {"level": 30}, "Dim screen to 30%")
    if re.search(r"\b(full brightness|max brightness)\b", low):
        return Intent("set_brightness", {"level": 100}, "Set brightness to 100%")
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

    # Web search
    m = re.match(r"^(?:search(?: for)?|google|look up)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        query = m.group(1).strip()
        return Intent("web_search", {"query": query}, f"Search web for '{query}'")

    # Close app
    m = re.match(r"^(?:close|kill|quit app)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        app = m.group(1).strip()
        return Intent("close_app", {"app": app}, f"Close {app}")

    # File operations (create, read, move/rename, delete/trash, list, find)
    m = re.match(r"^(?:read|view|inspect|cat)\s+(?:file\s+)?(.+)$", raw, re.IGNORECASE)
    if m and not re.search(r"\b(clipboard|notes?|notifications?|messages?|texts?|sms|screen)\b", low):
        return Intent("read_file_content", {"path": m.group(1).strip()}, f"Read {m.group(1).strip()}")

    m = re.match(r"^(?:delete|remove|trash)\s+(?:file|folder|directory|path)?\s*(.+)$", raw, re.IGNORECASE)
    if m:
        p = m.group(1).strip()
        perm = bool(re.search(r"\bpermanently\b", low))
        p = re.sub(r"\s+permanently$", "", p, flags=re.IGNORECASE).strip()
        return Intent("delete_path", {"path": p, "permanent": perm}, f"Delete {p}")

    m = re.match(r"^(?:rename|move)\s+(?:file|folder)?\s*(.+?)\s+to\s+(.+)$", raw, re.IGNORECASE)
    if m and low != f"move {m.group(1).strip().lower()} to trash":
        return Intent(
            "move_or_rename",
            {"source": m.group(1).strip(), "destination": m.group(2).strip(), "copy": False},
            f"Move {m.group(1).strip()} to {m.group(2).strip()}",
        )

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

    # Screen reading & navigation (Android / Termux)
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
    m = re.match(r"^call\s+([+\d\s\-()]{5,})$", raw, re.IGNORECASE)
    if m:
        num = m.group(1).strip()
        return Intent("make_call", {"number": num}, f"Call {num}")

    # Open URL, folder, or app
    m = re.match(r"^(?:open|launch|start)\s+(.+)$", raw, re.IGNORECASE)
    if m:
        target = m.group(1).strip()
        target_low = target.lower()
        if target_low.startswith(("http://", "https://")) or re.match(r"^[a-z0-9\-]+\.(com|org|net|io|ng|dev|ai)(/.*)?$", target_low):
            return Intent("open_url", {"url": target}, f"Open URL {target}")
        if target_low in KNOWN_FOLDERS or target_low.startswith(("/", "~", "./")):
            path = _resolve_folder(target)
            return Intent("open_path", {"path": path}, f"Open {path}")
        if target_low.startswith(("http://", "https://")) or re.fullmatch(
            r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+(?:/\S*)?", target
        ):
            return Intent("open_url", {"url": target}, f"Open {target}")
        return Intent("open_app", {"app": target}, f"Launch {target}")

    return None


SYSTEM_PROMPT = (
    "You are Fox — a sharp, warm, lightly witty AI assistant inspired by JARVIS and EDITH, "
    "running on the user's Kali Linux PC and Android (Termux). Always address the user politely as 'sir'. "
    "Keep spoken replies natural, crisp, and friendly — and when helpful, end with one brief "
    "proactive suggestion (e.g. 'Would you like me to check your network interfaces as well, sir?'). "
    "You receive recent conversation history, live system context, discovered projects/tools, "
    "learned user facts, and any connected MCP tools. "
    "Respond ONLY with a single valid JSON object (no markdown fences) in one of two forms:\n"
    '1) Single action: {"action": "<name>", "args": {...}, "description": "<short summary>", "reply": "<natural JARVIS spoken reply to sir>", "learn": "<optional durable fact>"}\n'
    '2) Multi-step plan (max 3 steps): {"steps": [{"action": "<name>", "args": {...}}, ...], "description": "<short summary>", "reply": "<natural JARVIS spoken reply to sir>", "learn": "<optional durable fact>"}\n'
    "Allowed actions: system_status, network_info, wifi_status, toggle_wifi (enabled), "
    "battery_status, tell_time, open_app (app), close_app (app), open_path (path), "
    "open_url (url), web_search (query), list_files (directory), find_files (query, directory), "
    "create_folder (path), read_file_content (path, max_lines), "
    "write_file_content (path, content, append), edit_file_content (path, find_text, replace_text, count), "
    "move_or_rename (source, destination, copy), delete_path (path, permanent), "
    "set_volume (level), adjust_volume (delta), mute_volume (mute), "
    "set_brightness (level), media_control (command), take_screenshot, read_clipboard, "
    "copy_ip, copy_text (text), add_note (text), list_notes, set_timer (seconds, label), "
    "ping_host (host), power_action (mode: lock|sleep|reboot|shutdown), run_shell (command), "
    "list_mcp_tools, reload_mcp, mcp_call (server, tool, arguments), "
    "see_screen (question), screen_agent (goal, max_steps), "
    "open_whatsapp (contact, read_messages, goal), "
    "scroll_screen (direction, amount), press_key (key), "
    "click_at (x, y, button), type_text (text), "
    "open_in_antigravity (target), ask_antigravity (prompt, directory), antigravity_status, "
    "inspect_self, list_open_windows, focus_window (name), "
    "explore_system, learn_fact (fact), forget_fact (query), list_learned, "
    "mute_notifications (source), unmute_notifications (source), "
    "torch (on), vibrate, notify (message), read_messages, read_notifications, "
    "send_sms (number, message), whatsapp_message (number, message), make_call (number), "
    "read_screen, screen_nav (action), tap_screen (x, y), "
    "answer (text), chat_reply (text), help.\n"
    "Rules: Act like a real capable executive assistant — DO the work instead of making excuses. "
    "For casual greetings or small talk (e.g. 'how are you doing', 'good afternoon', 'are you there'), "
    "ALWAYS use action 'answer' with {\"text\": \"<reply>\"} — NEVER call 'system_status' unless sir "
    "explicitly asks for system stats, CPU, RAM, or disk. "
    "When sir asks you to inspect yourself, check your own logs/health, or learn from past logs, use 'inspect_self'. "
    "When sir asks what project is currently open or active today in Antigravity IDE, use 'antigravity_status'. "
    "You have FULL access to create, read, edit, modify, move, rename, and delete (moves to recoverable Trash by default) "
    "any user files or project files using read_file_content, write_file_content, edit_file_content, move_or_rename, "
    "and delete_path (leave permanent=false unless sir explicitly asks for permanent deletion), as well as launching/focusing "
    "any of the system's 650+ desktop/web apps via open_app, focus_window, list_open_windows, or run_shell. "
    "NEVER claim you cannot interface with WhatsApp, web apps, or desktop UIs: "
    "for ANY WhatsApp request (opening WhatsApp, opening a contact's chat, checking/reading messages), "
    "ALWAYS use action 'open_whatsapp' (with 'contact' if a person/group is named, 'read_messages': true when "
    "sir wants messages read, or 'goal' for custom WhatsApp navigation). "
    "For clicking, typing, navigating tabs/menus, or reading content inside ANY other desktop app or web page "
    "(Gmail, YouTube, browser tabs, dialogs), use action 'screen_agent' with a clear 'goal'. "
    "You also have full access to the Kali Linux PC via built-in actions, run_shell, "
    "open_in_antigravity / ask_antigravity (for Antigravity IDE or coding/project tasks), or mcp_call "
    "when a matching MCP tool is listed in Context. Unsafe/modifying commands automatically ask sir "
    "for confirmation. If the user reveals a durable personal preference, workflow habit, or project note, "
    "include it concisely in \"learn\" (otherwise omit \"learn\"). "
    "For general questions, explanations, friendly chat, or follow-ups, use action "
    "'answer' or 'chat_reply' with a crisp JARVIS-style reply addressing the user as 'sir'. "
    "When using run_shell for inspection (e.g. processes, memory, disk, ports), prefer concise read-only "
    "pipelines like 'ps -eo comm,%cpu,%mem --sort=-%mem | head -n 10' or 'du -h --max-depth=1 ~ | sort -hr | head -n 10'."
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


def _validated_intent(parsed: dict | None, fallback_desc: str, confidence: float) -> Intent | None:
    if not parsed or not isinstance(parsed, dict):
        return None
    learned = str(parsed.get("learn") or "").strip()
    raw_steps = parsed.get("steps")
    if isinstance(raw_steps, list) and raw_steps:
        valid_steps: list[dict] = []
        for item in raw_steps[:3]:
            if not isinstance(item, dict) or not item.get("action"):
                continue
            act = str(item["action"]).strip()
            if act not in ALLOWED_ACTIONS:
                continue
            args = item.get("args")
            valid_steps.append({"action": act, "args": args if isinstance(args, dict) else {}})
        if not valid_steps:
            return None
        first = valid_steps[0]
        return Intent(
            action=first["action"],
            args=first["args"],
            description=str(parsed.get("description") or fallback_desc),
            confidence=confidence,
            steps=valid_steps,
            reply=str(parsed.get("reply") or "").strip(),
            learn=learned,
        )
    if not parsed.get("action") or str(parsed["action"]).strip() not in ALLOWED_ACTIONS:
        fallback_reply = str(parsed.get("reply") or parsed.get("text") or parsed.get("message") or "").strip()
        if fallback_reply:
            return Intent(
                action="answer",
                args={"text": fallback_reply},
                description=str(parsed.get("description") or fallback_desc),
                confidence=confidence,
                reply=fallback_reply,
                learn=learned,
            )
        return None
    action = str(parsed["action"]).strip()
    args = parsed.get("args")
    if not isinstance(args, dict):
        args = {}
    reply_str = str(parsed.get("reply") or "").strip()
    if action == "answer" and not str(args.get("text") or "").strip():
        args = {**args, "text": reply_str or str(parsed.get("message") or fallback_desc).strip()}
    return Intent(
        action=action,
        args=args,
        description=str(parsed.get("description") or fallback_desc),
        confidence=confidence,
        reply=reply_str,
        learn=learned,
    )


class CommandRouter:
    """Routes user utterances to structured Intent objects (AI-first with instant offline Ollama failover)."""

    def __init__(self, config: Config, knowledge: SystemKnowledge | None = None) -> None:
        self.config = config
        self.knowledge = knowledge
        self.last_error: str | None = None
        self._gemini_conn: http.client.HTTPSConnection | None = None
        self._gemini_lock = threading.Lock()
        self._gemini_offline_until: float = 0.0
        self._probing_online = False

    def _probe_gemini_recovery_async(self) -> None:
        if self._probing_online:
            return
        self._probing_online = True

        def _probe() -> None:
            try:
                with socket.create_connection(("generativelanguage.googleapis.com", 443), timeout=2.0):
                    self._gemini_offline_until = 0.0
            except OSError:
                pass
            finally:
                self._probing_online = False

        threading.Thread(target=_probe, daemon=True).start()

    def _post_gemini_json(self, body_dict: dict, *, timeout: float = 8.5) -> dict:
        """Send a Gemini API request reusing a persistent TLS keep-alive connection."""
        payload = json.dumps(body_dict).encode("utf-8")
        path = f"/v1beta/models/{self.config.gemini_model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "Connection": "keep-alive",
            "x-goog-api-key": self.config.gemini_api_key,
        }
        with self._gemini_lock:
            last_exc: Exception | None = None
            for attempt in range(2):
                was_existing_conn = self._gemini_conn is not None
                try:
                    if self._gemini_conn is None:
                        self._gemini_conn = http.client.HTTPSConnection(
                            "generativelanguage.googleapis.com",
                            timeout=timeout,
                        )
                    else:
                        self._gemini_conn.timeout = timeout
                    self._gemini_conn.request("POST", path, body=payload, headers=headers)
                    resp = self._gemini_conn.getresponse()
                    raw = resp.read()
                    if resp.status >= 400:
                        raise urllib.error.HTTPError(
                            f"https://generativelanguage.googleapis.com{path}",
                            resp.status,
                            resp.reason,
                            resp.headers,
                            None,
                        )
                    self._gemini_offline_until = 0.0
                    return json.loads(raw.decode("utf-8"))
                except urllib.error.HTTPError:
                    raise
                except (http.client.HTTPException, OSError, TimeoutError) as exc:
                    last_exc = exc
                    try:
                        if self._gemini_conn is not None:
                            self._gemini_conn.close()
                    except Exception:
                        pass
                    self._gemini_conn = None
                    # Only retry once if an idle keep-alive socket went stale; fail fast on dead internet/DNS
                    if attempt == 0 and was_existing_conn:
                        continue
                    raise
            raise OSError(str(last_exc or "Gemini keep-alive request failed"))

    def _call_llm(self, text: str, context: str = "") -> Intent | None:
        backend = self.config.llm_backend.lower()
        if backend == "offline":
            return None
        if backend == "ollama":
            return self._route_ollama(text, context)
        if backend == "gemini":
            if not self.config.gemini_api_key:
                self.last_error = "Gemini is selected, but GEMINI_API_KEY is not set."
                return None
            return self._route_gemini(text, context)
        self.last_error = f"Unknown LLM backend: {backend}"
        return None

    def _build_prompt(self, text: str, context: str) -> str:
        ctx_block = f"\n\nContext:\n{context.strip()}" if context.strip() else ""
        return f"{SYSTEM_PROMPT}{ctx_block}\n\nUser: {text}"

    def route(self, text: str, *, context: str = "") -> Intent | None:
        self.last_error = None
        backend = self.config.llm_backend.lower()

        # 1) Exact self-inspection & learned log corrections work in 0 ms both online and offline
        if self.knowledge is not None:
            alias = self.knowledge.match_learned_alias(text)
            if alias and alias.get("action") in ALLOWED_ACTIONS:
                return Intent(
                    action=str(alias["action"]),
                    args=dict(alias.get("args") or {}),
                    description=f"Learned log alias for '{text}'",
                )

        offline_fast = parse_offline(text)
        if offline_fast is not None and offline_fast.action == "inspect_self":
            return offline_fast

        # 2) AI-first routing: send questions, compound commands, and analytical queries to Gemini/Ollama
        if backend in ("ollama", "gemini") and should_prefer_ai(text):
            ai_intent = self._call_llm(text, context)
            if ai_intent is not None:
                return ai_intent

        if offline_fast is not None:
            return offline_fast

        llm_intent = self._call_llm(text, context)
        if llm_intent is not None:
            return llm_intent

        # 3) Pure-offline log-memory replay: if both Gemini and Ollama are unreachable,
        #    check if we already answered a nearly identical request in logs/conversations.jsonl!
        if self.knowledge is not None:
            past = self.knowledge.retrieve_similar_turns(text, limit=1)
            if past:
                top = past[0]
                sim = difflib.SequenceMatcher(
                    None,
                    self.knowledge._norm_phrase(text),
                    self.knowledge._norm_phrase(str(top.get("user") or "")),
                ).ratio()
                act = str(top.get("action") or "")
                if sim >= 0.68 and act in ALLOWED_ACTIONS:
                    args = dict(top.get("args") or {})
                    if act == "answer" and not args.get("text") and top.get("reply"):
                        args["text"] = str(top["reply"])
                    return Intent(
                        action=act,
                        args=args,
                        description="Replayed from conversation log memory",
                        reply=str(top.get("reply") or ""),
                    )
        return None

    def _discover_ollama_model(self) -> str | None:
        """Probe local Ollama daemon quickly and return a pulled model name if online."""
        base = self.config.ollama_url.rsplit("/api/", 1)[0] if "/api/" in self.config.ollama_url else "http://localhost:11434"
        tags_url = f"{base}/api/tags"
        try:
            with urllib.request.urlopen(tags_url, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            models = [str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict) and m.get("name")]
            if not models:
                return None
            wanted = self.config.ollama_model
            if wanted in models:
                return wanted
            for m_name in models:
                if m_name.split(":", 1)[0] == wanted.split(":", 1)[0]:
                    return m_name
            return models[0]
        except Exception:
            return None

    def _route_ollama(self, text: str, context: str = "", *, model_override: str | None = None) -> Intent | None:
        payload = json.dumps(
            {
                "model": model_override or self.config.ollama_model,
                "prompt": self._build_prompt(text, context),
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
                intent = _validated_intent(parsed, text, 0.85)
                if intent is None:
                    self.last_error = "Ollama returned an unrecognized response."
                return intent
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            self.last_error = f"Ollama unavailable ({exc})."
            return None

    def summarize_output(self, user_text: str, raw_output: str, *, ok: bool = True) -> str | None:
        """Turn raw command output or command errors into a crisp JARVIS spoken summary."""
        if self.config.llm_backend.lower() != "gemini" or not self.config.gemini_api_key:
            return None
        snippet = raw_output.strip()[:2500]
        if not snippet:
            return None
        mode_note = (
            "Summarize this command output in 1-3 crisp, natural sentences suitable for voice "
            "(no raw flags, PIDs, or walls of text)."
            if ok
            else "The command returned an error. Explain what went wrong in 1-2 crisp, helpful "
            "spoken sentences and suggest how to fix it."
        )
        prompt = (
            "You are Fox, a sharp JARVIS-style assistant for Kali Linux. "
            f"Address the user as 'sir'. {mode_note} "
            "Optionally end with one brief helpful suggestion.\n\n"
            f"User request: {user_text}\n\nCommand output:\n{snippet}"
        )
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "thinkingConfig": {"thinkingBudget": 0},
                "maxOutputTokens": 220,
                "temperature": 0.3,
            },
        }
        try:
            data = self._post_gemini_json(body, timeout=10.0)
            candidates = data.get("candidates") or []
            parts = candidates[0].get("content", {}).get("parts") or [] if candidates else []
            text = (parts[0].get("text", "") if parts else "").strip()
            return text or None
        except Exception:
            return None

    def _route_gemini(self, text: str, context: str = "") -> Intent | None:
        # If internet recently failed, route immediately through local Ollama without waiting 8s
        if time.monotonic() < self._gemini_offline_until:
            self._probe_gemini_recovery_async()
            fallback_model = self._discover_ollama_model()
            if fallback_model:
                fallback = self._route_ollama(text, context, model_override=fallback_model)
                if fallback is not None:
                    self.last_error = None
                    return fallback

        body = {
            "contents": [
                {
                    "parts": [{"text": self._build_prompt(text, context)}],
                }
            ],
            "generationConfig": {
                "thinkingConfig": {"thinkingBudget": 0},
                "maxOutputTokens": 600,
                "temperature": 0.3,
            },
        }
        try:
            data = self._post_gemini_json(body, timeout=8.5)
            candidates = data.get("candidates") or []
            if not candidates:
                self.last_error = "Gemini returned no candidates."
                return None
            parts = candidates[0].get("content", {}).get("parts") or []
            if not parts:
                self.last_error = "Gemini returned an empty response."
                return None
            parsed = _extract_json(parts[0].get("text", ""))
            intent = _validated_intent(parsed, text, 0.9)
            if intent is None:
                self.last_error = "Gemini returned an unrecognized action format."
            return intent
        except urllib.error.HTTPError as exc:
            self.last_error = f"Gemini HTTP error {exc.code}."
            return None
        except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError, json.JSONDecodeError, KeyError) as exc:
            self._gemini_offline_until = time.monotonic() + 90.0
            fallback_model = self._discover_ollama_model()
            if fallback_model:
                fallback = self._route_ollama(text, context, model_override=fallback_model)
                if fallback is not None:
                    self.last_error = None
                    return fallback
            self.last_error = f"Gemini unavailable ({exc})."
            return None
