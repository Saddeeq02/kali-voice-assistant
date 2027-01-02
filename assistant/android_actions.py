"""Native Android actions via Termux:API (optimized for Samsung Galaxy A52 5G / One UI)."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

from assistant.actions import ActionResult, KaliActions
from config import Config


# Lists prioritize Samsung One UI packages first, then standard Google/AOSP packages.
ANDROID_APP_PACKAGES: dict[str, list[str]] = {
    "whatsapp": ["com.whatsapp"],
    "whatsapp business": ["com.whatsapp.w4b"],
    "youtube": ["com.google.android.youtube"],
    "chrome": ["com.android.chrome"],
    "browser": ["com.sec.android.app.sbrowser", "com.android.chrome", "org.mozilla.firefox"],
    "samsung internet": ["com.sec.android.app.sbrowser"],
    "firefox": ["org.mozilla.firefox"],
    "settings": ["com.android.settings"],
    "camera": ["com.sec.android.app.camera", "com.android.camera2"],
    "calculator": ["com.sec.android.app.popupcalculator", "com.google.android.calculator"],
    "clock": ["com.sec.android.app.clockpackage", "com.google.android.deskclock"],
    "calendar": ["com.samsung.android.calendar", "com.google.android.calendar"],
    "contacts": ["com.samsung.android.app.contacts", "com.google.android.contacts"],
    "gmail": ["com.google.android.gm"],
    "maps": ["com.google.android.apps.maps"],
    "google maps": ["com.google.android.apps.maps"],
    "spotify": ["com.spotify.music"],
    "telegram": ["org.telegram.messenger"],
    "instagram": ["com.instagram.android"],
    "tiktok": ["com.zhiliaoapp.musically"],
    "facebook": ["com.facebook.katana"],
    "twitter": ["com.twitter.android"],
    "x": ["com.twitter.android"],
    "files": ["com.sec.android.app.myfiles", "com.google.android.apps.nbu.files"],
    "my files": ["com.sec.android.app.myfiles"],
    "file manager": ["com.sec.android.app.myfiles", "com.google.android.apps.nbu.files"],
    "play store": ["com.android.vending"],
    "galaxy store": ["com.sec.android.app.samsungapps"],
    "termux": ["com.termux"],
    "phone": ["com.samsung.android.dialer", "com.google.android.dialer"],
    "messages": ["com.samsung.android.messaging", "com.google.android.apps.messaging"],
    "gallery": ["com.sec.android.gallery3d", "com.google.android.apps.photos"],
    "photos": ["com.sec.android.gallery3d", "com.google.android.apps.photos"],
    "notes": ["com.samsung.android.app.notes"],
    "samsung notes": ["com.samsung.android.app.notes"],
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
    """Smart Android phone actions powered by Termux:API + optional ADB/Shizuku screen control."""

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        self._registry.update({
            "torch": self.torch,
            "vibrate": self.vibrate,
            "notify": self.notify,
            "read_clipboard": self.read_clipboard,
            "open_url": self.open_url,
            "make_call": self.make_call,
            "read_messages": self.read_messages,
            "read_notifications": self.read_notifications,
            "send_sms": self.send_sms,
            "whatsapp_message": self.whatsapp_message,
            "screen_nav": self.screen_nav,
            "read_screen": self.read_screen,
            "tap_screen": self.tap_screen,
            "type_text": self.type_text,
        })

    def _require_tool(self, tool: str) -> str | None:
        if shutil.which(tool):
            return None
        return (
            f"`{tool}` is not installed. Run `pkg install termux-api` "
            "and make sure the Termux:API app is installed from F-Droid."
        )

    def _run_android_shell(self, shell_args: list[str], *, timeout: int = 10) -> tuple[bool, str]:
        """Run a privileged UI command via ADB (Wireless Debugging), rish (Shizuku), or direct input."""
        if shutil.which("adb"):
            # Prefer connected adb device (e.g., wireless debugging on localhost)
            proc = _run(["adb", "shell", *shell_args], timeout=timeout)
            if proc.returncode == 0:
                return True, (proc.stdout or "").strip()
        if shutil.which("rish"):
            proc = _run(["rish", "-c", " ".join(shell_args)], timeout=timeout)
            if proc.returncode == 0:
                return True, (proc.stdout or "").strip()
        if shutil.which(shell_args[0]):
            proc = _run(shell_args, timeout=timeout)
            if proc.returncode == 0:
                return True, (proc.stdout or "").strip()
        return False, (
            "Screen control needs Wireless Debugging (ADB) or Shizuku in Termux. "
            "Enable Developer Options → Wireless Debugging, then run `pkg install android-tools` "
            "and `adb pair` / `adb connect` on localhost."
        )

    def help(self) -> ActionResult:
        lines = [
            "Fox Android commands (Samsung Galaxy A52 5G):",
            "- 'battery status' / 'system status' / 'wifi info'",
            "- 'turn on flashlight' / 'turn off flashlight'",
            "- 'open whatsapp' / 'open camera' / 'open gallery' / 'open messages' / 'open settings'",
            "- 'read messages' / 'read notifications'",
            "- 'send sms to 08012345678 saying Hello' (asks confirmation)",
            "- 'whatsapp 2348012345678 saying Hi' (asks confirmation)",
            "- 'go home' / 'go back' / 'recent apps' / 'open notifications'",
            "- 'scroll down' / 'scroll up' / 'read screen' / 'tap 540 1200' / 'type hello'",
            "- 'volume 50' / 'turn volume up' / 'mute' / 'brightness 80'",
            "- 'call 08012345678' (asks confirmation)",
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

    def read_messages(self, limit: int = 5) -> ActionResult:
        err = self._require_tool("termux-sms-list")
        if err:
            return ActionResult(False, err)
        count = max(1, min(15, int(limit)))
        proc = _run(["termux-sms-list", "-l", str(count)])
        if proc.returncode != 0 or not proc.stdout.strip():
            return ActionResult(False, proc.stderr.strip() or "Could not read SMS messages (grant SMS permission to Termux:API).")
        try:
            msgs = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return ActionResult(True, proc.stdout.strip())
        if not msgs:
            return ActionResult(True, "No SMS messages found.")
        lines = []
        for m in msgs[:count]:
            sender = m.get("number") or "Unknown"
            body = (m.get("body") or "").strip().replace("\n", " ")
            if len(body) > 120:
                body = body[:117] + "..."
            lines.append(f"- {sender}: {body}")
        return ActionResult(True, "Latest messages:\n" + "\n".join(lines))

    def read_notifications(self, limit: int = 8) -> ActionResult:
        err = self._require_tool("termux-notification-list")
        if err:
            return ActionResult(False, err)
        proc = _run(["termux-notification-list"])
        if proc.returncode != 0 or not proc.stdout.strip():
            return ActionResult(
                False,
                proc.stderr.strip()
                or "Could not read notifications. Enable Notification Access for Termux:API in Samsung Settings.",
            )
        try:
            items = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return ActionResult(True, proc.stdout.strip())
        if not items:
            return ActionResult(True, "No active notifications.")
        lines = []
        for n in items[:max(1, min(15, int(limit)))]:
            pkg = (n.get("packageName") or "app").split(".")[-1]
            title = (n.get("title") or "").strip()
            content = (n.get("content") or "").strip().replace("\n", " ")
            if not title and not content:
                continue
            lines.append(f"- [{pkg}] {title}: {content[:100]}")
        return ActionResult(True, "Notifications:\n" + ("\n".join(lines) if lines else "(empty)"))

    def send_sms(self, number: str, message: str) -> ActionResult:
        err = self._require_tool("termux-sms-send")
        if err:
            return ActionResult(False, err)
        clean_num = "".join(ch for ch in number if ch.isdigit() or ch == "+")
        if not clean_num:
            return ActionResult(False, f"Invalid phone number: {number}")
        if not message.strip():
            return ActionResult(False, "Message text cannot be empty.")
        proc = _run(["termux-sms-send", "-n", clean_num, message.strip()])
        if proc.returncode == 0:
            return ActionResult(True, f"SMS sent to {clean_num}.")
        return ActionResult(False, proc.stderr.strip() or f"Failed to send SMS to {clean_num}.")

    def whatsapp_message(self, number: str, message: str) -> ActionResult:
        clean_num = "".join(ch for ch in number if ch.isdigit())
        if not clean_num:
            return ActionResult(False, f"Invalid WhatsApp number: {number}")
        url = f"https://wa.me/{clean_num}?text={quote(message.strip())}"
        res = self.open_url(url)
        if res.ok:
            return ActionResult(True, f"Opened WhatsApp chat for {clean_num} with your reply ready to send.")
        return res

    def screen_nav(self, action: str) -> ActionResult:
        act = action.strip().lower()
        key_map = {
            "home": ["input", "keyevent", "KEYCODE_HOME"],
            "back": ["input", "keyevent", "KEYCODE_BACK"],
            "recents": ["input", "keyevent", "KEYCODE_APP_SWITCH"],
            "notifications": ["cmd", "statusbar", "expand-notifications"],
            "quick_settings": ["cmd", "statusbar", "expand-settings"],
            "sleep_screen": ["input", "keyevent", "KEYCODE_SLEEP"],
            "wake_screen": ["input", "keyevent", "KEYCODE_WAKEUP"],
            "enter": ["input", "keyevent", "KEYCODE_ENTER"],
            "scroll_down": ["input", "swipe", "540", "1700", "540", "650", "250"],
            "scroll_up": ["input", "swipe", "540", "650", "540", "1700", "250"],
            "swipe_left": ["input", "swipe", "900", "1200", "180", "1200", "250"],
            "swipe_right": ["input", "swipe", "180", "1200", "900", "1200", "250"],
        }
        cmd = key_map.get(act)
        if not cmd:
            return ActionResult(False, f"Unknown navigation action: {action}")
        ok, out = self._run_android_shell(cmd)
        if ok:
            return ActionResult(True, f"Navigation: {act.replace('_', ' ')}.")
        return ActionResult(False, out)

    def tap_screen(self, x: int, y: int) -> ActionResult:
        ok, out = self._run_android_shell(["input", "tap", str(int(x)), str(int(y))])
        if ok:
            return ActionResult(True, f"Tapped ({int(x)}, {int(y)}).")
        return ActionResult(False, out)

    def type_text(self, text: str) -> ActionResult:
        safe = text.replace(" ", "%s").replace('"', '\\"')
        ok, out = self._run_android_shell(["input", "text", safe])
        if ok:
            return ActionResult(True, f"Typed: {text}")
        return ActionResult(False, out)

    def read_screen(self) -> ActionResult:
        ok, _ = self._run_android_shell(["uiautomator", "dump", "/sdcard/fox_ui.xml"], timeout=15)
        if not ok:
            # Fallback gracefully to active notifications so user still gets useful screen context
            notif = self.read_notifications()
            if notif.ok:
                return ActionResult(True, "Screen XML unavailable (connect Wireless Debugging). Showing notifications instead:\n" + notif.message)
            return ActionResult(False, _)

        ok_cat, xml_text = self._run_android_shell(["cat", "/sdcard/fox_ui.xml"], timeout=10)
        if not ok_cat or not xml_text.strip().startswith("<"):
            return ActionResult(False, "Could not read dumped UI hierarchy.")

        labels: list[str] = []
        try:
            root = ET.fromstring(xml_text)
            for node in root.iter("node"):
                txt = (node.attrib.get("text") or "").strip()
                desc = (node.attrib.get("content-desc") or "").strip()
                label = txt or desc
                if label and label not in labels:
                    labels.append(label)
                if len(labels) >= 25:
                    break
        except ET.ParseError:
            return ActionResult(False, "Failed to parse UI XML.")

        if not labels:
            return ActionResult(True, "No readable text found on screen.")
        return ActionResult(True, "On screen:\n" + "\n".join(f"- {ln}" for ln in labels))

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

    def _resolve_launcher_component(self, pkg: str) -> str | None:
        """Ask Android PackageManager for the exact MAIN/LAUNCHER component of ``pkg``."""
        if not shutil.which("cmd"):
            return None
        proc = _run(["cmd", "package", "resolve-activity", "--brief", pkg])
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip() and "/" in ln]
        return lines[-1] if lines else None

    def open_app(self, app: str) -> ActionResult:
        key = re.sub(r"^(?:the|my|app)\s+", "", app.strip().lower()).strip()
        key = re.sub(r"\s+app$", "", key).strip()
        packages = ANDROID_APP_PACKAGES.get(key, [])
        known_activities = {
            "com.whatsapp": ["com.whatsapp/com.whatsapp.Main", "com.whatsapp/com.whatsapp.HomeActivity"],
            "com.whatsapp.w4b": ["com.whatsapp.w4b/com.whatsapp.Main"],
        }
        for pkg in packages:
            if shutil.which("am"):
                component = self._resolve_launcher_component(pkg)
                candidates = ([component] if component else []) + known_activities.get(pkg, [])
                for comp in candidates:
                    proc = _run([
                        "am", "start",
                        "-a", "android.intent.action.MAIN",
                        "-c", "android.intent.category.LAUNCHER",
                        "-n", comp,
                    ])
                    if proc.returncode == 0:
                        return ActionResult(True, f"Opened {key}.")
                proc = _run([
                    "am", "start",
                    "-a", "android.intent.action.MAIN",
                    "-c", "android.intent.category.LAUNCHER",
                    "-p", pkg,
                ])
                if proc.returncode == 0:
                    return ActionResult(True, f"Opened {key}.")
            if shutil.which("monkey"):
                proc = _run(["monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"])
                if proc.returncode == 0:
                    return ActionResult(True, f"Opened {key}.")
        if shutil.which("termux-open") and Path(app).expanduser().exists():
            proc = _run(["termux-open", str(Path(app).expanduser())])
            if proc.returncode == 0:
                return ActionResult(True, f"Opened {app}.")
        return ActionResult(
            False,
            f"Could not open '{app}'. Known apps: {', '.join(sorted(list(ANDROID_APP_PACKAGES.keys())[:12]))}...",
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
