"""Kali Linux system actions invoked by the command router."""

from __future__ import annotations

import base64
import datetime as dt
import difflib
import json
import os
import platform
import re
import shlex
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from assistant.knowledge import SystemKnowledge
from assistant.mcp_client import MCPManager
from config import Config


DESKTOP_DIRS = (
    Path("/usr/share/applications"),
    Path("/usr/local/share/applications"),
    Path("~/.local/share/applications").expanduser(),
)

WEB_APP_SHORTCUTS: dict[str, str] = {
    "instagram": "https://www.instagram.com",
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google mail": "https://mail.google.com",
    "google calendar": "https://calendar.google.com",
    "google drive": "https://drive.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "gemini": "https://gemini.google.com",
    "telegram web": "https://web.telegram.org",
    "x": "https://x.com",
    "twitter": "https://x.com",
    "linkedin": "https://www.linkedin.com",
    "netflix": "https://www.netflix.com",
    "facebook": "https://www.facebook.com",
    "tiktok": "https://www.tiktok.com",
}

PROTECTED_SYSTEM_PREFIXES: tuple[str, ...] = (
    "/etc",
    "/boot",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/proc",
    "/sys",
    "/dev",
)


def scan_desktop_apps(dirs: tuple[Path, ...] = DESKTOP_DIRS) -> dict[str, list[str]]:
    """Discover installed Linux desktop apps from `.desktop` entries."""
    discovered: dict[str, list[str]] = {}
    for folder in dirs:
        if not folder.exists() or not folder.is_dir():
            continue
        for entry in folder.glob("*.desktop"):
            try:
                text = entry.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            name = ""
            exec_cmd = ""
            no_display = False
            in_entry = False
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("["):
                    in_entry = stripped == "[Desktop Entry]"
                    continue
                if not in_entry or "=" not in stripped:
                    continue
                k, v = stripped.split("=", 1)
                k = k.strip()
                v = v.strip()
                if k == "Name" and not name:
                    name = v
                elif k == "Exec" and not exec_cmd:
                    exec_cmd = v
                elif k == "NoDisplay" and v.lower() == "true":
                    no_display = True
            if no_display or not name or not exec_cmd:
                continue
            parts = shlex.split(re.sub(r"%[fFuUdDnNickvm]", "", exec_cmd).strip())
            if not parts:
                continue
            binary = parts[0]
            if "/" not in binary and not shutil.which(binary):
                continue
            for key in (name.lower(), entry.stem.lower(), Path(binary).name.lower()):
                if key:
                    discovered.setdefault(key, parts)
    return discovered


@dataclass
class ActionResult:
    ok: bool
    message: str
    data: str | None = None


