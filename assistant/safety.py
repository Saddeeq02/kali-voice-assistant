"""Safety classification and confirmation checks for system actions."""

from __future__ import annotations

import re
from enum import Enum
from typing import Callable


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


HIGH_RISK_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+", re.IGNORECASE), "Recursive/forced file deletion (rm -rf)"),
    (re.compile(r"\bdd\s+if=", re.IGNORECASE), "Raw disk/block write (dd)"),
    (re.compile(r"\bmkfs(\.\w+)?\b", re.IGNORECASE), "Filesystem formatting (mkfs)"),
    (re.compile(r"\bshutdown\b", re.IGNORECASE), "System shutdown"),
    (re.compile(r"\breboot\b", re.IGNORECASE), "System reboot"),
    (re.compile(r"\bpoweroff\b", re.IGNORECASE), "System power off"),
    (re.compile(r"\bsudo\s+", re.IGNORECASE), "Elevated privileges (sudo)"),
    (re.compile(r"\bchmod\s+777\b", re.IGNORECASE), "Overly permissive file mode (chmod 777)"),
    (re.compile(r"\bkill\s+-9\b", re.IGNORECASE), "Force-kill process (kill -9)"),
    (re.compile(r"\biptables\s+-F\b", re.IGNORECASE), "Firewall flush (iptables -F)"),
    (re.compile(r":\(\)\s*\{.*\|.*&\s*\}", re.IGNORECASE), "Fork bomb pattern"),
]

ACTION_RISK: dict[str, RiskLevel] = {
    "system_status": RiskLevel.LOW,
    "network_info": RiskLevel.LOW,
    "battery_status": RiskLevel.LOW,
    "wifi_status": RiskLevel.LOW,
    "list_files": RiskLevel.LOW,
    "find_files": RiskLevel.LOW,
    "read_file_content": RiskLevel.LOW,
    "open_app": RiskLevel.LOW,
    "open_path": RiskLevel.LOW,
    "open_url": RiskLevel.LOW,
    "web_search": RiskLevel.LOW,
    "set_volume": RiskLevel.LOW,
    "adjust_volume": RiskLevel.LOW,
    "mute_volume": RiskLevel.LOW,
    "set_brightness": RiskLevel.LOW,
    "media_control": RiskLevel.LOW,
    "take_screenshot": RiskLevel.LOW,
    "read_clipboard": RiskLevel.LOW,
    "copy_ip": RiskLevel.LOW,
    "copy_text": RiskLevel.LOW,
    "add_note": RiskLevel.LOW,
    "list_notes": RiskLevel.LOW,
    "set_timer": RiskLevel.LOW,
    "list_mcp_tools": RiskLevel.LOW,
    "reload_mcp": RiskLevel.LOW,
    "see_screen": RiskLevel.LOW,
    "open_whatsapp": RiskLevel.LOW,
    "scroll_screen": RiskLevel.LOW,
    "press_key": RiskLevel.LOW,
    "open_in_antigravity": RiskLevel.LOW,
    "antigravity_status": RiskLevel.LOW,
    "inspect_self": RiskLevel.LOW,
    "list_open_windows": RiskLevel.LOW,
    "focus_window": RiskLevel.LOW,
    "explore_system": RiskLevel.LOW,
    "learn_fact": RiskLevel.LOW,
    "forget_fact": RiskLevel.LOW,
    "list_learned": RiskLevel.LOW,
    "mute_notifications": RiskLevel.LOW,
    "unmute_notifications": RiskLevel.LOW,
    "answer": RiskLevel.LOW,
    "tell_time": RiskLevel.LOW,
    "help": RiskLevel.LOW,
    "create_folder": RiskLevel.MEDIUM,
    "ping_host": RiskLevel.MEDIUM,
    "write_file_content": RiskLevel.HIGH,
    "edit_file_content": RiskLevel.HIGH,
    "move_or_rename": RiskLevel.HIGH,
    "delete_path": RiskLevel.HIGH,
    "close_app": RiskLevel.HIGH,
    "toggle_wifi": RiskLevel.HIGH,
    "mcp_call": RiskLevel.HIGH,
    "ask_antigravity": RiskLevel.HIGH,
    "screen_agent": RiskLevel.HIGH,
    "click_at": RiskLevel.HIGH,
    "type_text": RiskLevel.HIGH,
    "torch": RiskLevel.LOW,
    "vibrate": RiskLevel.LOW,
    "notify": RiskLevel.LOW,
    "read_messages": RiskLevel.LOW,
    "read_notifications": RiskLevel.LOW,
    "read_screen": RiskLevel.LOW,
    "screen_nav": RiskLevel.LOW,
    "tap_screen": RiskLevel.MEDIUM,
    "chat_reply": RiskLevel.LOW,
    "make_call": RiskLevel.HIGH,
    "send_sms": RiskLevel.HIGH,
    "whatsapp_message": RiskLevel.HIGH,
    "power_action": RiskLevel.HIGH,
    "run_shell": RiskLevel.HIGH,
}


_SHELL_UNSAFE_META = re.compile(r"[;&`$<>\n\r]")

_SAFE_READONLY_COMMANDS = (
    "ls", "pwd", "whoami", "id", "uname", "uptime", "date", "cal",
    "df", "du", "free", "ps", "ss", "ip", "ifconfig", "iwconfig", "hostname",
    "cat", "head", "tail", "wc", "which", "whereis", "lsusb", "lspci",
    "lsblk", "lscpu", "env", "printenv", "echo", "stat", "file",
    "grep", "egrep", "fgrep", "sort", "uniq", "cut", "tr", "awk", "sed",
    "column", "nl", "basename", "dirname",
)

