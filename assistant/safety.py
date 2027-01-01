"""Safety classification and confirmation checks for system actions."""

from __future__ import annotations

import re
from enum import Enum
from typing import Callable


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


HIGH_RISK_PATTERNS = [
    re.compile(r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+", re.IGNORECASE),
    re.compile(r"\bdd\s+if=", re.IGNORECASE),
    re.compile(r"\bmkfs(\.\w+)?\b", re.IGNORECASE),
    re.compile(r"\bshutdown\b", re.IGNORECASE),
    re.compile(r"\breboot\b", re.IGNORECASE),
    re.compile(r"\bpoweroff\b", re.IGNORECASE),
    re.compile(r"\bsudo\s+", re.IGNORECASE),
    re.compile(r"\bchmod\s+777\b", re.IGNORECASE),
    re.compile(r"\bkill\s+-9\b", re.IGNORECASE),
    re.compile(r"\biptables\s+-F\b", re.IGNORECASE),
    re.compile(r":\(\)\s*\{.*\|.*&\s*\}", re.IGNORECASE),
]

ACTION_RISK: dict[str, RiskLevel] = {
    "system_status": RiskLevel.LOW,
    "network_info": RiskLevel.LOW,
    "battery_status": RiskLevel.LOW,
    "list_files": RiskLevel.LOW,
    "find_files": RiskLevel.LOW,
    "open_app": RiskLevel.LOW,
    "open_path": RiskLevel.LOW,
    "set_volume": RiskLevel.LOW,
    "adjust_volume": RiskLevel.LOW,
    "mute_volume": RiskLevel.LOW,
    "set_brightness": RiskLevel.LOW,
    "media_control": RiskLevel.LOW,
    "take_screenshot": RiskLevel.LOW,
    "tell_time": RiskLevel.LOW,
    "help": RiskLevel.LOW,
    "create_folder": RiskLevel.MEDIUM,
    "ping_host": RiskLevel.MEDIUM,
    "torch": RiskLevel.LOW,
    "vibrate": RiskLevel.LOW,
    "notify": RiskLevel.LOW,
    "read_clipboard": RiskLevel.LOW,
    "read_messages": RiskLevel.LOW,
    "read_notifications": RiskLevel.LOW,
    "read_screen": RiskLevel.LOW,
    "screen_nav": RiskLevel.LOW,
    "tap_screen": RiskLevel.MEDIUM,
    "type_text": RiskLevel.MEDIUM,
    "open_url": RiskLevel.LOW,
    "chat_reply": RiskLevel.LOW,
    "make_call": RiskLevel.HIGH,
    "send_sms": RiskLevel.HIGH,
    "whatsapp_message": RiskLevel.HIGH,
    "power_action": RiskLevel.HIGH,
    "run_shell": RiskLevel.HIGH,
}


def classify_action(action_name: str, args: dict | None = None) -> RiskLevel:
    """Return the risk level for a given action and its arguments."""
    args = args or {}
    if action_name == "run_shell":
        cmd = str(args.get("command", ""))
        if any(p.search(cmd) for p in HIGH_RISK_PATTERNS):
            return RiskLevel.HIGH
        return RiskLevel.HIGH  # Always confirm arbitrary shell commands
    if action_name == "power_action":
        mode = str(args.get("mode", "")).lower()
        if mode in ("lock",):
            return RiskLevel.LOW
        return RiskLevel.HIGH
    return ACTION_RISK.get(action_name, RiskLevel.HIGH)


def confirm_if_needed(
    action_name: str,
    description: str,
    args: dict | None = None,
    *,
    auto_confirm: bool = False,
    prompt_fn: Callable[[str], bool] | None = None,
) -> bool:
    """Ask for confirmation when an action is high-risk."""
    risk = classify_action(action_name, args)
    if risk != RiskLevel.HIGH:
        return True
    if auto_confirm:
        return True
    if prompt_fn is None:
        return False
    return prompt_fn(f"[CONFIRM {risk.value.upper()}] {description} — proceed? [y/N]: ")
