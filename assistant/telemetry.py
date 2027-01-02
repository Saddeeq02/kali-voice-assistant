"""System telemetry helper shared by the desktop HUD and mobile web remote."""

from __future__ import annotations

import os
import platform
import shutil
import socket
from pathlib import Path


def read_system_telemetry() -> dict:
    """Gather lightweight live system metrics without external dependencies."""
    info = {
        "cpu_pct": 0.0,
        "load_str": "0.00",
        "ram_pct": 0.0,
        "ram_str": "0.0/0.0 GiB",
        "disk_pct": 0.0,
        "disk_str": "0/0 GiB",
        "bat_str": "AC / N/A",
        "bat_pct": None,
        "ip": "127.0.0.1",
        "host": platform.node() or "kali",
        "kernel": platform.release().split("-")[0],
    }

    try:
        load1, _load5, _load15 = os.getloadavg()
        cpus = os.cpu_count() or 1
        info["load_str"] = f"{load1:.2f}"
        info["cpu_pct"] = round(min(100.0, (load1 / cpus) * 100.0), 1)
    except OSError:
        pass

    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        kv: dict[str, int] = {}
        try:
            for line in meminfo.read_text().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    first = v.strip().split()[0]
                    if first.isdigit():
                        kv[k.strip()] = int(first)
            total = kv.get("MemTotal", 0)
            avail = kv.get("MemAvailable", 0)
            if total > 0:
                used = total - avail
                info["ram_pct"] = round((used / total) * 100.0, 1)
                info["ram_str"] = f"{used / 1048576:.1f}/{total / 1048576:.1f} GiB"
        except OSError:
            pass

    try:
        usage = shutil.disk_usage("/")
        if usage.total > 0:
            info["disk_pct"] = round((usage.used / usage.total) * 100.0, 1)
            info["disk_str"] = f"{usage.used / 1024**3:.0f}/{usage.total / 1024**3:.0f} GiB"
    except OSError:
        pass

    power_dir = Path("/sys/class/power_supply")
    if power_dir.exists():
        for bat in sorted(power_dir.glob("BAT*")):
            cap = bat / "capacity"
            st = bat / "status"
            if cap.exists():
                try:
                    pct = int(cap.read_text().strip())
                    state = st.read_text().strip() if st.exists() else ""
                    short_st = "CHG" if "charg" in state.lower() and "dis" not in state.lower() else "BAT"
                    info["bat_pct"] = pct
                    info["bat_str"] = f"{pct}% ({short_st})"
                except (OSError, ValueError):
                    pass
                break

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.2)
            s.connect(("8.8.8.8", 80))
            info["ip"] = s.getsockname()[0]
    except OSError:
        info["ip"] = "127.0.0.1"

    return info