_SAFE_READONLY_PREFIXES = (
    re.compile(r"^git\s+(?:status|log|diff|branch)\b", re.IGNORECASE),
    re.compile(r"^systemctl\s+(?:status|is-active|list-units)\b", re.IGNORECASE),
    re.compile(r"^nmcli\s+(?:dev|device|con|connection|general|radio)\s+status\b", re.IGNORECASE),
)


def _is_safe_readonly_segment(seg: str) -> bool:
    cleaned = seg.strip()
    if not cleaned:
        return False
    # Block sed in-place edits or redirects
    if re.search(r"(^|\s)-i(\s|$)", cleaned) and cleaned.split()[0].lower() == "sed":
        return False
    for pattern in _SAFE_READONLY_PREFIXES:
        if pattern.match(cleaned):
            return True
    first = cleaned.split()[0].lower()
    return first in _SAFE_READONLY_COMMANDS


def is_safe_readonly_shell(cmd: str) -> bool:
    """Return True for read-only inspection commands (including read-only pipelines)."""
    cleaned = cmd.strip()
    if not cleaned or _SHELL_UNSAFE_META.search(cleaned):
        return False
    # Reject `||` logical OR chaining while allowing single `|` pipelines
    if "||" in cleaned:
        return False
    segments = cleaned.split("|")
    return all(_is_safe_readonly_segment(seg) for seg in segments)


_SYSTEM_PROTECTED_PATH_RE = re.compile(r"^/(?:etc|boot|usr|bin|sbin|lib|lib64|proc|sys|dev)(?:/|$)")


def _is_system_protected_path(raw: str) -> bool:
    s = (raw or "").strip()
    return s in ("/", "/home") or bool(_SYSTEM_PROTECTED_PATH_RE.match(s))


def risk_details(action_name: str, args: dict | None = None) -> tuple[RiskLevel, str]:
    """Return ``(risk_level, reason)`` for a given action and its arguments."""
    args = args or {}
    if action_name == "run_shell":
        cmd = str(args.get("command", ""))
        for pattern, reason in HIGH_RISK_PATTERNS:
            if pattern.search(cmd):
                return RiskLevel.HIGH, f"CRITICAL: {reason}"
        if is_safe_readonly_shell(cmd):
            return RiskLevel.LOW, ""
        return RiskLevel.HIGH, "Arbitrary shell command execution"
    if action_name == "power_action":
        mode = str(args.get("mode", "")).lower()
        if mode == "lock":
            return RiskLevel.LOW, ""
        if mode in ("reboot", "shutdown"):
            return RiskLevel.HIGH, f"CRITICAL: Power action: {mode}"
        return RiskLevel.HIGH, f"Power action: {mode}"
    if action_name == "delete_path":
        p = str(args.get("path", ""))
        if args.get("permanent") or _is_system_protected_path(p):
            return RiskLevel.HIGH, f"CRITICAL: Permanent deletion of {p}"
        return RiskLevel.HIGH, f"Move to Trash: {p}"
    if action_name in ("write_file_content", "edit_file_content", "move_or_rename"):
        p = str(args.get("path") or args.get("destination") or args.get("source") or "")
        if _is_system_protected_path(p):
            return RiskLevel.HIGH, f"CRITICAL: Modify system OS path {p}"
        return RiskLevel.HIGH, f"Modify file: {p}"
    if action_name == "close_app":
        return RiskLevel.HIGH, f"Terminate running app: {args.get('app', '')}"
    if action_name == "mcp_call":
        return RiskLevel.HIGH, f"External MCP tool: {args.get('server', '')}:{args.get('tool', '')}"
    if action_name == "ask_antigravity":
        return RiskLevel.HIGH, f"Delegate task to Antigravity CLI agent: {str(args.get('prompt', ''))[:60]}"
    if action_name == "screen_agent":
        return RiskLevel.HIGH, f"Autonomous screen navigation: {str(args.get('goal', ''))[:60]}"
    if action_name == "click_at":
        return RiskLevel.HIGH, f"Mouse click at ({args.get('x')}, {args.get('y')})"
    if action_name == "type_text":
        return RiskLevel.HIGH, "Type text into active window"
    if action_name == "toggle_wifi":
        state = "enable" if args.get("enabled") else "disable"
        return RiskLevel.HIGH, f"Network change: {state} Wi-Fi"
    level = ACTION_RISK.get(action_name, RiskLevel.HIGH)
    return level, ("Unrecognized action" if action_name not in ACTION_RISK else "")


def classify_action(action_name: str, args: dict | None = None) -> RiskLevel:
    """Return the risk level for a given action and its arguments."""
    return risk_details(action_name, args)[0]


def confirm_if_needed(
    action_name: str,
    description: str,
    args: dict | None = None,
    *,
    auto_confirm: bool = False,
    prompt_fn: Callable[[str], bool] | None = None,
) -> bool:
    """Ask for confirmation when an action is high-risk (CRITICAL actions always confirm)."""
    risk, reason = risk_details(action_name, args)
    if risk != RiskLevel.HIGH:
        return True
    is_critical = reason.startswith("CRITICAL:")
    if auto_confirm and not is_critical:
        return True
    if prompt_fn is None:
        return False
    detail = f" ({reason})" if reason else ""
    label = "CRITICAL" if is_critical else risk.value.upper()
    return prompt_fn(f"[CONFIRM {label}] {description}{detail} — proceed? [y/N]: ")
