"""Native Android actions via Termux:API (runs directly on Android phones)."""

from __future__ import annotations

import datetime as dt
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from assistant.actions import ActionResult, KaliActions
from config import Config


ANDROID_APP_PACKAGES: dict[str, str] = {
    "whatsapp": "com.whatsapp",
    "whatsapp business": "com.whatsapp.w4b",
    "youtube": "com.google.android.youtube",
    "chrome": "com.android.chrome",
    "browser": "com.android.chrome",
    "firefox": "org.mozilla.firefox",
    "settings": "com.android.settings",
    "camera": "com.android.camera2",
    "calculator": "com.google.android.calculator",
    "clock": "com.google.android.deskclock",
    "calendar": "com.google.android.calendar",
    "gmail": "com.google.android.gm",
    "maps": "com.google.android.apps.maps",
    "google maps": "com.google.android.apps.maps",
    "spotify": "com.spotify.music",
    "telegram": "org.telegram.messenger",
    "instagram": "com.instagram.android",
    "tiktok": "com.zhiliaoapp.musically",
    "facebook": "com.facebook.katana",
    "twitter": "com.twitter.android",
    "x": "com.twitter.android",
    "files": "com.google.android.apps.nbu.files",
    "file manager": "com.google.android.apps.nbu.files",
    "play store": "com.android.vending",
    "termux": "com.termux",
    "phone": "com.google.android.dialer",
    "messages": "com.google.android.apps.messaging",
    "gallery": "com.google.android.apps.photos",
    "photos": "com.google.android.apps.photos",
}


def is_termux() -> bool:
    """Return True when running inside the Termux environment on Android."""
    prefix = os.environ.get("PREFIX", "")
    return bool(
        os.environ.get("TERMUX_VERSION")
        or "com.termux" in prefix
        or Path("/data/data/com.termux").exists()
    )


def _run(cmd: list[str], *, timeout: int = 12) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