def _run(cmd: list[str], *, timeout: int = 10, shell: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd if not shell else cmd[0],
        shell=shell,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _which_first(candidates: list[str]) -> str | None:
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return None


def scale_norm_coords(nx: float, ny: float, width: int, height: int) -> tuple[int, int]:
    """Convert Gemini 0..1000 normalized coordinates (or raw pixels if >1000) to safe screen pixels."""
    w = max(64, int(width))
    h = max(64, int(height))
    fx = float(nx)
    fy = float(ny)
    if 0.0 <= fx <= 1000.0 and 0.0 <= fy <= 1000.0:
        px = int(round((fx / 1000.0) * w))
        py = int(round((fy / 1000.0) * h))
    else:
        px = int(round(fx))
        py = int(round(fy))
    # Keep 3px margin away from screen edges/hot-corners
    return max(3, min(w - 4, px)), max(3, min(h - 4, py))


def _png_dimensions(png_bytes: bytes) -> tuple[int, int] | None:
    """Read exact width and height from a PNG IHDR header."""
    if len(png_bytes) >= 24 and png_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        try:
            w, h = struct.unpack(">II", png_bytes[16:24])
            if w > 0 and h > 0:
                return int(w), int(h)
        except struct.error:
            pass
    return None


_USER_SEND_OR_DELETE_RE = re.compile(
    r"\b(?:send|reply|respond|message\s+\S+\s+saying|tell\s+\S+\s+that|delete|remove|trash|pay|purchase|buy|submit)\b",
    re.IGNORECASE,
)

_DESTRUCTIVE_STEP_RE = re.compile(
    r"\b(?:send\s+message|click\s+send|hit\s+send|press\s+send|delete|remove|trash|pay|purchase|checkout|transfer\s+money)\b",
    re.IGNORECASE,
)


def _is_destructive_ui_step(step: dict, goal: str) -> bool:
    """Block unrequested send/delete/payment clicks or Enter-to-send during read/navigation tasks."""
    if _USER_SEND_OR_DELETE_RE.search(goal or ""):
        return False
    thought = f"{step.get('thought', '')} {step.get('summary', '')}"
    if _DESTRUCTIVE_STEP_RE.search(thought):
        return True
    return False


class KaliActions:
    """Safe, modular wrapper around common Kali Linux desktop and CLI actions."""

    def __init__(
        self,
        config: Config,
        mcp: MCPManager | None = None,
        knowledge: SystemKnowledge | None = None,
    ) -> None:
        self.config = config
        self.mcp = mcp or MCPManager()
        self.knowledge = knowledge or SystemKnowledge(config.knowledge_file)
        self._desktop_apps: dict[str, list[str]] = {}
        self._notify_cb: Callable[[str], None] | None = None
        self._registry: dict[str, Callable[..., ActionResult]] = {
            "system_status": self.system_status,
            "network_info": self.network_info,
            "wifi_status": self.wifi_status,
            "toggle_wifi": self.toggle_wifi,
            "battery_status": self.battery_status,
            "tell_time": self.tell_time,
            "open_app": self.open_app,
            "close_app": self.close_app,
            "open_path": self.open_path,
            "open_url": self.open_url,
            "web_search": self.web_search,
            "list_files": self.list_files,
            "find_files": self.find_files,
            "create_folder": self.create_folder,
            "read_file_content": self.read_file_content,
            "write_file_content": self.write_file_content,
            "edit_file_content": self.edit_file_content,
            "move_or_rename": self.move_or_rename,
            "delete_path": self.delete_path,
            "set_volume": self.set_volume,
            "adjust_volume": self.adjust_volume,
            "mute_volume": self.mute_volume,
            "set_brightness": self.set_brightness,
            "media_control": self.media_control,
            "take_screenshot": self.take_screenshot,
            "read_clipboard": self.read_clipboard,
            "copy_text": self.copy_text,
            "copy_ip": self.copy_ip,
            "add_note": self.add_note,
            "list_notes": self.list_notes,
            "set_timer": self.set_timer,
            "ping_host": self.ping_host,
            "power_action": self.power_action,
            "run_shell": self.run_shell,
            "list_mcp_tools": self.list_mcp_tools,
            "reload_mcp": self.reload_mcp,
            "mcp_call": self.mcp_call,
            "see_screen": self.see_screen,
            "screen_agent": self.screen_agent,
            "open_whatsapp": self.open_whatsapp,
            "scroll_screen": self.scroll_screen,
            "press_key": self.press_key,
            "click_at": self.click_at,
            "type_text": self.type_text,
            "open_in_antigravity": self.open_in_antigravity,
            "ask_antigravity": self.ask_antigravity,
            "antigravity_status": self.antigravity_status,
            "inspect_self": self.inspect_self,
            "list_open_windows": self.list_open_windows,
            "focus_window": self.focus_window,
            "explore_system": self.explore_system,
            "learn_fact": self.learn_fact,
            "forget_fact": self.forget_fact,
            "list_learned": self.list_learned,
            "mute_notifications": self.mute_notifications,
            "unmute_notifications": self.unmute_notifications,
            "answer": self.answer,
            "chat_reply": self.chat_reply,
            "help": self.help,
        }

    def refresh_desktop_apps(self) -> int:
        self._desktop_apps = scan_desktop_apps()
        return len(self._desktop_apps)

    def _resolve_app_command(self, app: str) -> list[str] | None:
        key = app.strip().lower()
        if not key:
            return None
        # 1. Explicit curated aliases
        candidates = self.config.app_aliases.get(key, [key])
        exe = _which_first(candidates)
        if exe:
            return [exe]
        # 2. Dynamic .desktop app catalog (lazy-loaded once)
        if not self._desktop_apps:
            self.refresh_desktop_apps()
        if key in self._desktop_apps:
            return self._desktop_apps[key]
        # 3. Fuzzy match against installed desktop app names
        matches = difflib.get_close_matches(key, list(self._desktop_apps.keys()), n=1, cutoff=0.68)
        if matches:
            return self._desktop_apps[matches[0]]
        return None

    def set_notify_callback(self, cb: Callable[[str], None] | None) -> None:
        self._notify_cb = cb

    def allowed_actions(self) -> set[str]:
        return set(self._registry.keys())

    def execute(self, action_name: str, args: dict | None = None) -> ActionResult:
        args = args or {}
        fn = self._registry.get(action_name)
        if not fn:
            return ActionResult(False, f"Unknown action: {action_name}")
        if self.config.dry_run and action_name not in ("help", "tell_time"):
            return ActionResult(True, f"[DRY RUN] Would run '{action_name}' with {args}")
        try:
            return fn(**args)
        except TypeError as exc:
            return ActionResult(False, f"Invalid arguments for '{action_name}': {exc}")
        except subprocess.TimeoutExpired:
            return ActionResult(False, f"Action '{action_name}' timed out.")
        except Exception as exc:  # pragma: no cover - defensive runtime guard
            return ActionResult(False, f"Error running '{action_name}': {exc}")

    def help(self) -> ActionResult:
        lines = [
            "Here are some things you can ask:",
            "- 'system status' / 'check ram and disk' / 'battery status'",
            "- 'what is my ip' / 'network info' / 'wifi status'",
            "- 'what time is it'",
            "- 'open terminal' / 'open firefox' / 'open wireshark' / 'open burp'",
            "- 'close firefox' (asks confirmation)",
            "- 'open github.com' / 'search nmap cheat sheet'",
            "- 'volume 50' / 'turn volume up' / 'turn volume down' / 'mute' / 'unmute'",
            "- 'brightness 70'",
            "- 'play' / 'pause' / 'next track' / 'previous track'",
            "- 'take a screenshot' / 'copy my ip' / 'read clipboard'",
            "- 'note scan lab subnet' / 'show notes' / 'set timer for 5 minutes'",
            "- 'list files in downloads' / 'create folder projects' / 'find file notes'",
            "- 'read file config.py' / 'write file notes.md' / 'edit file ...' / 'delete file ... (to Trash)'",
            "- 'what windows are open' / 'focus chrome' / 'antigravity status'",
            "- 'ping 8.8.8.8'",
            "- 'open whatsapp' / 'open whatsapp and read my latest message'",
            "- 'navigate on screen and click the first search result' (asks confirmation)",
            "- 'open antigravity' / 'open sankara-pos in antigravity'",
            "- 'ask antigravity to explain main.py' (asks confirmation)",
            "- 'explore my system' / 'what have you learned' / 'remember that I prefer Chrome'",
            "- 'lock screen' / 'sleep' / 'reboot' / 'shutdown' (with confirmation)",
            "- 'run command ls -la' (always asks confirmation first)",
        ]
        return ActionResult(True, "\n".join(lines))

    def answer(self, text: str = "") -> ActionResult:
        cleaned = (text or "").strip()
        if not cleaned:
            return ActionResult(True, "Right here and listening, sir.")
        return ActionResult(True, cleaned)

    def chat_reply(self, text: str = "") -> ActionResult:
        return self.answer(text)

    def tell_time(self) -> ActionResult:
        now = dt.datetime.now().strftime("%A, %B %d, %Y at %I:%M %p")
        return ActionResult(True, f"It is {now}.")

    def system_status(self) -> ActionResult:
        parts = [f"Host: {platform.node()} ({platform.system()} {platform.release()})"]
        try:
            load1, load5, load15 = os.getloadavg()
            parts.append(f"Load average: {load1:.2f}, {load5:.2f}, {load15:.2f}")
        except OSError:
            pass

        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            kv: dict[str, int] = {}
            for line in meminfo.read_text().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    num = v.strip().split()[0]
                    if num.isdigit():
                        kv[k.strip()] = int(num)
            total = kv.get("MemTotal", 0)
            avail = kv.get("MemAvailable", 0)
            if total > 0:
                used = total - avail
                pct = (used / total) * 100
                parts.append(f"RAM: {used / 1024 / 1024:.1f}/{total / 1024 / 1024:.1f} GiB ({pct:.0f}% used)")

        usage = shutil.disk_usage("/")
        disk_pct = (usage.used / usage.total) * 100 if usage.total else 0
        parts.append(f"Disk (/): {usage.used / 1024**3:.1f}/{usage.total / 1024**3:.1f} GiB ({disk_pct:.0f}% used)")
        return ActionResult(True, " | ".join(parts))

    def battery_status(self) -> ActionResult:
        power_dir = Path("/sys/class/power_supply")
        if power_dir.exists():
            for bat in sorted(power_dir.glob("BAT*")):
                cap = bat / "capacity"
                status = bat / "status"
                if cap.exists():
                    pct = cap.read_text().strip()
                    st = status.read_text().strip() if status.exists() else "Unknown"
                    return ActionResult(True, f"Battery ({bat.name}): {pct}% ({st}).")
        return ActionResult(True, "No battery detected (running on AC power or VM).")

    def network_info(self) -> ActionResult:
        ip_bin = shutil.which("ip")
        if ip_bin:
            proc = _run([ip_bin, "-brief", "addr"])
            if proc.returncode == 0 and proc.stdout.strip():
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip() and not ln.startswith("lo ")]
                summary = "\n".join(lines) if lines else proc.stdout.strip()
                return ActionResult(True, f"Network interfaces:\n{summary}", data=proc.stdout)
        return ActionResult(False, "Could not read network interfaces (`ip` command unavailable).")

    def _resolve_any_path(self, raw_path: str, *, must_exist: bool = False) -> Path:
        """Resolve user paths, folder shortcuts ('downloads/foo'), or discovered project names."""
        cleaned = (raw_path or "").strip().strip("\"'")
        if not cleaned:
            return Path.home()
        if cleaned.startswith(("/", "~", "./", "../")):
            return Path(cleaned).expanduser()

        known_roots = {
            "home": Path.home(),
            "downloads": Path.home() / "Downloads",
            "download": Path.home() / "Downloads",
            "documents": Path.home() / "Documents",
            "docs": Path.home() / "Documents",
            "desktop": Path.home() / "Desktop",
            "pictures": Path.home() / "Pictures",
        }
        parts = cleaned.split("/", 1)
        head_low = parts[0].strip().lower()
        if head_low in known_roots:
            base = known_roots[head_low]
            return (base / parts[1]) if len(parts) > 1 else base

        # Check if first segment or whole string matches a discovered project
        proj = self.knowledge.resolve_project_path(parts[0])
        if proj is not None:
            return (proj / parts[1]) if len(parts) > 1 else proj

        cand_cwd = Path(cleaned).expanduser()
        if cand_cwd.exists():
            return cand_cwd
        cand_home = Path.home() / cleaned
        if must_exist and not cand_home.exists():
            proj_full = self.knowledge.resolve_project_path(cleaned)
            if proj_full is not None:
                return proj_full
        return cand_home

    def open_app(self, app: str) -> ActionResult:
        raw = (app or "").strip()
        low = raw.lower()
        if low in ("whatsapp", "whatsapp web"):
            return self.open_whatsapp()
        cmd = self._resolve_app_command(raw)
        if cmd:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return ActionResult(True, f"{Path(cmd[0]).name} is up, sir.")
        if low in WEB_APP_SHORTCUTS:
            return self.open_url(WEB_APP_SHORTCUTS[low])
        # Fallback: check if user named a known project folder
        proj = self.knowledge.resolve_project_path(raw)
        if proj is not None and proj.exists():
            return self.open_in_antigravity(str(proj))
        return ActionResult(False, f"I couldn't find '{raw}' installed on this system, sir.")

    def open_path(self, path: str) -> ActionResult:
        target = Path(path).expanduser()
        if not target.exists():
            return ActionResult(False, f"Path does not exist: {target}")
        opener = shutil.which("xdg-open")
        if not opener:
            return ActionResult(False, "xdg-open is not installed.")
        subprocess.Popen([opener, str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return ActionResult(True, f"Opened {target}.")

    def list_files(self, directory: str = "~") -> ActionResult:
        target = Path(directory).expanduser()
        if not target.exists() or not target.is_dir():
            return ActionResult(False, f"Directory not found: {target}")
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        shown = entries[:25]
        names = [f"{p.name}/" if p.is_dir() else p.name for p in shown]
        suffix = f"\n... and {len(entries) - 25} more." if len(entries) > 25 else ""
        if not names:
            return ActionResult(True, f"{target} is empty.")
        return ActionResult(True, f"Contents of {target}:\n" + "\n".join(names) + suffix)

    def find_files(self, query: str, directory: str = "~") -> ActionResult:
        root = Path(directory).expanduser()
        if not root.exists():
            return ActionResult(False, f"Directory not found: {root}")
        q = query.strip().lower()
        skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv"}
        matches: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in skip_dirs]
            for name in filenames + dirnames:
                if q in name.lower():
                    matches.append(str(Path(dirpath) / name))
                    if len(matches) >= 20:
                        break
            if len(matches) >= 20:
                break
        if not matches:
            return ActionResult(True, f"No files matching '{query}' under {root}.")
        return ActionResult(True, f"Found {len(matches)} match(es):\n" + "\n".join(matches))

    def _get_volume_level(self) -> int | None:
        if shutil.which("pactl"):
            proc = _run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
            if proc.returncode == 0:
                m = re.search(r"(\d{1,3})%", proc.stdout)
                if m:
                    return int(m.group(1))
        if shutil.which("amixer"):
            proc = _run(["amixer", "-D", "pulse", "sget", "Master"])
            if proc.returncode == 0:
                m = re.search(r"\[(\d{1,3})%\]", proc.stdout)
                if m:
                    return int(m.group(1))
        return None

    def create_folder(self, path: str) -> ActionResult:
        target = self._resolve_any_path(path, must_exist=False)
        target.mkdir(parents=True, exist_ok=True)
        return ActionResult(True, f"Folder ready: {target}")

    def read_file_content(self, path: str, max_lines: int = 80) -> ActionResult:
        target = self._resolve_any_path(path, must_exist=True)
        if not target.exists():
            return ActionResult(False, f"File not found: {target}, sir.")
        if target.is_dir():
            return self.list_files(str(target))
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return ActionResult(False, f"Could not read {target.name}: {exc}")
        all_lines = text.splitlines()
        limit = max(5, min(250, int(max_lines)))
        snippet = "\n".join(all_lines[:limit])
        if len(snippet) > 3500:
            snippet = snippet[:3500] + "\n... (truncated)"
        elif len(all_lines) > limit:
            snippet += f"\n... ({len(all_lines) - limit} more lines)"
        return ActionResult(
            True,
            f"{target} ({len(all_lines)} lines):\n{snippet}" if snippet else f"{target.name} is empty, sir.",
            data=snippet,
        )

    def write_file_content(self, path: str, content: str = "", append: bool = False) -> ActionResult:
        if not (path or "").strip():
            return ActionResult(False, "No file path provided, sir.")
        target = self._resolve_any_path(path, must_exist=False)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            payload = str(content)
            if append and target.exists():
                with target.open("a", encoding="utf-8") as fh:
                    fh.write(payload)
                return ActionResult(True, f"Appended {len(payload)} characters to {target}, sir.", data=str(target))
            target.write_text(payload, encoding="utf-8")
            return ActionResult(True, f"Saved {target} ({len(payload)} characters), sir.", data=str(target))
        except OSError as exc:
            return ActionResult(False, f"Could not write {target}: {exc}")

    def edit_file_content(self, path: str, find_text: str, replace_text: str = "", count: int = 0) -> ActionResult:
        if not (path or "").strip():
            return ActionResult(False, "No file path provided, sir.")
        if not find_text:
            return ActionResult(False, "Tell me the text to find and replace, sir.")
        target = self._resolve_any_path(path, must_exist=True)
        if not target.exists() or not target.is_file():
            return ActionResult(False, f"File not found: {target}, sir.")
        try:
            original = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return ActionResult(False, f"Cannot edit {target.name}: {exc}")
        occurrences = original.count(find_text)
        if occurrences == 0:
            return ActionResult(False, f"Could not find '{find_text[:60]}' inside {target.name}, sir.")
        max_rep = int(count)
        if max_rep > 0:
            updated = original.replace(find_text, str(replace_text), max_rep)
            replaced = min(occurrences, max_rep)
        else:
            updated = original.replace(find_text, str(replace_text))
            replaced = occurrences
        try:
            target.write_text(updated, encoding="utf-8")
        except OSError as exc:
            return ActionResult(False, f"Could not save edits to {target.name}: {exc}")
        return ActionResult(True, f"Updated {target.name} ({replaced} replacement(s)), sir.", data=str(target))

    def move_or_rename(self, source: str, destination: str, copy: bool = False) -> ActionResult:
        if not (source or "").strip() or not (destination or "").strip():
            return ActionResult(False, "Both source and destination paths are required, sir.")
        src = self._resolve_any_path(source, must_exist=True)
        if not src.exists():
            return ActionResult(False, f"Source path does not exist: {src}, sir.")
        raw_dst = destination.strip().strip("\"'")
        if "/" not in raw_dst and not raw_dst.startswith("~"):
            dst = src.parent / raw_dst
        else:
            dst = self._resolve_any_path(raw_dst, must_exist=False)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if copy:
                if src.is_dir():
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(src, dst)
                return ActionResult(True, f"Copied {src.name} to {dst}, sir.", data=str(dst))
            moved_to = shutil.move(str(src), str(dst))
            return ActionResult(True, f"Moved {src.name} to {moved_to}, sir.", data=str(moved_to))
        except OSError as exc:
            return ActionResult(False, f"File operation failed: {exc}")

    def delete_path(self, path: str, permanent: bool = False) -> ActionResult:
        if not (path or "").strip():
            return ActionResult(False, "No path specified to delete, sir.")
        target = self._resolve_any_path(path, must_exist=True)
        if not target.exists():
            return ActionResult(False, f"Path not found: {target}, sir.")
        resolved_str = str(target.resolve())
        home_str = str(Path.home().resolve())
        if resolved_str in ("/", "/home", home_str) or any(
            resolved_str == p or resolved_str.startswith(p + "/") for p in PROTECTED_SYSTEM_PREFIXES
        ):
            return ActionResult(False, f"Refusing to delete protected system/home root: {target}, sir.")

        if not permanent:
            if shutil.which("gio"):
                proc = _run(["gio", "trash", str(target)], timeout=8)
                if proc.returncode == 0 and not target.exists():
                    return ActionResult(True, f"Moved {target.name} to Trash (recoverable), sir.", data=str(target))
            # Pure-Python FreeDesktop Trash fallback (works on /tmp and headless sessions too)
            trash_files = Path(os.getenv("KVA_TRASH_DIR", "~/.local/share/Trash/files")).expanduser()
            try:
                trash_files.mkdir(parents=True, exist_ok=True)
                dest = trash_files / target.name
                if dest.exists():
                    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
                    dest = trash_files / f"{target.stem}-{stamp}{target.suffix}"
                shutil.move(str(target), str(dest))
                return ActionResult(True, f"Moved {target.name} to Trash ({dest}), sir.", data=str(dest))
            except OSError as exc:
                return ActionResult(False, f"Could not move {target.name} to Trash: {exc}")

        try:
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
            return ActionResult(True, f"Permanently deleted {target.name}, sir.", data=str(target))
        except OSError as exc:
            return ActionResult(False, f"Permanent delete failed: {exc}")

    def set_volume(self, level: int) -> ActionResult:
        clamped = max(0, min(150, int(level)))
        if shutil.which("pactl"):
            proc = _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{clamped}%"])
            if proc.returncode == 0:
                return ActionResult(True, f"Volume set to {clamped}%.")
        if shutil.which("amixer"):
            proc = _run(["amixer", "-D", "pulse", "sset", "Master", f"{min(100, clamped)}%"])
            if proc.returncode == 0:
                return ActionResult(True, f"Volume set to {min(100, clamped)}%.")
        return ActionResult(False, "Neither `pactl` nor `amixer` is available to control volume.")

    def adjust_volume(self, delta: int) -> ActionResult:
        step = int(delta)
        sign = "+" if step >= 0 else ""
        if shutil.which("pactl"):
            proc = _run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{step}%"])
            if proc.returncode == 0:
                direction = "up" if step >= 0 else "down"
                now = self._get_volume_level()
                suffix = f" (now {now}%)" if now is not None else ""
                return ActionResult(True, f"Turned volume {direction} by {abs(step)}%{suffix}.")
        if shutil.which("amixer"):
            op = "+" if step >= 0 else "-"
            proc = _run(["amixer", "-D", "pulse", "sset", "Master", f"{abs(step)}%{op}"])
            if proc.returncode == 0:
                direction = "up" if step >= 0 else "down"
                now = self._get_volume_level()
                suffix = f" (now {now}%)" if now is not None else ""
                return ActionResult(True, f"Turned volume {direction} by {abs(step)}%{suffix}.")
        return ActionResult(False, "Neither `pactl` nor `amixer` is available to adjust volume.")

    def mute_volume(self, mute: bool = True) -> ActionResult:
        if shutil.which("pactl"):
            val = "1" if mute else "0"
            proc = _run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", val])
            if proc.returncode == 0:
                return ActionResult(True, "Audio muted." if mute else "Audio unmuted.")
        if shutil.which("amixer"):
            val = "mute" if mute else "unmute"
            proc = _run(["amixer", "-D", "pulse", "sset", "Master", val])
            if proc.returncode == 0:
                return ActionResult(True, "Audio muted." if mute else "Audio unmuted.")
        return ActionResult(False, "Neither `pactl` nor `amixer` is available to mute audio.")

    def set_brightness(self, level: int) -> ActionResult:
        clamped = max(5, min(100, int(level)))
        if shutil.which("brightnessctl"):
            proc = _run(["brightnessctl", "set", f"{clamped}%"])
            if proc.returncode == 0:
                return ActionResult(True, f"Brightness set to {clamped}%.")
        return ActionResult(False, "`brightnessctl` is not installed.")

    def media_control(self, command: str) -> ActionResult:
        valid = {"play", "pause", "play-pause", "next", "previous", "stop"}
        cmd = command.strip().lower()
        if cmd not in valid:
            return ActionResult(False, f"Unsupported media command: {cmd}")
        if not shutil.which("playerctl"):
            return ActionResult(False, "`playerctl` is not installed.")
        proc = _run(["playerctl", cmd])
        if proc.returncode == 0:
            return ActionResult(True, f"Media: {cmd}.")
        return ActionResult(False, proc.stderr.strip() or f"Media command '{cmd}' failed.")

    def take_screenshot(self) -> ActionResult:
        out_dir = Path("~/Pictures").expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"screenshot-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.png"
        if shutil.which("scrot"):
            proc = _run(["scrot", str(out_file)])
            if proc.returncode == 0:
                return ActionResult(True, f"Screenshot saved to {out_file}.")
        if shutil.which("xfce4-screenshooter"):
            proc = _run(["xfce4-screenshooter", "-f", "-s", str(out_file)])
            if proc.returncode == 0:
                return ActionResult(True, f"Screenshot saved to {out_file}.")
        if shutil.which("gnome-screenshot"):
            proc = _run(["gnome-screenshot", "-f", str(out_file)])
            if proc.returncode == 0:
                return ActionResult(True, f"Screenshot saved to {out_file}.")
        return ActionResult(False, "No screenshot tool found (install `scrot` or `xfce4-screenshooter`).")

    def ping_host(self, host: str, count: int = 3) -> ActionResult:
        target = host.strip()
        if (
            not target
            or target.startswith("-")
            or any(ch in target for ch in ";&|`$ \t\r\n")
            or not re.fullmatch(r"[a-zA-Z0-9.\-:]+", target)
        ):
            return ActionResult(False, f"Invalid host: {host}")
        if not shutil.which("ping"):
            return ActionResult(False, "`ping` is not installed.")
        proc = _run(["ping", "-c", str(max(1, min(5, int(count)))), target], timeout=12)
        output = (proc.stdout or proc.stderr).strip()
        tail = "\n".join(output.splitlines()[-3:]) if output else "No output."
        return ActionResult(proc.returncode == 0, f"Ping {target}:\n{tail}", data=output)

    def close_app(self, app: str) -> ActionResult:
        key = app.strip().lower()
        candidates = list(self.config.app_aliases.get(key, [key]))
        resolved = self._resolve_app_command(key)
        if resolved:
            exe_name = Path(resolved[0]).name
            if exe_name not in candidates:
                candidates.insert(0, exe_name)
        if not shutil.which("pkill"):
            return ActionResult(False, "`pkill` is not available on this system.")
        for name in candidates:
            proc = _run(["pkill", "-f", name])
            if proc.returncode == 0:
                return ActionResult(True, f"Closed {name}, sir.")
        return ActionResult(False, f"No running process matched '{app}', sir.")

    def list_mcp_tools(self) -> ActionResult:
        tools = self.mcp.list_tools()
        if not tools:
            return ActionResult(
                True,
                f"No MCP tools connected yet, sir. Add servers to {self.mcp.config_path} and say 'reload mcp'.",
            )
        lines = [f"- {t.qualified_name}: {t.description[:80]}" for t in tools[:25]]
        return ActionResult(True, f"Connected MCP tools ({len(tools)}):\n" + "\n".join(lines))

    def reload_mcp(self) -> ActionResult:
        count, errors = self.mcp.refresh_tools()
        if errors:
            return ActionResult(
                count > 0,
                f"Loaded {count} MCP tool(s), sir. Errors: {'; '.join(errors[:3])}",
            )
        return ActionResult(True, f"MCP reloaded — {count} tool(s) ready, sir.")

    def mcp_call(self, server: str, tool: str, arguments: dict | None = None) -> ActionResult:
        ok, output = self.mcp.call_tool(server, tool, arguments or {})
        return ActionResult(ok, output, data=output)

    def _capture_screen_png(self) -> bytes | None:
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = tmp.name
            captured = False
            if shutil.which("scrot"):
                captured = _run(["scrot", "-o", tmp_path], timeout=8).returncode == 0
            elif shutil.which("xfce4-screenshooter"):
                captured = _run(["xfce4-screenshooter", "-f", "-s", tmp_path], timeout=8).returncode == 0
            elif shutil.which("gnome-screenshot"):
                captured = _run(["gnome-screenshot", "-f", tmp_path], timeout=8).returncode == 0
            if not captured or not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
                return None
            return Path(tmp_path).read_bytes()
        except OSError:
            return None
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def _display_geometry(self, fallback_png: bytes | None = None) -> tuple[int, int]:
        if shutil.which("xdotool"):
            proc = _run(["xdotool", "getdisplaygeometry"], timeout=3)
            if proc.returncode == 0:
                parts = proc.stdout.strip().split()
                if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                    return int(parts[0]), int(parts[1])
        if fallback_png:
            dims = _png_dimensions(fallback_png)
            if dims:
                return dims
        return 1920, 1080

    def see_screen(self, question: str = "Briefly describe what is on my screen and highlight anything important.") -> ActionResult:
        if not self.config.gemini_api_key:
            return ActionResult(False, "Screen vision requires GEMINI_API_KEY to be set, sir.")
        try:
            png_bytes = self._capture_screen_png()
            if not png_bytes:
                return ActionResult(False, "Could not capture the screen, sir.")

            img_b64 = base64.b64encode(png_bytes).decode("ascii")
            prompt = (
                "You are Fox, a sharp JARVIS-style Kali Linux assistant. "
                "Address the user as 'sir'. Answer concisely in 1-3 crisp sentences suitable for voice "
                "(no emojis or raw markdown). "
                f"Question: {question}"
            )
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{self.config.gemini_model}:generateContent"
            )
            payload = json.dumps(
                {
                    "contents": [
                        {
                            "parts": [
                                {"text": prompt},
                                {"inline_data": {"mime_type": "image/png", "data": img_b64}},
                            ]
                        }
                    ],
                    "generationConfig": {
                        "thinkingConfig": {"thinkingBudget": 0},
                        "maxOutputTokens": 280,
                        "temperature": 0.25,
                    },
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.config.gemini_api_key,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=25) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                parts = candidates[0].get("content", {}).get("parts") or [] if candidates else []
                text = (parts[0].get("text", "") if parts else "").strip()
                if not text:
                    return ActionResult(False, "Gemini returned an empty vision reply, sir.")
                from assistant.voice import strip_emojis

                cleaned = strip_emojis(text) or text
                return ActionResult(True, cleaned, data=cleaned)
        except urllib.error.HTTPError as exc:
            return ActionResult(False, f"Vision API HTTP error {exc.code}, sir.")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            return ActionResult(False, f"Screen vision failed: {exc}")

    def screen_agent(self, goal: str, max_steps: int = 6) -> ActionResult:
        """Observe -> Think -> Act visual computer-use loop using scrot, Gemini Vision, and xdotool."""
        task = (goal or "").strip()
        if not task:
            return ActionResult(False, "Please tell me what to do on your screen, sir.")
        if not self.config.gemini_api_key:
            return ActionResult(False, "Visual screen navigation requires GEMINI_API_KEY, sir.")
        if not shutil.which("xdotool"):
            return ActionResult(False, "`xdotool` is required for screen navigation, sir.")

        from assistant.voice import strip_emojis

        steps_limit = max(1, min(6, int(max_steps)))
        history: list[str] = []
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.config.gemini_model}:generateContent"
        )

        for step_num in range(1, steps_limit + 1):
            png_bytes = self._capture_screen_png()
            if not png_bytes:
                return ActionResult(False, "Could not capture the screen for navigation, sir.")
            width, height = self._display_geometry(png_bytes)
            img_b64 = base64.b64encode(png_bytes).decode("ascii")
            hist_block = "\n".join(f"- {h}" for h in history) if history else "(none yet)"

            prompt = (
                "You are Fox, a sharp JARVIS-style visual computer-use agent controlling the user's Kali Linux desktop.\n"
                f"Screen resolution: {width}x{height}. Coordinates x and y MUST be normalized 0 to 1000 "
                "(0,0 = top-left; 1000,1000 = bottom-right).\n"
                f"User Goal: {task}\n"
                f"Step {step_num} of {steps_limit}. Previous actions:\n{hist_block}\n\n"
                "Inspect the screenshot carefully and respond ONLY with a single valid JSON object (no markdown fences):\n"
                '{"op": "click|double_click|right_click|type|key|scroll|wait|done|blocked", '
                '"x": 500, "y": 300, "text": "", "key": "", "direction": "down", '
                '"thought": "brief UI target", "summary": "crisp spoken reply for sir (no emojis)"}\n'
                "Rules:\n"
                "- Use 'done' as soon as the goal is visible/complete, putting the full spoken answer (such as the message text and sender) in 'summary'.\n"
                "- Use 'blocked' if a login QR code, password prompt, or CAPTCHA blocks progress (NEVER click or solve CAPTCHAs).\n"
                "- NEVER click Send, Delete, or Pay unless the User Goal explicitly asks to send or delete.\n"
                "- For 'type', include 'x' and 'y' of the text/search box if it is not focused yet, and set 'key': 'Return' if Enter should be pressed after typing (e.g. searching a contact).\n"
                "- Do not repeat the exact same click coordinate if it already failed in Previous actions."
            )
            payload = json.dumps(
                {
                    "contents": [
                        {
                            "parts": [
                                {"text": prompt},
                                {"inline_data": {"mime_type": "image/png", "data": img_b64}},
                            ]
                        }
                    ],
                    "generationConfig": {
                        "thinkingConfig": {"thinkingBudget": 0},
                        "maxOutputTokens": 360,
                        "temperature": 0.15,
                    },
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.config.gemini_api_key,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=25) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                candidates = data.get("candidates") or []
                parts = candidates[0].get("content", {}).get("parts") or [] if candidates else []
                raw_text = (parts[0].get("text", "") if parts else "").strip()
            except urllib.error.HTTPError as exc:
                return ActionResult(False, f"Visual agent HTTP error {exc.code}, sir.")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                return ActionResult(False, f"Visual agent connection failed: {exc}")

            cleaned_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
            step: dict | None = None
            try:
                obj = json.loads(cleaned_json)
                if isinstance(obj, dict):
                    step = obj
            except json.JSONDecodeError:
                m = re.search(r"\{.*\}", cleaned_json, re.DOTALL)
                if m:
                    try:
                        obj = json.loads(m.group(0))
                        if isinstance(obj, dict):
                            step = obj
                    except json.JSONDecodeError:
                        step = None
            if not step:
                return ActionResult(False, "Visual agent could not parse the next screen action, sir.")

            op = str(step.get("op") or "").strip().lower()
            thought = str(step.get("thought") or "").strip()
            summary = strip_emojis(str(step.get("summary") or "").strip())

            if op == "done":
                msg = summary or "Screen task completed, sir."
                return ActionResult(True, msg, data="\n".join([*history, f"done: {msg}"]))
            if op == "blocked":
                msg = summary or "I'm blocked on screen (login or verification needed), sir."
                return ActionResult(False, msg, data="\n".join([*history, f"blocked: {msg}"]))

            if _is_destructive_ui_step(step, task):
                msg = "Paused before a send, delete, or payment action for your safety, sir."
                return ActionResult(False, msg, data="\n".join(history))

            if op in ("click", "double_click", "right_click"):
                if step.get("x") is None or step.get("y") is None:
                    return ActionResult(False, "Visual agent omitted click coordinates, sir.")
                px, py = scale_norm_coords(float(step["x"]), float(step["y"]), width, height)
                btn = "double" if op == "double_click" else ("right" if op == "right_click" else "left")
                res = self.click_at(px, py, button=btn)
                if not res.ok:
                    return res
                history.append(f"step {step_num}: {op} at ({px}, {py}) [{thought}]")
                time.sleep(0.75)
            elif op == "type":
                txt = str(step.get("text") or "")
                if step.get("x") is not None and step.get("y") is not None:
                    px, py = scale_norm_coords(float(step["x"]), float(step["y"]), width, height)
                    self.click_at(px, py, button="left")
                    time.sleep(0.25)
                if txt:
                    res = self.type_text(txt)
                    if not res.ok:
                        return res
                follow_key = str(step.get("key") or "").strip()
                if follow_key and (
                    follow_key.lower() not in ("return", "enter") or _USER_SEND_OR_DELETE_RE.search(task) or "search" in thought.lower()
                ):
                    time.sleep(0.15)
                    self.press_key(follow_key)
                history.append(f"step {step_num}: typed '{txt[:30]}' [{thought}]")
                time.sleep(0.75)
            elif op == "key":
                k = str(step.get("key") or "").strip()
                if not k:
                    return ActionResult(False, "Visual agent omitted key name, sir.")
                res = self.press_key(k)
                if not res.ok:
                    return res
                history.append(f"step {step_num}: key '{k}' [{thought}]")
                time.sleep(0.65)
            elif op == "scroll":
                direction = str(step.get("direction") or "down").strip().lower()
                res = self.scroll_screen(direction=direction, amount=5)
                if not res.ok:
                    return res
                history.append(f"step {step_num}: scroll {direction} [{thought}]")
                time.sleep(0.65)
            elif op == "wait":
                time.sleep(1.2)
                history.append(f"step {step_num}: waited [{thought}]")
            else:
                return ActionResult(False, f"Unsupported visual operation '{op}', sir.")

        # Final visual readback after max_steps so sir always gets a meaningful spoken summary
        final_view = self.see_screen(
            f"We just performed these steps for '{task}': {'; '.join(history)}. "
            "Report the current result or read any requested message visible on screen concisely."
        )
        if final_view.ok:
            return ActionResult(True, final_view.message, data="\n".join(history))
        return ActionResult(True, f"Completed {len(history)} navigation step(s) on screen, sir.", data="\n".join(history))

    def open_whatsapp(self, contact: str = "", read_messages: bool = False, goal: str = "") -> ActionResult:
        """Focus an existing WhatsApp Web window or open it in Chrome, then optionally navigate/read via screen_agent."""
        focused_existing = False
        if shutil.which("xdotool"):
            proc = _run(["xdotool", "search", "--name", "WhatsApp"], timeout=3)
            win_ids = [w.strip() for w in proc.stdout.splitlines() if w.strip().isdigit()] if proc.returncode == 0 else []
            if win_ids:
                act = _run(["xdotool", "windowactivate", "--sync", win_ids[-1]], timeout=4)
                focused_existing = act.returncode == 0

        if not focused_existing:
            browser = _which_first(["google-chrome", "chromium", "firefox-esr", "firefox", "xdg-open"])
            if not browser:
                return ActionResult(False, "No web browser found to open WhatsApp Web, sir.")
            subprocess.Popen(
                [browser, "https://web.whatsapp.com"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )

        who = (contact or "").strip()
        extra_goal = (goal or "").strip()
        if not who and not read_messages and not extra_goal:
            return ActionResult(
                True,
                "Brought WhatsApp Web to the front, sir." if focused_existing else "Opening WhatsApp Web for you, sir.",
            )

        # Wait briefly for window focus or browser tab load before visual inspection
        time.sleep(0.9 if focused_existing else 4.0)

        if who and read_messages:
            agent_goal = (
                f"In WhatsApp Web, open the chat with '{who}' (click it in the left chat list or use the search box) "
                "and read aloud the latest message(s) in that chat. Do NOT send any message."
            )
        elif who:
            agent_goal = f"In WhatsApp Web, find and open the chat with '{who}'. Do NOT send any message."
        elif extra_goal:
            agent_goal = f"In WhatsApp Web: {extra_goal}"
        else:
            agent_goal = (
                "In WhatsApp Web, inspect the chat list and open/read the latest unread or most recent message, "
                "reporting who sent it and what they said. Do NOT send any message."
            )
        return self.screen_agent(goal=agent_goal, max_steps=6)

    def scroll_screen(self, direction: str = "down", amount: int = 5) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(False, "`xdotool` is not installed.")
        d = direction.strip().lower()
        button = "4" if d == "up" else "5"
        clicks = str(max(1, min(20, int(amount))))
        proc = _run(["xdotool", "click", "--repeat", clicks, "--delay", "40", button])
        if proc.returncode == 0:
            return ActionResult(True, f"Scrolled {d}, sir.")
        return ActionResult(False, proc.stderr.strip() or f"Scroll {d} failed.")

    def press_key(self, key: str) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(False, "`xdotool` is not installed.")
        k = key.strip()
        if not k or any(ch in k for ch in ";&|`$\n\r"):
            return ActionResult(False, f"Invalid key: {key}")
        proc = _run(["xdotool", "key", k])
        if proc.returncode == 0:
            return ActionResult(True, f"Pressed {k}, sir.")
        return ActionResult(False, proc.stderr.strip() or f"Could not press '{k}'.")

    def click_at(self, x: int, y: int, button: str = "left") -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(False, "`xdotool` is not installed.")
        xi, yi = max(0, int(x)), max(0, int(y))
        b = button.strip().lower()
        if b == "double":
            proc = _run(["xdotool", "mousemove", str(xi), str(yi), "click", "--repeat", "2", "1"])
        elif b == "right":
            proc = _run(["xdotool", "mousemove", str(xi), str(yi), "click", "3"])
        else:
            proc = _run(["xdotool", "mousemove", str(xi), str(yi), "click", "1"])
        if proc.returncode == 0:
            return ActionResult(True, f"Clicked ({xi}, {yi}), sir.")
        return ActionResult(False, proc.stderr.strip() or "Click failed.")

    def type_text(self, text: str) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(False, "`xdotool` is not installed.")
        payload = str(text)
        if not payload:
            return ActionResult(False, "Nothing to type.")
        proc = _run(["xdotool", "type", "--clearmodifiers", "--delay", "12", payload], timeout=15)
        if proc.returncode == 0:
            return ActionResult(True, "Typed text, sir.")
        return ActionResult(False, proc.stderr.strip() or "Typing failed.")

    def open_in_antigravity(self, target: str = "") -> ActionResult:
        exe = _which_first(["antigravity", "antigravity-ide"])
        if not exe:
            return ActionResult(False, "Antigravity IDE is not installed on this system, sir.")
        raw = (target or "").strip().strip("\"'")
        if not raw:
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return ActionResult(True, "Antigravity IDE is open, sir.")

        m_line = re.match(r"^(.+?)(?::(\d+)|\s+line\s+(\d+))$", raw, re.IGNORECASE)
        if m_line:
            raw_path = m_line.group(1).strip()
            line_no = m_line.group(2) or m_line.group(3)
            resolved = self.knowledge.resolve_project_path(raw_path)
            if resolved is None:
                return ActionResult(False, f"I couldn't locate '{raw_path}' for Antigravity, sir.")
            subprocess.Popen(
                [exe, "-g", f"{resolved}:{line_no}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return ActionResult(True, f"Opened {resolved.name} at line {line_no} in Antigravity, sir.")

        resolved = self.knowledge.resolve_project_path(raw)
        if resolved is None:
            return ActionResult(False, f"I couldn't locate project or file '{raw}', sir.")
        subprocess.Popen(
            [exe, "-r", str(resolved)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return ActionResult(True, f"Opened {resolved.name} in Antigravity, sir.")

    def ask_antigravity(self, prompt: str, directory: str = "") -> ActionResult:
        q = (prompt or "").strip()
        if not q:
            return ActionResult(False, "No prompt provided for Antigravity, sir.")
        extra_paths = f"{os.environ.get('PATH', '')}:{Path.home() / '.local/bin'}:{Path.home() / '.gemini/bin'}"
        agy_bin = shutil.which("agy", path=extra_paths)
        if not agy_bin:
            return ActionResult(False, "The `agy` CLI was not found on PATH or ~/.local/bin, sir.")

        cmd: list[str] = [agy_bin]
        raw_dir = (directory or "").strip()
        if raw_dir:
            resolved_dir = self.knowledge.resolve_project_path(raw_dir)
            if resolved_dir and resolved_dir.exists():
                add_target = resolved_dir if resolved_dir.is_dir() else resolved_dir.parent
                cmd.extend(["--add-dir", str(add_target)])
        cmd.extend(["-p", q, "--output-format", "text"])

        proc = _run(cmd, timeout=90)
        out = (proc.stdout or proc.stderr or "").strip()
        if not out:
            out = "Antigravity finished with no text output, sir."
        short = out if len(out) <= 1800 else out[:1800] + "\n... (truncated)"
        return ActionResult(proc.returncode == 0, short, data=out)

    def antigravity_status(self) -> ActionResult:
        """Inspect currently open Antigravity IDE windows and projects active today."""
        open_titles: list[str] = []
        if shutil.which("xdotool"):
            proc = _run(["xdotool", "search", "--name", "Antigravity"], timeout=3)
            if proc.returncode == 0:
                for wid in proc.stdout.splitlines():
                    wid = wid.strip()
                    if not wid.isdigit():
                        continue
                    wname = _run(["xdotool", "getwindowname", wid], timeout=2)
                    title = (wname.stdout or "").strip()
                    if title and title not in open_titles:
                        open_titles.append(title)

        today = dt.date.today()
        active_today: list[str] = []
        with self.knowledge._lock:
            projects = dict(self.knowledge.data.get("projects", {}))
        if not projects:
            self.knowledge.explore_once()
            with self.knowledge._lock:
                projects = dict(self.knowledge.data.get("projects", {}))

        for info in projects.values():
            pdir = Path(info.get("path", ""))
            if not pdir.is_dir():
                continue
            touched_today = False
            candidates = [pdir / ".git" / "index", pdir / ".git" / "FETCH_HEAD", pdir / ".git" / "COMMIT_EDITMSG"]
            try:
                candidates.extend(
                    c for c in list(pdir.iterdir())[:20] if not c.name.startswith(".") or c.name == ".git"
                )
            except OSError:
                pass
            for c in candidates:
                try:
                    if c.exists() and dt.date.fromtimestamp(c.stat().st_mtime) == today:
                        touched_today = True
                        break
                except OSError:
                    continue
            if touched_today:
                branch = info.get("branch") or "main"
                dirty_note = ""
                if (pdir / ".git").exists() and shutil.which("git"):
                    gs = _run(["git", "-C", str(pdir), "status", "--porcelain"], timeout=2)
                    if gs.returncode == 0:
                        changed = len([ln for ln in gs.stdout.splitlines() if ln.strip()])
                        if changed:
                            dirty_note = f", {changed} modified file(s)"
                active_today.append(f"{info.get('name', pdir.name)} ({branch}{dirty_note})")

        parts: list[str] = []
        if open_titles:
            cleaned_wins = [re.sub(r"\s*-\s*Antigravity(?:\s+IDE)?\s*$", "", t).strip() for t in open_titles]
            parts.append(f"Currently open in Antigravity IDE: {', '.join(cleaned_wins)}.")
        else:
            parts.append("Antigravity IDE doesn't have an open window on screen right now, sir.")
        if active_today:
            parts.append(f"Projects worked on today ({today.isoformat()}): {', '.join(active_today[:8])}.")
        msg = " ".join(parts)
        return ActionResult(True, msg, data=msg)

    def list_open_windows(self) -> ActionResult:
        if not shutil.which("xdotool"):
            return ActionResult(False, "`xdotool` is not installed, sir.")
        proc = _run(["xdotool", "search", "--onlyvisible", "--name", "."], timeout=3)
        if proc.returncode != 0:
            return ActionResult(True, "No visible desktop windows detected, sir.")
        ignore_exact = {"xfce4-panel", "desktop", "plank", "dock", "fox"}
        titles: list[str] = []
        for wid in proc.stdout.splitlines():
            wid = wid.strip()
            if not wid.isdigit():
                continue
            w = _run(["xdotool", "getwindowname", wid], timeout=2)
            t = (w.stdout or "").strip()
            if not t or t.lower() in ignore_exact or t in titles:
                continue
            titles.append(t)
        if not titles:
            return ActionResult(True, "No application windows are currently open, sir.")
        return ActionResult(True, f"Open windows ({len(titles)}):\n" + "\n".join(f"- {t}" for t in titles[:20]), data="\n".join(titles))

    def focus_window(self, name: str) -> ActionResult:
        query = (name or "").strip()
        if not query:
            return ActionResult(False, "Tell me which window to bring to the front, sir.")
        if not shutil.which("xdotool"):
            return ActionResult(False, "`xdotool` is not installed, sir.")
        proc = _run(["xdotool", "search", "--onlyvisible", "--name", query], timeout=3)
        win_ids = [w.strip() for w in proc.stdout.splitlines() if w.strip().isdigit()] if proc.returncode == 0 else []
        if not win_ids:
            return ActionResult(False, f"No open window matched '{query}', sir.")
        target_id = win_ids[-1]
        title_proc = _run(["xdotool", "getwindowname", target_id], timeout=2)
        title = (title_proc.stdout or query).strip()
        act = _run(["xdotool", "windowactivate", "--sync", target_id], timeout=3)
        if act.returncode == 0:
            return ActionResult(True, f"Focused '{title}', sir.")
        return ActionResult(False, f"Could not focus '{title}', sir.")

    def explore_system(self) -> ActionResult:
        stats = self.knowledge.explore_once()
        report = self.knowledge.summary_report()
        return ActionResult(
            True,
            f"System scan complete, sir — indexed {stats['projects_count']} projects and {stats['tools_count']} tools.\n{report}",
            data=report,
        )

    def learn_fact(self, fact: str) -> ActionResult:
        cleaned = (fact or "").strip()
        if not cleaned:
            return ActionResult(False, "Nothing to remember, sir.")
        if not self.knowledge.learn_fact(cleaned):
            return ActionResult(False, "I couldn't store that fact (empty or sensitive credential text), sir.")
        return ActionResult(True, f"Noted and remembered, sir: {cleaned}")

    def forget_fact(self, query: str) -> ActionResult:
        q = (query or "").strip()
        if not q:
            return ActionResult(False, "Tell me which fact to forget, sir.")
        removed = self.knowledge.forget_fact(q)
        if removed == 0:
            return ActionResult(True, f"I didn't find any learned facts matching '{q}', sir.")
        return ActionResult(True, f"Forgot {removed} learned fact(s) matching '{q}', sir.")

    def list_learned(self) -> ActionResult:
        report = self.knowledge.summary_report()
        return ActionResult(True, report, data=report)

    def inspect_self(self) -> ActionResult:
        """Audit Fox's unified logs, self-learning progress, and offline AI readiness."""
        ollama_models: list[str] = []
        base = self.config.ollama_url.rsplit("/api/", 1)[0] if "/api/" in self.config.ollama_url else "http://localhost:11434"
        try:
            with urllib.request.urlopen(f"{base}/api/tags", timeout=1.5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            ollama_models = [
                str(m.get("name") or "")
                for m in (data.get("models") or [])
                if isinstance(m, dict) and m.get("name")
            ]
        except Exception:
            ollama_models = []

        hf_hub = Path("~/.cache/huggingface/hub").expanduser()
        whisper_cached = hf_hub.exists() and any(hf_hub.glob("models--*faster-whisper*"))
        piper_dir = Path("~/.local/share/piper-voices").expanduser()
        piper_ready = piper_dir.exists() and any(piper_dir.glob("*.onnx"))

        report = self.knowledge.self_diagnostic_report(
            ollama_models=ollama_models,
            whisper_cached=whisper_cached,
            piper_ready=piper_ready,
        )
        return ActionResult(True, report, data=report)

    def mute_notifications(self, source: str) -> ActionResult:
        src = (source or "").strip()
        if not src:
            return ActionResult(False, "Please tell me which app or sender to mute, sir.")
        if not self.knowledge.mute_notification_source(src):
            return ActionResult(False, f"Could not mute '{src}', sir.")
        return ActionResult(True, f"Understood, sir. Voice notifications from {src} are now silenced.")

    def unmute_notifications(self, source: str) -> ActionResult:
        src = (source or "").strip()
        if not src:
            return ActionResult(False, "Please tell me which app or sender to unmute, sir.")
        removed = self.knowledge.unmute_notification_source(src)
        if removed == 0:
            return ActionResult(True, f"Notifications from {src} were not muted, sir.")
        return ActionResult(True, f"Re-enabled voice notifications from {src}, sir.")

    def open_url(self, url: str) -> ActionResult:
        raw = url.strip()
        if not raw:
            return ActionResult(False, "No URL provided.")
        if not raw.startswith(("http://", "https://")):
            raw = f"https://{raw}"
        opener = shutil.which("xdg-open")
        if not opener:
            return ActionResult(False, "`xdg-open` is not installed.")
        subprocess.Popen([opener, raw], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return ActionResult(True, f"Opening {raw}, sir.")

    def web_search(self, query: str) -> ActionResult:
        q = query.strip()
        if not q:
            return ActionResult(False, "Empty search query.")
        url = f"https://duckduckgo.com/?q={urllib.parse.quote_plus(q)}"
        return self.open_url(url)

    def wifi_status(self) -> ActionResult:
        if not shutil.which("nmcli"):
            return ActionResult(False, "`nmcli` is not installed.")
        proc = _run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"])
        if proc.returncode != 0:
            return ActionResult(False, proc.stderr.strip() or "Could not query Wi-Fi status.")
        for line in proc.stdout.splitlines():
            parts = line.split(":")
            if parts and parts[0] == "yes":
                ssid = parts[1] if len(parts) > 1 else "unknown"
                sig = parts[2] if len(parts) > 2 else "?"
                return ActionResult(True, f"Wi-Fi connected to '{ssid}' (signal {sig}%).")
        return ActionResult(True, "Wi-Fi is disconnected.")

    def toggle_wifi(self, enabled: bool) -> ActionResult:
        if not shutil.which("nmcli"):
            return ActionResult(False, "`nmcli` is not installed.")
        state = "on" if enabled else "off"
        proc = _run(["nmcli", "radio", "wifi", state])
        if proc.returncode == 0:
            return ActionResult(True, f"Wi-Fi turned {state}.")
        return ActionResult(False, proc.stderr.strip() or f"Failed to turn Wi-Fi {state}.")

    def _primary_ip(self) -> str:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(0.2)
                s.connect(("8.8.8.8", 80))
                return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"

    def copy_text(self, text: str) -> ActionResult:
        payload = str(text)
        if shutil.which("wl-copy"):
            subprocess.run(["wl-copy"], input=payload, text=True, check=False, timeout=5)
            return ActionResult(True, f"Copied to clipboard: {payload}")
        if shutil.which("xclip"):
            subprocess.run(["xclip", "-selection", "clipboard"], input=payload, text=True, check=False, timeout=5)
            return ActionResult(True, f"Copied to clipboard: {payload}")
        if shutil.which("xsel"):
            subprocess.run(["xsel", "--clipboard", "--input"], input=payload, text=True, check=False, timeout=5)
            return ActionResult(True, f"Copied to clipboard: {payload}")
        return ActionResult(False, "No clipboard tool found (install `xclip`, `xsel`, or `wl-clipboard`).")

    def copy_ip(self) -> ActionResult:
        ip = self._primary_ip()
        return self.copy_text(ip)

    def read_clipboard(self) -> ActionResult:
        for cmd in (["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]):
            if shutil.which(cmd[0]):
                proc = _run(cmd, timeout=5)
                if proc.returncode == 0:
                    txt = proc.stdout.strip()
                    if not txt:
                        return ActionResult(True, "Clipboard is empty.")
                    return ActionResult(True, f"Clipboard:\n{txt[:500]}")
        return ActionResult(False, "No clipboard tool found (install `xclip`, `xsel`, or `wl-clipboard`).")

    def add_note(self, text: str) -> ActionResult:
        note = text.strip()
        if not note:
            return ActionResult(False, "Note text is empty.")
        self.config.notes_file.parent.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        with self.config.notes_file.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {note}\n")
        return ActionResult(True, f"Saved note: {note}")

    def list_notes(self) -> ActionResult:
        if not self.config.notes_file.exists():
            return ActionResult(True, "No notes saved yet.")
        lines = [ln for ln in self.config.notes_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines:
            return ActionResult(True, "No notes saved yet.")
        recent = lines[-15:]
        return ActionResult(True, "Recent notes:\n" + "\n".join(recent))

    def set_timer(self, seconds: int, label: str = "Timer") -> ActionResult:
        secs = max(1, min(86400, int(seconds)))
        title = label.strip() or "Timer"

        def _fire() -> None:
            msg = f"{title} finished!"
            if shutil.which("notify-send"):
                try:
                    subprocess.Popen(["notify-send", self.config.assistant_name, msg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except OSError:
                    pass
            if self._notify_cb:
                self._notify_cb(msg)

        t = threading.Timer(secs, _fire)
        t.daemon = True
        t.start()

        if secs >= 60 and secs % 60 == 0:
            human = f"{secs // 60} minute(s)"
        elif secs >= 60:
            human = f"{secs // 60}m {secs % 60}s"
        else:
            human = f"{secs} second(s)"
        return ActionResult(True, f"{title} set for {human}.")

    def power_action(self, mode: str) -> ActionResult:
        m = mode.strip().lower()
        if m == "lock":
            for cmd in (["loginctl", "lock-session"], ["xflock4"], ["dm-tool", "lock"]):
                if shutil.which(cmd[0]):
                    proc = _run(cmd)
                    if proc.returncode == 0:
                        return ActionResult(True, "Screen locked.")
            return ActionResult(False, "No screen-lock command available.")
        if m == "sleep":
            return ActionResult(_run(["systemctl", "suspend"]).returncode == 0, "Suspending system.")
        if m == "reboot":
            return ActionResult(_run(["systemctl", "reboot"]).returncode == 0, "Rebooting system.")
        if m == "shutdown":
            return ActionResult(_run(["systemctl", "poweroff"]).returncode == 0, "Shutting down system.")
        return ActionResult(False, f"Unsupported power action: {mode}")

    def run_shell(self, command: str) -> ActionResult:
        cmd = command.strip()
        if not cmd:
            return ActionResult(False, "No command provided.")
        proc = _run([cmd], shell=True, timeout=30)
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        combined = "\n".join(p for p in [out, f"STDERR: {err}" if err else ""] if p)
        if not combined:
            combined = "(no output)"
        if len(combined) > 1500:
            combined = combined[:1500] + "\n... (truncated)"
        return ActionResult(proc.returncode == 0, f"Exit {proc.returncode}:\n{combined}", data=combined)
