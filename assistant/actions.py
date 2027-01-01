"""Kali Linux system actions invoked by the command router."""

from __future__ import annotations

import datetime as dt
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from config import Config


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


class KaliActions:
    """Safe, modular wrapper around common Kali Linux desktop and CLI actions."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._registry: dict[str, Callable[..., ActionResult]] = {
            "system_status": self.system_status,
            "network_info": self.network_info,
            "battery_status": self.battery_status,
            "tell_time": self.tell_time,
            "open_app": self.open_app,
            "open_path": self.open_path,
            "list_files": self.list_files,
            "find_files": self.find_files,
            "create_folder": self.create_folder,
            "set_volume": self.set_volume,
            "adjust_volume": self.adjust_volume,
            "mute_volume": self.mute_volume,
            "set_brightness": self.set_brightness,
            "media_control": self.media_control,
            "take_screenshot": self.take_screenshot,
            "ping_host": self.ping_host,
            "power_action": self.power_action,
            "run_shell": self.run_shell,
            "chat_reply": self.chat_reply,
            "help": self.help,
        }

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
            "- 'system status' / 'check ram and disk'",
            "- 'what is my ip' / 'network info'",
            "- 'what time is it'",
            "- 'open terminal' / 'open firefox' / 'open wireshark' / 'open burp'",
            "- 'volume 50' / 'turn volume up' / 'turn volume down' / 'mute' / 'unmute'",
            "- 'brightness 70'",
            "- 'play' / 'pause' / 'next track' / 'previous track'",
            "- 'take a screenshot'",
            "- 'list files in downloads' / 'create folder projects' / 'find file notes'",
            "- 'ping 8.8.8.8'",
            "- 'lock screen' / 'sleep' / 'reboot' / 'shutdown' (with confirmation)",
            "- 'run command ls -la' (always asks confirmation first)",
        ]
        return ActionResult(True, "\n".join(lines))

    def chat_reply(self, text: str) -> ActionResult:
        return ActionResult(True, text)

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

    def open_app(self, app: str) -> ActionResult:
        key = app.strip().lower()
        candidates = self.config.app_aliases.get(key, [key])
        exe = _which_first(candidates)
        if not exe:
            return ActionResult(False, f"Could not find '{app}' on this system. Tried: {', '.join(candidates)}")
        subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return ActionResult(True, f"Launched {Path(exe).name}.")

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
        matches: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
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

    def create_folder(self, path: str) -> ActionResult:
        target = Path(path).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        return ActionResult(True, f"Folder ready: {target}")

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
                return ActionResult(True, f"Turned volume {direction} by {abs(step)}%.")
        if shutil.which("amixer"):
            op = "+" if step >= 0 else "-"
            proc = _run(["amixer", "-D", "pulse", "sset", "Master", f"{abs(step)}%{op}"])
            if proc.returncode == 0:
                direction = "up" if step >= 0 else "down"
                return ActionResult(True, f"Turned volume {direction} by {abs(step)}%.")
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
        if not target or any(ch in target for ch in ";&|`$"):
            return ActionResult(False, f"Invalid host: {host}")
        if not shutil.which("ping"):
            return ActionResult(False, "`ping` is not installed.")
        proc = _run(["ping", "-c", str(max(1, min(5, int(count)))), target], timeout=12)
        output = (proc.stdout or proc.stderr).strip()
        tail = "\n".join(output.splitlines()[-3:]) if output else "No output."
        return ActionResult(proc.returncode == 0, f"Ping {target}:\n{tail}", data=output)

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