class AndroidActions(KaliActions):
    """Android phone system actions powered by Termux:API."""

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        self._registry.update({
            "torch": self.torch,
            "vibrate": self.vibrate,
            "notify": self.notify,
            "read_clipboard": self.read_clipboard,
            "open_url": self.open_url,
            "make_call": self.make_call,
        })

    def _require_tool(self, tool: str) -> str | None:
        if shutil.which(tool):
            return None
        return (
            f"`{tool}` is not installed. Run `pkg install termux-api` "
            "and make sure the **Termux:API** companion app is installed (from F-Droid)."
        )

    def help(self) -> ActionResult:
        lines = [
            "Fox Android commands (Termux):",
            "- 'battery status' / 'system status' / 'wifi info'",
            "- 'turn on flashlight' / 'turn off flashlight'",
            "- 'open whatsapp' / 'open youtube' / 'open chrome' / 'open settings' / 'open camera'",
            "- 'volume 50' / 'turn volume up' / 'turn volume down' / 'mute'",
            "- 'brightness 80'",
            "- 'vibrate' / 'read clipboard' / 'notify take a break'",
            "- 'open google.com' / 'search google for kali linux'",
            "- 'call 08012345678' (asks confirmation)",
            "- 'list files' / 'create folder notes' / 'ping 8.8.8.8'",
            "- 'run command ls -la' (asks confirmation)",
        ]
        return ActionResult(True, "\n".join(lines))

    def battery_status(self) -> ActionResult:
        err = self._require_tool("termux-battery-status")
        if err:
            return ActionResult(False, err)
        proc = _run(["termux-battery-status"])
        if proc.returncode != 0 or not proc.stdout.strip():
            return ActionResult(False, proc.stderr.strip() or "Could not read battery status.")
        try:
            data = json.loads(proc.stdout)
            pct = data.get("percentage", "?")
            status = data.get("status", "UNKNOWN")
            temp = data.get("temperature")
            extra = f", {temp:.1f}°C" if isinstance(temp, (int, float)) else ""
            return ActionResult(True, f"Battery: {pct}% ({status}{extra}).")
        except json.JSONDecodeError:
            return ActionResult(True, proc.stdout.strip())

    def network_info(self) -> ActionResult:
        if shutil.which("termux-wifi-connectioninfo"):
            proc = _run(["termux-wifi-connectioninfo"])
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    data = json.loads(proc.stdout)
                    ssid = data.get("ssid") or "Unknown"
                    ip = data.get("ip") or "None"
                    speed = data.get("link_speed_mbps")
                    sp = f" ({speed} Mbps)" if speed else ""
                    return ActionResult(True, f"Wi-Fi: {ssid} | IP: {ip}{sp}")
                except json.JSONDecodeError:
                    pass
        return super().network_info()

    def system_status(self) -> ActionResult:
        parts = [f"Android ({platform.machine()})"]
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
                parts.append(f"RAM: {used / 1048576:.1f}/{total / 1048576:.1f} GiB")

        usage = shutil.disk_usage(Path.home())
        if usage.total:
            parts.append(f"Storage: {usage.used / 1024**3:.1f}/{usage.total / 1024**3:.1f} GiB")

        if shutil.which("termux-battery-status"):
            bat = self.battery_status()
            if bat.ok:
                parts.append(bat.message)
        return ActionResult(True, " | ".join(parts))

    def torch(self, on: bool = True) -> ActionResult:
        err = self._require_tool("termux-torch")
        if err:
            return ActionResult(False, err)
        state = "on" if on else "off"
        proc = _run(["termux-torch", state])
        if proc.returncode == 0:
            return ActionResult(True, f"Flashlight turned {state}.")
        return ActionResult(False, proc.stderr.strip() or f"Failed to turn flashlight {state}.")

    def vibrate(self, duration_ms: int = 250) -> ActionResult:
        err = self._require_tool("termux-vibrate")
        if err:
            return ActionResult(False, err)
        ms = max(50, min(2000, int(duration_ms)))
        proc = _run(["termux-vibrate", "-d", str(ms)])
        if proc.returncode == 0:
            return ActionResult(True, f"Vibrated for {ms} ms.")
        return ActionResult(False, proc.stderr.strip() or "Vibrate failed.")

    def notify(self, message: str, title: str = "Fox") -> ActionResult:
        err = self._require_tool("termux-notification")
        if err:
            return ActionResult(False, err)
        proc = _run(["termux-notification", "--title", title, "--content", message])
        if proc.returncode == 0:
            return ActionResult(True, f"Notification sent: {message}")
        return ActionResult(False, proc.stderr.strip() or "Failed to send notification.")

    def read_clipboard(self) -> ActionResult:
        err = self._require_tool("termux-clipboard-get")
        if err:
            return ActionResult(False, err)
        proc = _run(["termux-clipboard-get"])
        if proc.returncode == 0:
            content = proc.stdout.strip() or "(clipboard is empty)"
            return ActionResult(True, f"Clipboard: {content}")
        return ActionResult(False, proc.stderr.strip() or "Failed to read clipboard.")

    def open_url(self, url: str) -> ActionResult:
        target = url.strip()
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        if shutil.which("termux-open-url"):
            proc = _run(["termux-open-url", target])
            if proc.returncode == 0:
                return ActionResult(True, f"Opened {target}.")
        if shutil.which("am"):
            proc = _run(["am", "start", "-a", "android.intent.action.VIEW", "-d", target])
            if proc.returncode == 0:
                return ActionResult(True, f"Opened {target}.")
        return ActionResult(False, "Neither `termux-open-url` nor `am` is available.")

    def open_app(self, app: str) -> ActionResult:
        key = app.strip().lower()
        pkg = ANDROID_APP_PACKAGES.get(key)
        if pkg and shutil.which("monkey"):
            proc = _run(["monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"])
            if proc.returncode == 0:
                return ActionResult(True, f"Opened {app}.")
        if pkg and shutil.which("am"):
            proc = _run(["am", "start", "--user", "0", "-p", pkg])
            if proc.returncode == 0:
                return ActionResult(True, f"Opened {app}.")
        if shutil.which("termux-open") and Path(app).expanduser().exists():
            proc = _run(["termux-open", str(Path(app).expanduser())])
            if proc.returncode == 0:
                return ActionResult(True, f"Opened {app}.")
        return ActionResult(
            False,
            f"Could not open '{app}'. Known apps: {', '.join(sorted(list(ANDROID_APP_PACKAGES.keys())[:10]))}...",
        )

    def make_call(self, number: str) -> ActionResult:
        err = self._require_tool("termux-telephony-call")
        if err:
            return ActionResult(False, err)
        clean = "".join(ch for ch in number if ch.isdigit() or ch == "+")
        if not clean:
            return ActionResult(False, f"Invalid phone number: {number}")
        proc = _run(["termux-telephony-call", clean])
        if proc.returncode == 0:
            return ActionResult(True, f"Dialing {clean}...")
        return ActionResult(False, proc.stderr.strip() or f"Failed to call {clean}.")

    def set_volume(self, level: int) -> ActionResult:
        err = self._require_tool("termux-volume")
        if err:
            return ActionResult(False, err)
        # Android music stream is typically 0-15
        vol_15 = max(0, min(15, round((max(0, min(100, int(level))) / 100.0) * 15)))
        proc = _run(["termux-volume", "music", str(vol_15)])
        if proc.returncode == 0:
            return ActionResult(True, f"Media volume set to {level}% ({vol_15}/15).")
        return ActionResult(False, proc.stderr.strip() or "Failed to set volume.")

    def adjust_volume(self, delta: int) -> ActionResult:
        err = self._require_tool("termux-volume")
        if err:
            return ActionResult(False, err)
        proc = _run(["termux-volume"])
        current = 8
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                streams = json.loads(proc.stdout)
                for s in streams:
                    if s.get("stream") == "music":
                        current = int(s.get("volume", current))
                        break
            except (json.JSONDecodeError, ValueError):
                pass
        step = max(1, round(abs(int(delta)) / 100.0 * 15))
        new_vol = max(0, min(15, current + step if delta >= 0 else current - step))
        res = _run(["termux-volume", "music", str(new_vol)])
        if res.returncode == 0:
            direction = "up" if delta >= 0 else "down"
            return ActionResult(True, f"Turned media volume {direction} to {new_vol}/15.")
        return ActionResult(False, res.stderr.strip() or "Failed to adjust volume.")

    def mute_volume(self, mute: bool = True) -> ActionResult:
        return self.set_volume(0 if mute else 50)

    def set_brightness(self, level: int) -> ActionResult:
        err = self._require_tool("termux-brightness")
        if err:
            return ActionResult(False, err)
        val = max(0, min(255, round((max(0, min(100, int(level))) / 100.0) * 255)))
        proc = _run(["termux-brightness", str(val)])
        if proc.returncode == 0:
            return ActionResult(True, f"Brightness set to {level}%.")
        return ActionResult(False, proc.stderr.strip() or "Failed to set brightness.")
