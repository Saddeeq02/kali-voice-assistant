"""Tactical cyber/HUD desktop GUI for the Fox (Kali Linux) Voice Assistant."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import platform
import random
import shutil
import socket
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import scrolledtext, ttk

from assistant.core import VoiceAssistant, spoken_summary
from assistant.mobile import MobileRemoteServer
from assistant.voice import (
    STOP_INTERRUPT_WORDS,
    WakeWordListener,
    classify_interrupt_utterance,
    list_available_voices,
    list_microphones,
)
from config import Config


# Tactical obsidian & cyber-cyan palette
BG = "#080c12"
PANEL = "#0e1520"
PANEL_ALT = "#131c29"
INPUT_BG = "#0b111a"
BORDER = "#1e2d40"
BORDER_GLOW = "#00d4ff"

TEXT = "#e6eef6"
MUTED = "#7b90a6"
DIM = "#4d6175"

CYAN = "#00d4ff"
CYAN_DIM = "#0c4257"
EMERALD = "#00e676"
EMERALD_DIM = "#0f3d28"
AMBER = "#ffb300"
CRIMSON = "#ff4d5a"
CRIMSON_DIM = "#47181f"
VIOLET = "#b388ff"


def _read_system_telemetry() -> dict:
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
        "ip": "offline",
        "host": platform.node() or "kali",
        "kernel": platform.release().split("-")[0],
    }

    try:
        load1, _load5, _load15 = os.getloadavg()
        cpus = os.cpu_count() or 1
        info["load_str"] = f"{load1:.2f}"
        info["cpu_pct"] = min(100.0, (load1 / cpus) * 100.0)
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
                info["ram_pct"] = (used / total) * 100.0
                info["ram_str"] = f"{used / 1048576:.1f}/{total / 1048576:.1f} GiB"
        except OSError:
            pass

    try:
        usage = shutil.disk_usage("/")
        if usage.total > 0:
            info["disk_pct"] = (usage.used / usage.total) * 100.0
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


class TacticalGauge(tk.Frame):
    """Compact horizontal telemetry meter with label, percentage, and bar."""

    def __init__(self, master, title: str, color: str = CYAN) -> None:
        super().__init__(master, bg=PANEL)
        self.color = color
        top = tk.Frame(self, bg=PANEL)
        top.pack(fill="x")
        tk.Label(top, text=title, fg=MUTED, bg=PANEL, font=("DejaVu Sans Mono", 8, "bold")).pack(side="left")
        self.val_lbl = tk.Label(top, text="--", fg=TEXT, bg=PANEL, font=("DejaVu Sans Mono", 8))
        self.val_lbl.pack(side="right")

        self.canvas = tk.Canvas(self, height=7, bg=INPUT_BG, highlightthickness=1, highlightbackground=BORDER)
        self.canvas.pack(fill="x", pady=(2, 0))
        self._bar = self.canvas.create_rectangle(0, 0, 0, 9, fill=color, outline="")

    def update_value(self, pct: float, label_text: str) -> None:
        self.val_lbl.configure(text=label_text)
        w = max(1, self.canvas.winfo_width())
        fill_w = int((max(0.0, min(100.0, pct)) / 100.0) * w)
        bar_color = self.color
        if pct >= 85:
            bar_color = CRIMSON
        elif pct >= 68:
            bar_color = AMBER
        self.canvas.coords(self._bar, 0, 0, fill_w, 9)
        self.canvas.itemconfig(self._bar, fill=bar_color)


class KaliAssistantGUI:
    """3-column cyber command-center UI for Fox Voice Assistant."""

    def __init__(self, assistant: VoiceAssistant) -> None:
        self.assistant = assistant
        self.config: Config = assistant.config

        self.root = tk.Tk()
        self.root.title(f"{self.config.assistant_name.upper()} // COMMAND DECK")
        self.root.geometry("1160x760")
        self.root.minsize(960, 660)
        self.root.configure(bg=BG)

        self.history: list[str] = []
        self.history_idx: int = -1
        self.cmd_count = 0
        self.active_tab = "console"
        self.visual_mode = "idle"  # idle | wake | listen | process | error | off
        self._phase = 0.0
        self._alive = True
        self._assistant_active = True
        self._last_ptt_barge: str | None = None
        self._pending_confirms: list[threading.Event] = []

        self.wake_listener = WakeWordListener(
            self.assistant.voice,
            on_command=self._on_voice_command,
            on_status=self._set_status_threadsafe,
            on_wake=self._on_wake_detected,
            on_transcript=self._on_transcript,
        )
        self.assistant.actions.set_notify_callback(self._on_timer_notify)
        self.remote_server = MobileRemoteServer(
            self.assistant,
            on_event=lambda ev: self._alive and self.root.after(0, lambda e=ev: self._append_event(e)),
        )

        self._mic_map: dict[str, int | None] = {"System Default": None}
        self._build_styles()
        self._build_layout()
        self.root.bind("<Control-space>", lambda _e: self._push_to_talk_async())
        self.root.bind("<Escape>", lambda _e: self._stop_speaking())
        self.root.bind("<Control-l>", lambda _e: self._clear_active_tab())
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._append_console("SYSTEM", "Command deck initialized. Offline engine armed.", "system")
        self._append_console(
            self.config.assistant_name.upper(),
            f"Say '{self.config.wake_word}' after starting wake mode, click PTT, or type below.",
            "assistant",
        )
        if not self.assistant.voice.has_microphone_stack():
            self._append_console(
                "WARN",
                "Voice libraries missing (SpeechRecognition / PyAudio). Run `./install_kali.sh` on Kali for mic input.",
                "warn",
            )

        self._sync_settings(save=False)
        ok_llm, llm_msg = self.config.llm_status()
        if not ok_llm:
            self._append_console("WARN", llm_msg, "warn")
        self._tick_clock()
        self._tick_telemetry()
        self._tick_visualizer()

    # ── Styling & Layout ────────────────────────────────────────────────────

    def _build_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Dark.TCombobox",
            fieldbackground=INPUT_BG,
            background=PANEL_ALT,
            foreground=TEXT,
            bordercolor=BORDER,
            arrowcolor=CYAN,
            selectbackground=CYAN_DIM,
            selectforeground=TEXT,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", INPUT_BG)],
            foreground=[("readonly", TEXT)],
        )

    def _panel(self, parent, **pack_kw) -> tk.Frame:
        frame = tk.Frame(parent, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
        frame.pack(**pack_kw)
        return frame

    def _section_header(self, parent, title: str, accent: str = CYAN) -> None:
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", padx=10, pady=(10, 6))
        tk.Frame(row, bg=accent, width=3, height=12).pack(side="left", padx=(0, 6))
        tk.Label(row, text=title, fg=CYAN if accent == CYAN else TEXT, bg=PANEL, font=("DejaVu Sans Mono", 8, "bold")).pack(side="left")

    def _draw_fox_emblem(self, canvas: tk.Canvas) -> None:
        # Geometric cyber fox icon
        canvas.create_polygon(8, 6, 17, 17, 11, 22, fill=CYAN_DIM, outline=CYAN, width=1.5)
        canvas.create_polygon(36, 6, 27, 17, 33, 22, fill=CYAN_DIM, outline=CYAN, width=1.5)
        canvas.create_polygon(11, 22, 22, 14, 33, 22, 22, 38, fill="#102536", outline=CYAN, width=1.8)
        canvas.create_oval(16, 22, 19, 25, fill=EMERALD, outline="")
        canvas.create_oval(25, 22, 28, 25, fill=EMERALD, outline="")
        canvas.create_polygon(20, 32, 24, 32, 22, 36, fill=TEXT, outline="")

    def _build_layout(self) -> None:
        # ── Top Header HUD Bar ──
        header = tk.Frame(self.root, bg=PANEL, height=64, highlightthickness=1, highlightbackground=BORDER)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        left_h = tk.Frame(header, bg=PANEL)
        left_h.pack(side="left", padx=14, pady=8)
        logo = tk.Canvas(left_h, width=44, height=44, bg=PANEL, highlightthickness=0)
        logo.pack(side="left", padx=(0, 10))
        self._draw_fox_emblem(logo)

        title_box = tk.Frame(left_h, bg=PANEL)
        title_box.pack(side="left")
        tk.Label(
            title_box,
            text=f"{self.config.assistant_name.upper()} // COMMAND DECK",
            fg=TEXT,
            bg=PANEL,
            font=("DejaVu Sans Mono", 14, "bold"),
        ).pack(anchor="w")
        self.subtitle_lbl = tk.Label(
            title_box,
            text="KALI LINUX  ·  NEURAL VOICE ENGINE  ·  v0.2",
            fg=MUTED,
            bg=PANEL,
            font=("DejaVu Sans Mono", 8),
        )
        self.subtitle_lbl.pack(anchor="w")

        # Center status pill + mode badges
        mid_h = tk.Frame(header, bg=PANEL)
        mid_h.pack(side="left", expand=True)

        self.mode_badge = tk.Label(
            mid_h,
            text="OFFLINE CORE",
            fg=EMERALD,
            bg=EMERALD_DIM,
            font=("DejaVu Sans Mono", 8, "bold"),
            padx=8,
            pady=3,
        )
        self.mode_badge.pack(side="left", padx=4)

        self.wake_badge = tk.Label(
            mid_h,
            text=f"WAKE: {self.config.wake_word.upper()}",
            fg=CYAN,
            bg=CYAN_DIM,
            font=("DejaVu Sans Mono", 8, "bold"),
            padx=8,
            pady=3,
        )
        self.wake_badge.pack(side="left", padx=4)

        self.stt_badge = tk.Label(
            mid_h,
            text=f"STT: {self.config.stt_backend.upper()}",
            fg=TEXT,
            bg=PANEL_ALT,
            font=("DejaVu Sans Mono", 8, "bold"),
            padx=8,
            pady=3,
        )
        self.stt_badge.pack(side="left", padx=4)

        # Right status & live clock
        right_h = tk.Frame(header, bg=PANEL)
        right_h.pack(side="right", padx=(6, 12))

        pill = tk.Frame(right_h, bg=INPUT_BG, highlightthickness=1, highlightbackground=BORDER, padx=8, pady=4)
        pill.pack(side="left", padx=(0, 8))
        self.status_dot = tk.Canvas(pill, width=10, height=10, bg=INPUT_BG, highlightthickness=0)
        self.status_dot.pack(side="left", padx=(0, 5))
        self._dot_id = self.status_dot.create_oval(1, 1, 9, 9, fill=EMERALD, outline="")
        self.status_var = tk.StringVar(value="STANDBY")
        tk.Label(pill, textvariable=self.status_var, fg=TEXT, bg=INPUT_BG, font=("DejaVu Sans Mono", 8, "bold")).pack(side="left")

        self.clock_lbl = tk.Label(right_h, text="00:00:00", fg=CYAN, bg=PANEL, font=("DejaVu Sans Mono", 10, "bold"))
        self.clock_lbl.pack(side="left")

        # Thin accent hairline under header
        tk.Frame(self.root, bg=CYAN, height=1).pack(fill="x")

        # ── Body: 3-Column Command Center ──
        body = tk.Frame(self.root, bg=BG, padx=10, pady=10)
        body.pack(fill="both", expand=True)

        # LEFT COLUMN: Visualizer + Live Telemetry + Quick Ops
        left_col = tk.Frame(body, bg=BG, width=240)
        left_col.pack(side="left", fill="y", padx=(0, 10))
        left_col.pack_propagate(False)

        vis_panel = self._panel(left_col, fill="x", pady=(0, 8))
        self._section_header(vis_panel, "AUDIO SIGNAL")
        self.vis_canvas = tk.Canvas(vis_panel, height=74, bg=INPUT_BG, highlightthickness=1, highlightbackground=BORDER)
        self.vis_canvas.pack(fill="x", padx=10, pady=(0, 6))
        self.vis_bars = []
        num_bars = 24
        for i in range(num_bars):
            x0 = 8 + i * 8.6
            bar = self.vis_canvas.create_rectangle(x0, 35, x0 + 5, 39, fill=CYAN_DIM, outline="")
            self.vis_bars.append(bar)
        self.vis_caption = tk.Label(
            vis_panel,
            text="CHANNEL IDLE · 16kHz MONO",
            fg=DIM,
            bg=PANEL,
            font=("DejaVu Sans Mono", 7, "bold"),
        )
        self.vis_caption.pack(anchor="w", padx=10, pady=(0, 8))

        tel_panel = self._panel(left_col, fill="x", pady=(0, 8))
        self._section_header(tel_panel, "SYSTEM TELEMETRY")
        gauges = tk.Frame(tel_panel, bg=PANEL, padx=10)
        gauges.pack(fill="x", pady=(0, 8))
        self.cpu_gauge = TacticalGauge(gauges, "CPU LOAD", CYAN)
        self.cpu_gauge.pack(fill="x", pady=4)
        self.ram_gauge = TacticalGauge(gauges, "MEMORY", VIOLET)
        self.ram_gauge.pack(fill="x", pady=4)
        self.disk_gauge = TacticalGauge(gauges, "DISK /", EMERALD)
        self.disk_gauge.pack(fill="x", pady=4)

        net_box = tk.Frame(tel_panel, bg=INPUT_BG, highlightthickness=1, highlightbackground=BORDER, padx=8, pady=6)
        net_box.pack(fill="x", padx=10, pady=(2, 10))
        self.host_lbl = tk.Label(net_box, text="HOST: --", fg=TEXT, bg=INPUT_BG, font=("DejaVu Sans Mono", 8), anchor="w")
        self.host_lbl.pack(fill="x")
        self.ip_lbl = tk.Label(net_box, text="IP:   --", fg=CYAN, bg=INPUT_BG, font=("DejaVu Sans Mono", 8), anchor="w")
        self.ip_lbl.pack(fill="x")
        self.bat_lbl = tk.Label(net_box, text="PWR:  --", fg=EMERALD, bg=INPUT_BG, font=("DejaVu Sans Mono", 8), anchor="w")
        self.bat_lbl.pack(fill="x")

        ops_panel = self._panel(left_col, fill="both", expand=True)
        self._section_header(ops_panel, "QUICK OPS")
        grid = tk.Frame(ops_panel, bg=PANEL, padx=8, pady=2)
        grid.pack(fill="both", expand=True)
        quick_ops = [
            ("STATUS", "system status"),
            ("NET INFO", "network info"),
            ("TERMINAL", "open terminal"),
            ("FIREFOX", "open firefox"),
            ("WIRESHARK", "open wireshark"),
            ("BURP", "open burp"),
            ("VOL +", "turn volume up"),
            ("VOL -", "turn volume down"),
            ("MUTE", "mute"),
            ("SCREENSHOT", "take a screenshot"),
            ("LOCK", "lock screen"),
            ("HELP", "help"),
        ]
        for idx, (label, cmd) in enumerate(quick_ops):
            r, c = divmod(idx, 2)
            btn = tk.Button(
                grid,
                text=label,
                command=lambda command=cmd: self._submit_command(command),
                bg=PANEL_ALT,
                fg=TEXT,
                activebackground=CYAN_DIM,
                activeforeground=CYAN,
                relief="flat",
                bd=0,
                highlightthickness=1,
                highlightbackground=BORDER,
                font=("DejaVu Sans Mono", 8, "bold"),
                pady=6,
                cursor="hand2",
            )
            btn.grid(row=r, column=c, sticky="nsew", padx=3, pady=3)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        # RIGHT COLUMN: Engine Control & Session Inspector
        right_col = tk.Frame(body, bg=BG, width=228)
        right_col.pack(side="right", fill="y", padx=(10, 0))
        right_col.pack_propagate(False)

        eng_panel = self._panel(right_col, fill="x", pady=(0, 8))
        self._section_header(eng_panel, "ENGINE CONFIG")
        form = tk.Frame(eng_panel, bg=PANEL, padx=10)
        form.pack(fill="x", pady=(0, 10))

        def _field_lbl(txt: str) -> None:
            tk.Label(form, text=txt, fg=MUTED, bg=PANEL, font=("DejaVu Sans Mono", 7, "bold"), anchor="w").pack(
                fill="x", pady=(3, 1)
            )

        _field_lbl("WAKE PHRASE")
        self.wake_var = tk.StringVar(value=self.config.wake_word)
        wake_entry = tk.Entry(
            form,
            textvariable=self.wake_var,
            bg=INPUT_BG,
            fg=CYAN,
            insertbackground=CYAN,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("DejaVu Sans Mono", 9, "bold"),
        )
        wake_entry.pack(fill="x", ipady=4)
        wake_entry.bind("<FocusOut>", lambda _e: self._sync_settings())
        wake_entry.bind("<Return>", lambda _e: self._sync_settings())

        _field_lbl("STT BACKEND")
        self.stt_var = tk.StringVar(value=self.config.stt_backend)
        stt_box = ttk.Combobox(
            form,
            textvariable=self.stt_var,
            values=["google", "faster-whisper", "auto", "none"],
            state="readonly",
            style="Dark.TCombobox",
            font=("DejaVu Sans Mono", 8),
        )
        stt_box.pack(fill="x")
        stt_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        _field_lbl("LANGUAGE / ACCENT")
        self.lang_var = tk.StringVar(value=self.config.language if self.config.language != "en" else "en-US")
        lang_box = ttk.Combobox(
            form,
            textvariable=self.lang_var,
            values=["en-US", "en-GB", "en-NG", "en-IN", "en-AU"],
            state="readonly",
            style="Dark.TCombobox",
            font=("DejaVu Sans Mono", 8),
        )
        lang_box.pack(fill="x")
        lang_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        _field_lbl("WHISPER MODEL")
        self.model_var = tk.StringVar(value=self.config.whisper_model)
        model_box = ttk.Combobox(
            form,
            textvariable=self.model_var,
            values=["tiny", "base", "small"],
            state="readonly",
            style="Dark.TCombobox",
            font=("DejaVu Sans Mono", 8),
        )
        model_box.pack(fill="x")
        model_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        _field_lbl("MICROPHONE INPUT")
        mic_choices = ["System Default"]
        for idx, name in list_microphones()[:12]:
            short = f"[{idx}] {name[:24]}"
            self._mic_map[short] = idx
            mic_choices.append(short)
        self.mic_var = tk.StringVar(value="System Default")
        if self.config.mic_index is not None:
            for k, v in self._mic_map.items():
                if v == self.config.mic_index:
                    self.mic_var.set(k)
                    break
        mic_box = ttk.Combobox(
            form,
            textvariable=self.mic_var,
            values=mic_choices,
            state="readonly",
            style="Dark.TCombobox",
            font=("DejaVu Sans Mono", 8),
        )
        mic_box.pack(fill="x")
        mic_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        _field_lbl("COMMAND BRAIN (LLM)")
        self.llm_var = tk.StringVar(value=self.config.llm_backend)
        llm_box = ttk.Combobox(
            form,
            textvariable=self.llm_var,
            values=["offline", "ollama", "gemini"],
            state="readonly",
            style="Dark.TCombobox",
            font=("DejaVu Sans Mono", 8),
        )
        llm_box.pack(fill="x")
        llm_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        self.tts_var = tk.BooleanVar(value=self.config.tts_enabled)
        tk.Checkbutton(
            form,
            text="VOICE OUTPUT (TTS)",
            variable=self.tts_var,
            command=self._sync_settings,
            fg=TEXT,
            bg=PANEL,
            activebackground=PANEL,
            activeforeground=CYAN,
            selectcolor=INPUT_BG,
            font=("DejaVu Sans Mono", 8, "bold"),
        ).pack(anchor="w", pady=(8, 1))

        self.full_access_var = tk.BooleanVar(value=self.config.auto_confirm)
        tk.Checkbutton(
            form,
            text="FULL PC ACCESS",
            variable=self.full_access_var,
            command=self._sync_settings,
            fg=EMERALD,
            bg=PANEL,
            activebackground=PANEL,
            activeforeground=EMERALD,
            selectcolor=INPUT_BG,
            font=("DejaVu Sans Mono", 8, "bold"),
        ).pack(anchor="w", pady=(1, 2))

        _field_lbl("VOICE ENGINE")
        self.tts_engine_var = tk.StringVar(value=self.config.tts_engine)
        tts_eng_box = ttk.Combobox(
            form,
            textvariable=self.tts_engine_var,
            values=["auto", "piper", "edge-tts", "espeak-ng"],
            state="readonly",
            style="Dark.TCombobox",
            font=("DejaVu Sans Mono", 8),
        )
        tts_eng_box.pack(fill="x")
        tts_eng_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        _field_lbl("VOICE MODEL")
        voice_choices = list_available_voices() or ["en_GB-alan-medium"]
        self.tts_voice_var = tk.StringVar(value=self.config.tts_voice)
        tts_voice_box = ttk.Combobox(
            form,
            textvariable=self.tts_voice_var,
            values=voice_choices,
            state="readonly",
            style="Dark.TCombobox",
            font=("DejaVu Sans Mono", 8),
        )
        tts_voice_box.pack(fill="x")
        tts_voice_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        spd_row = tk.Frame(form, bg=PANEL)
        spd_row.pack(fill="x", pady=(6, 0))
        tk.Label(spd_row, text="SPEED", fg=MUTED, bg=PANEL, font=("DejaVu Sans Mono", 7, "bold")).pack(side="left")
        self.speed_lbl = tk.Label(spd_row, text=f"{self.config.tts_speed:.2f}×", fg=CYAN, bg=PANEL, font=("DejaVu Sans Mono", 7, "bold"))
        self.speed_lbl.pack(side="right")
        self.tts_speed_var = tk.DoubleVar(value=float(self.config.tts_speed))
        tk.Scale(
            form,
            from_=0.7,
            to=1.8,
            resolution=0.05,
            orient="horizontal",
            variable=self.tts_speed_var,
            command=lambda _v: (self.speed_lbl.configure(text=f"{self.tts_speed_var.get():.2f}×"), self._sync_settings()),
            showvalue=False,
            bg=PANEL,
            troughcolor=INPUT_BG,
            activebackground=CYAN,
            highlightthickness=0,
            bd=0,
        ).pack(fill="x")

        vol_row = tk.Frame(form, bg=PANEL)
        vol_row.pack(fill="x", pady=(4, 0))
        tk.Label(vol_row, text="VOICE VOL", fg=MUTED, bg=PANEL, font=("DejaVu Sans Mono", 7, "bold")).pack(side="left")
        self.vol_lbl = tk.Label(vol_row, text=f"{int(self.config.tts_volume)}%", fg=CYAN, bg=PANEL, font=("DejaVu Sans Mono", 7, "bold"))
        self.vol_lbl.pack(side="right")
        self.tts_vol_var = tk.IntVar(value=int(self.config.tts_volume))
        tk.Scale(
            form,
            from_=30,
            to=100,
            resolution=5,
            orient="horizontal",
            variable=self.tts_vol_var,
            command=lambda _v: (self.vol_lbl.configure(text=f"{int(self.tts_vol_var.get())}%"), self._sync_settings()),
            showvalue=False,
            bg=PANEL,
            troughcolor=INPUT_BG,
            activebackground=CYAN,
            highlightthickness=0,
            bd=0,
        ).pack(fill="x")

        # Session Metrics Panel
        met_panel = self._panel(right_col, fill="both", expand=True)
        self._section_header(met_panel, "SESSION INSPECTOR")
        mbody = tk.Frame(met_panel, bg=PANEL, padx=10)
        mbody.pack(fill="both", expand=True)

        self.stat_cmds = self._kv_row(mbody, "COMMANDS", "0", CYAN)
        self.stat_last = self._kv_row(mbody, "LAST ACTION", "none", TEXT)
        self.stat_ms = self._kv_row(mbody, "LATENCY", "-- ms", EMERALD)
        self.stat_risk = self._kv_row(mbody, "RISK TIER", "LOW", EMERALD)

        btn_stack = tk.Frame(met_panel, bg=PANEL, padx=10, pady=10)
        btn_stack.pack(side="bottom", fill="x")
        self.remote_btn = tk.Button(
            btn_stack,
            text="START PHONE REMOTE",
            command=self._toggle_remote,
            bg=CYAN_DIM,
            fg=CYAN,
            activebackground=CYAN,
            activeforeground="#05131c",
            relief="flat",
            highlightthickness=1,
            highlightbackground=CYAN,
            font=("DejaVu Sans Mono", 8, "bold"),
            pady=6,
            cursor="hand2",
        )
        self.remote_btn.pack(fill="x", pady=(0, 5))
        tk.Button(
            btn_stack,
            text="PRELOAD OFFLINE MODEL",
            command=self._preload_model_async,
            bg=EMERALD_DIM,
            fg=EMERALD,
            activebackground="#17593a",
            activeforeground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground="#1e5c40",
            font=("DejaVu Sans Mono", 8, "bold"),
            pady=6,
            cursor="hand2",
        ).pack(fill="x", pady=(0, 5))
        tk.Button(
            btn_stack,
            text="TEST VOICE OUTPUT",
            command=self._test_tts,
            bg=PANEL_ALT,
            fg=TEXT,
            activebackground=CYAN_DIM,
            activeforeground=CYAN,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("DejaVu Sans Mono", 8, "bold"),
            pady=6,
            cursor="hand2",
        ).pack(fill="x")

        # CENTER COLUMN: Console / Events Tabbed Deck + Command Input
        center = tk.Frame(body, bg=BG)
        center.pack(side="left", fill="both", expand=True)

        deck = self._panel(center, fill="both", expand=True)

        # Tab Header
        tab_bar = tk.Frame(deck, bg=PANEL_ALT, height=34)
        tab_bar.pack(fill="x")
        tab_bar.pack_propagate(False)

        self.tab_console_btn = tk.Button(
            tab_bar,
            text="  CONSOLE  ",
            command=lambda: self._switch_tab("console"),
            bg=PANEL,
            fg=CYAN,
            relief="flat",
            font=("DejaVu Sans Mono", 8, "bold"),
            cursor="hand2",
        )
        self.tab_console_btn.pack(side="left", fill="y")
        self.tab_events_btn = tk.Button(
            tab_bar,
            text="  EVENTS / TELEMETRY  ",
            command=lambda: self._switch_tab("events"),
            bg=PANEL_ALT,
            fg=MUTED,
            relief="flat",
            font=("DejaVu Sans Mono", 8, "bold"),
            cursor="hand2",
        )
        self.tab_events_btn.pack(side="left", fill="y")
        tk.Button(
            tab_bar,
            text="SAVE LOG",
            command=self._save_active_tab_log,
            bg=PANEL_ALT,
            fg=CYAN,
            activeforeground=TEXT,
            relief="flat",
            font=("DejaVu Sans Mono", 8, "bold"),
            padx=10,
            cursor="hand2",
        ).pack(side="right", fill="y")
        tk.Button(
            tab_bar,
            text="CLEAR",
            command=self._clear_active_tab,
            bg=PANEL_ALT,
            fg=MUTED,
            activeforeground=TEXT,
            relief="flat",
            font=("DejaVu Sans Mono", 8, "bold"),
            padx=12,
            cursor="hand2",
        ).pack(side="right", fill="y")

        # Console view
        self.console_wrap = tk.Frame(deck, bg=INPUT_BG)
        self.console_wrap.pack(fill="both", expand=True)
        self.console = scrolledtext.ScrolledText(
            self.console_wrap,
            wrap="word",
            bg=INPUT_BG,
            fg=TEXT,
            insertbackground=CYAN,
            font=("DejaVu Sans Mono", 9),
            relief="flat",
            padx=14,
            pady=10,
            state="disabled",
            borderwidth=0,
        )
        self.console.pack(fill="both", expand=True)
        self.console.tag_configure("time", foreground=DIM, font=("DejaVu Sans Mono", 8))
        self.console.tag_configure("user", foreground=CYAN, font=("DejaVu Sans Mono", 9, "bold"))
        self.console.tag_configure("voice", foreground=VIOLET, font=("DejaVu Sans Mono", 9, "bold"))
        self.console.tag_configure("assistant", foreground=TEXT, font=("DejaVu Sans Mono", 9, "bold"))
        self.console.tag_configure("body", foreground="#cfdbe8", font=("DejaVu Sans Mono", 9))
        self.console.tag_configure("system", foreground=EMERALD, font=("DejaVu Sans Mono", 9, "bold"))
        self.console.tag_configure("heard", foreground=MUTED, font=("DejaVu Sans Mono", 8, "italic"))
        self.console.tag_configure("warn", foreground=AMBER, font=("DejaVu Sans Mono", 9))
        self.console.tag_configure("error", foreground=CRIMSON, font=("DejaVu Sans Mono", 9))

        # Events / audit telemetry view
        self.events_wrap = tk.Frame(deck, bg=INPUT_BG)
        self.events_log = scrolledtext.ScrolledText(
            self.events_wrap,
            wrap="none",
            bg=INPUT_BG,
            fg=TEXT,
            font=("DejaVu Sans Mono", 8),
            relief="flat",
            padx=14,
            pady=10,
            state="disabled",
            borderwidth=0,
        )
        self.events_log.pack(fill="both", expand=True)
        self.events_log.tag_configure("hdr", foreground=CYAN, font=("DejaVu Sans Mono", 8, "bold"))
        self.events_log.tag_configure("ok", foreground=EMERALD)
        self.events_log.tag_configure("err", foreground=CRIMSON)
        self.events_log.tag_configure("warn", foreground=AMBER)
        self.events_log.tag_configure("dim", foreground=DIM)

        self.events_log.configure(state="normal")
        self.events_log.insert("end", "TIME      RISK    STATUS     LATENCY   ACTION & ARGS\n", "hdr")
        self.events_log.insert("end", "--------  ------  ---------  --------  ------------------------------------\n", "dim")
        self.events_log.configure(state="disabled")

        # Bottom command deck bar
        controls = tk.Frame(center, bg=BG, pady=8)
        controls.pack(fill="x")

        self.wake_btn = tk.Button(
            controls,
            text="◉  START WAKE WORD",
            command=self._toggle_wake_word,
            bg=PANEL_ALT,
            fg=TEXT,
            activebackground=CYAN_DIM,
            activeforeground=CYAN,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            padx=14,
            pady=7,
            font=("DejaVu Sans Mono", 9, "bold"),
            cursor="hand2",
        )
        self.wake_btn.pack(side="left", padx=(0, 8))

        self.ptt_btn = tk.Button(
            controls,
            text="▸  PUSH TO TALK",
            command=self._push_to_talk_async,
            bg=CYAN,
            fg="#05131c",
            activebackground="#00b0d6",
            activeforeground="#05131c",
            relief="flat",
            padx=16,
            pady=7,
            font=("DejaVu Sans Mono", 9, "bold"),
            cursor="hand2",
        )
        self.ptt_btn.pack(side="left", padx=(0, 8))

        self.power_btn = tk.Button(
            controls,
            text="⏻  DEACTIVATE",
            command=self._toggle_assistant_active,
            bg=CRIMSON_DIM,
            fg=CRIMSON,
            activebackground="#5e212a",
            activeforeground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=CRIMSON,
            padx=14,
            pady=7,
            font=("DejaVu Sans Mono", 9, "bold"),
            cursor="hand2",
        )
        self.power_btn.pack(side="left", padx=(0, 8))

        self.hint_lbl = tk.Label(
            controls,
            text="Ctrl+Space PTT  ·  Esc silence  ·  ↑/↓ history  ·  Ctrl+L clear",
            fg=DIM,
            bg=BG,
            font=("DejaVu Sans Mono", 8),
        )
        self.hint_lbl.pack(side="right")

        # Live on-screen transcription strip
        transcript_bar = tk.Frame(center, bg=PANEL, highlightthickness=1, highlightbackground=BORDER, padx=10, pady=5)
        transcript_bar.pack(fill="x", pady=(0, 6))
        tk.Label(
            transcript_bar,
            text="HEARD ▸",
            fg=VIOLET,
            bg=PANEL,
            font=("DejaVu Sans Mono", 8, "bold"),
        ).pack(side="left", padx=(0, 8))
        self.transcript_var = tk.StringVar(value="Waiting for speech...")
        tk.Label(
            transcript_bar,
            textvariable=self.transcript_var,
            fg=TEXT,
            bg=PANEL,
            font=("DejaVu Sans Mono", 9),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        # Prompt Input Box
        prompt_frame = tk.Frame(center, bg=INPUT_BG, highlightthickness=1, highlightbackground=BORDER_GLOW)
        prompt_frame.pack(fill="x")
        tk.Label(
            prompt_frame,
            text=f"{self.config.assistant_name.lower()}@kali ❯",
            fg=CYAN,
            bg=INPUT_BG,
            font=("DejaVu Sans Mono", 10, "bold"),
            padx=10,
        ).pack(side="left")

        self.input_var = tk.StringVar()
        self.entry = tk.Entry(
            prompt_frame,
            textvariable=self.input_var,
            bg=INPUT_BG,
            fg=TEXT,
            insertbackground=CYAN,
            relief="flat",
            font=("DejaVu Sans Mono", 10),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=10)
        self.entry.bind("<Return>", lambda _e: self._on_send_clicked())
        self.entry.bind("<Up>", self._history_up)
        self.entry.bind("<Down>", self._history_down)
        self.entry.focus_set()

        self.exec_btn = tk.Button(
            prompt_frame,
            text="EXEC",
            command=self._on_send_clicked,
            bg=CYAN_DIM,
            fg=CYAN,
            activebackground=CYAN,
            activeforeground="#05131c",
            relief="flat",
            padx=16,
            pady=8,
            font=("DejaVu Sans Mono", 9, "bold"),
            cursor="hand2",
        )
        self.exec_btn.pack(side="right", padx=4, pady=4)

    def _kv_row(self, parent, key: str, value: str, color: str) -> tk.Label:
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=3)
        tk.Label(row, text=key, fg=MUTED, bg=PANEL, font=("DejaVu Sans Mono", 8)).pack(side="left")
        lbl = tk.Label(row, text=value, fg=color, bg=PANEL, font=("DejaVu Sans Mono", 8, "bold"))
        lbl.pack(side="right")
        return lbl

    # ── Tabs & Output ───────────────────────────────────────────────────────

    def _switch_tab(self, tab: str) -> None:
        self.active_tab = tab
        if tab == "console":
            self.events_wrap.pack_forget()
            self.console_wrap.pack(fill="both", expand=True)
            self.tab_console_btn.configure(bg=PANEL, fg=CYAN)
            self.tab_events_btn.configure(bg=PANEL_ALT, fg=MUTED)
        else:
            self.console_wrap.pack_forget()
            self.events_wrap.pack(fill="both", expand=True)
            self.tab_events_btn.configure(bg=PANEL, fg=CYAN)
            self.tab_console_btn.configure(bg=PANEL_ALT, fg=MUTED)

    def _append_console(self, sender: str, text: str, tag: str = "assistant") -> None:
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        self.console.configure(state="normal")
        self.console.insert("end", f"{stamp} ", "time")
        self.console.insert("end", f"[{sender}] ", tag)
        body_tag = tag if tag in ("warn", "error", "system", "heard") else "body"
        self.console.insert("end", f"{text}\n\n", body_tag)
        self.console.see("end")
        self.console.configure(state="disabled")

    def _append_event(self, ev: dict) -> None:
        self.cmd_count += 1
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        risk = str(ev.get("risk", "low")).upper()
        status = str(ev.get("status", "ok")).upper()
        ms = int(ev.get("ms", 0))
        action = str(ev.get("action", "unknown"))
        args_str = json.dumps(ev.get("args", {}), separators=(",", ":"))
        if len(args_str) > 54:
            args_str = args_str[:51] + "..."

        tag = "ok" if status == "OK" else ("warn" if status in ("CANCELLED", "UNMATCHED") else "err")
        line = f"{stamp}  {risk:<6}  {status:<9}  {ms:>5} ms  {action} {args_str}\n"

        self.events_log.configure(state="normal")
        self.events_log.insert("end", line, tag)
        self.events_log.see("end")
        self.events_log.configure(state="disabled")

        self.stat_cmds.configure(text=str(self.cmd_count))
        self.stat_last.configure(text=action[:16])
        self.stat_ms.configure(text=f"{ms} ms")
        risk_color = CRIMSON if risk == "HIGH" else (AMBER if risk == "MEDIUM" else EMERALD)
        self.stat_risk.configure(text=risk, fg=risk_color)

    def _save_active_tab_log(self) -> None:
        widget = self.console if self.active_tab == "console" else self.events_log
        content = widget.get("1.0", "end").strip()
        if not content:
            self._append_console("WARN", "Nothing to save yet, sir.", tag="warn")
            return
        log_dir = self.config.log_dir
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = log_dir / f"fox-{self.active_tab}-{stamp}.log"
        try:
            out_path.write_text(content + "\n", encoding="utf-8")
            self._append_console("SYSTEM", f"Log saved to {out_path}", tag="system")
        except OSError as exc:
            self._append_console("ERROR", f"Could not save log: {exc}", tag="error")

    def _clear_active_tab(self) -> None:
        if self.active_tab == "console":
            self.console.configure(state="normal")
            self.console.delete("1.0", "end")
            self.console.configure(state="disabled")
        else:
            self.events_log.configure(state="normal")
            self.events_log.delete("3.0", "end")
            self.events_log.configure(state="disabled")

    # ── Settings & History ──────────────────────────────────────────────────

    def _sync_settings(self, *, save: bool = True) -> None:
        self.config.wake_word = self.wake_var.get().strip() or "hey fox"
        self.config.stt_backend = self.stt_var.get()
        self.config.language = self.lang_var.get()
        self.config.whisper_model = self.model_var.get()
        self.config.mic_index = self._mic_map.get(self.mic_var.get())
        self.config.llm_backend = self.llm_var.get()
        self.config.tts_engine = self.tts_engine_var.get()
        self.config.tts_voice = self.tts_voice_var.get()
        self.config.tts_speed = round(float(self.tts_speed_var.get()), 2)
        self.config.tts_volume = int(self.tts_vol_var.get())
        self.config.auto_confirm = bool(self.full_access_var.get())
        self.assistant.voice.set_tts_enabled(self.tts_var.get())

        self.wake_badge.configure(text=f"WAKE: {self.config.wake_word.upper()}")
        self.stt_badge.configure(text=f"STT: {self.config.stt_backend.upper()}")
        if self.config.llm_backend == "offline":
            self.mode_badge.configure(text="OFFLINE CORE", fg=EMERALD, bg=EMERALD_DIM)
        else:
            ok_llm, _llm_msg = self.config.llm_status()
            if ok_llm:
                self.mode_badge.configure(text=f"LLM: {self.config.llm_backend.upper()}", fg=VIOLET, bg="#281a45")
            else:
                self.mode_badge.configure(text=f"{self.config.llm_backend.upper()}: NO KEY", fg=AMBER, bg="#3b2c0c")
        if save:
            self.config.save_user_settings()

    def _history_up(self, _e) -> None:
        if not self.history:
            return
        if self.history_idx == -1:
            self.history_idx = len(self.history) - 1
        elif self.history_idx > 0:
            self.history_idx -= 1
        self.input_var.set(self.history[self.history_idx])
        self.entry.icursor("end")

    def _history_down(self, _e) -> None:
        if not self.history or self.history_idx == -1:
            return
        if self.history_idx < len(self.history) - 1:
            self.history_idx += 1
            self.input_var.set(self.history[self.history_idx])
        else:
            self.history_idx = -1
            self.input_var.set("")
        self.entry.icursor("end")

    # ── Status & Animations ─────────────────────────────────────────────────

    def _set_status(self, text: str, color: str | None = None, mode: str | None = None) -> None:
        low = text.lower()
        if color is None:
            if "error" in low or "failed" in low:
                color = CRIMSON
            elif "listening" in low or "awake" in low or "transcribing" in low or "wake mode" in low:
                color = CYAN
            elif "loading" in low or "calibrating" in low or "processing" in low:
                color = AMBER
            else:
                color = EMERALD
        if mode is None:
            if "listening" in low or "awake" in low or "transcribing" in low:
                mode = "listen"
            elif "wake mode" in low:
                mode = "wake"
            elif "processing" in low or "loading" in low:
                mode = "process"
            elif "error" in low or "failed" in low:
                mode = "error"
            else:
                mode = "idle"

        self.visual_mode = mode
        display_text = text.upper()
        if display_text.startswith("WAKE MODE:"):
            display_text = f"WAKE: {self.config.wake_word.upper()}"
        self.status_var.set(display_text[:18])
        self.status_dot.itemconfig(self._dot_id, fill=color)
        cap_map = {
            "idle": "CHANNEL IDLE · 16kHz MONO",
            "wake": f"ARMED · AWAITING '{self.config.wake_word.upper()}'",
            "listen": "ACTIVE CAPTURE · STREAMING",
            "process": "DISPATCHING COMMAND...",
            "error": "SIGNAL FAULT DETECTED",
            "off": "ASSISTANT DEACTIVATED · OFFLINE",
        }
        self.vis_caption.configure(text=cap_map.get(mode, "CHANNEL ACTIVE"), fg=color if mode not in ("idle", "off") else DIM)

    def _safe_after(self, fn) -> None:
        if self._alive:
            try:
                self.root.after(0, lambda: fn() if self._alive else None)
            except tk.TclError:
                pass

    def _set_status_threadsafe(self, text: str) -> None:
        self._safe_after(lambda: self._set_status(text))

    def _tick_clock(self) -> None:
        if not self._alive:
            return
        self.clock_lbl.configure(text=dt.datetime.now().strftime("%H:%M:%S"))
        self.root.after(1000, self._tick_clock)

    def _tick_telemetry(self) -> None:
        if not self._alive:
            return

        def worker() -> None:
            info = _read_system_telemetry()

            def apply() -> None:
                self.cpu_gauge.update_value(info["cpu_pct"], f"load {info['load_str']}")
                self.ram_gauge.update_value(info["ram_pct"], info["ram_str"])
                self.disk_gauge.update_value(info["disk_pct"], info["disk_str"])
                self.host_lbl.configure(text=f"HOST: {info['host']} ({info['kernel']})")
                self.ip_lbl.configure(text=f"IP:   {info['ip']}")
                self.bat_lbl.configure(text=f"PWR:  {info['bat_str']}")

            self._safe_after(apply)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(2000, self._tick_telemetry)

    def _tick_visualizer(self) -> None:
        if not self._alive:
            return
        self._phase += 0.28
        mid = 37
        mode = self.visual_mode
        if self.assistant.voice.is_speaking():
            mode = "listen"

        for i, bar in enumerate(self.vis_bars):
            x0 = 8 + i * 8.6
            if mode == "listen":
                amp = 10 + 22 * abs(math.sin(self._phase * 1.4 + i * 0.45)) + random.uniform(-2, 4)
                color = CYAN
            elif mode == "wake":
                amp = 5 + 10 * abs(math.sin(self._phase * 0.65 + i * 0.3))
                color = "#1f8fb0"
            elif mode == "process":
                amp = 6 + 14 * abs(math.sin(self._phase * 2.2 - i * 0.5))
                color = AMBER
            elif mode == "error":
                amp = 4 + 6 * abs(math.sin(self._phase + i * 0.6))
                color = CRIMSON
            elif mode == "off":
                amp = 2
                color = BORDER
            else:
                amp = 2 + 2.5 * abs(math.sin(self._phase * 0.35 + i * 0.25))
                color = CYAN_DIM
            amp = max(2, min(32, amp))
            self.vis_canvas.coords(bar, x0, mid - amp, x0 + 5, mid + amp)
            self.vis_canvas.itemconfig(bar, fill=color)

        self.root.after(60, self._tick_visualizer)

    # ── Custom Dark Confirmation Modal ──────────────────────────────────────

    def _confirm_dialog(self, prompt: str) -> bool:
        if not self._alive:
            return False
        result = [False]
        done = threading.Event()
        self._pending_confirms.append(done)
        is_critical = "CRITICAL" in prompt.upper()

        def show() -> None:
            if not self._alive:
                done.set()
                return
            dlg = tk.Toplevel(self.root)
            dlg.title("CRITICAL AUTHORIZATION" if is_critical else "AUTHORIZATION REQUIRED")
            dlg.geometry("440x205")
            dlg.configure(bg=PANEL)
            dlg.resizable(False, False)
            dlg.transient(self.root)
            dlg.grab_set()

            tk.Frame(dlg, bg=CRIMSON, height=3).pack(fill="x")
            tk.Label(
                dlg,
                text="⚠  CRITICAL DESTRUCTIVE ACTION" if is_critical else "⚠  HIGH-RISK ACTION CONFIRMATION",
                fg=CRIMSON,
                bg=PANEL,
                font=("DejaVu Sans Mono", 10, "bold"),
                pady=12,
            ).pack(fill="x")
            tk.Label(
                dlg,
                text=prompt,
                fg=TEXT,
                bg=PANEL,
                wraplength=390,
                font=("DejaVu Sans Mono", 9),
                pady=6,
            ).pack(fill="x", padx=20)

            btns = tk.Frame(dlg, bg=PANEL, pady=16)
            btns.pack(side="bottom")

            def choose(val: bool) -> None:
                result[0] = val
                if done in self._pending_confirms:
                    self._pending_confirms.remove(done)
                dlg.destroy()
                done.set()

            tk.Button(
                btns,
                text="ABORT",
                command=lambda: choose(False),
                bg=PANEL_ALT,
                fg=TEXT,
                relief="flat",
                highlightthickness=1,
                highlightbackground=BORDER,
                width=12,
                pady=6,
                font=("DejaVu Sans Mono", 9, "bold"),
                cursor="hand2",
            ).pack(side="left", padx=8)
            tk.Button(
                btns,
                text="AUTHORIZE",
                command=lambda: choose(True),
                bg=CRIMSON_DIM,
                fg=CRIMSON,
                relief="flat",
                highlightthickness=1,
                highlightbackground=CRIMSON,
                width=12,
                pady=6,
                font=("DejaVu Sans Mono", 9, "bold"),
                cursor="hand2",
            ).pack(side="left", padx=8)

            dlg.protocol("WM_DELETE_WINDOW", lambda: choose(False))

        if threading.current_thread() is threading.main_thread():
            show()
        else:
            self.root.after(0, show)
            done.wait()
        return result[0]

    # ── Command Dispatch & Voice Hooks ──────────────────────────────────────

    def _on_send_clicked(self) -> None:
        if not self._assistant_active:
            return
        text = self.input_var.get().strip()
        if not text:
            return
        self.input_var.set("")
        self.history.append(text)
        self.history_idx = -1
        self._submit_command(text, source="YOU", tag="user")

    def _submit_command(
        self,
        text: str,
        source: str = "YOU",
        tag: str = "user",
        *,
        wait_done: threading.Event | None = None,
    ) -> None:
        self._sync_settings(save=False)
        self._append_console(source, text, tag=tag)
        self._set_status("PROCESSING", AMBER, "process")

        def worker() -> None:
            try:
                result = self.assistant.handle_text(
                    text,
                    confirm_fn=self._confirm_dialog,
                    on_event=lambda ev: self._safe_after(lambda e=ev: self._append_event(e)),
                )
                if not result.message.strip():
                    self._safe_after(lambda: self._append_console("SYSTEM", "Silenced.", tag="system"))
                    status_after = f"Wake mode: {self.config.wake_word}" if self.wake_listener.is_running else "STANDBY"
                    self._set_status_threadsafe(status_after)
                    return

                rtag = "assistant" if result.ok else "error"
                self._safe_after(lambda: self._append_console(self.config.assistant_name.upper(), result.message, tag=rtag))
                summary = spoken_summary(result.message)
                # When wake_listener is actively running (not paused), its own loop monitors barge-in
                wake_owning_mic = self.wake_listener.is_running and wait_done is None
                if wake_owning_mic:
                    self.assistant.voice.speak(summary, wait=False)
                else:
                    barge = self.assistant.voice.speak_interruptible(summary, on_status=self._set_status_threadsafe)
                    if wait_done is not None:
                        self._last_ptt_barge = barge
                    elif barge and self._alive and self._assistant_active:
                        self._safe_after(lambda b=barge: self._show_transcript(b))
                        kind, next_cmd = classify_interrupt_utterance(barge, self.config.wake_word)
                        if kind == "command" and next_cmd:
                            self._safe_after(lambda c=next_cmd: self._submit_command(c, source="VOICE", tag="voice"))
                        elif kind == "hold":
                            self._safe_after(self._push_to_talk_async)
                status_after = f"Wake mode: {self.config.wake_word}" if self.wake_listener.is_running else "STANDBY"
                self._set_status_threadsafe(status_after)
            finally:
                if wait_done is not None:
                    wait_done.set()

        threading.Thread(target=worker, daemon=True).start()

    def _on_timer_notify(self, msg: str) -> None:
        self._safe_after(lambda: self._append_console("TIMER", msg, tag="system"))
        self.assistant.voice.speak(msg)

    def _stop_speaking(self) -> None:
        self.assistant.voice.stop_speaking()

    def _on_transcript(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        self._safe_after(lambda: self._show_transcript(cleaned))

    def _show_transcript(self, text: str) -> None:
        self.transcript_var.set(f'"{text}"')
        self._append_console("HEARD", f'"{text}"', tag="heard")

    def _on_wake_detected(self) -> None:
        self._safe_after(
            lambda: self._append_console("WAKE", f"Trigger '{self.config.wake_word}' recognized.", tag="system")
        )

    def _on_voice_command(self, cmd: str) -> None:
        self._safe_after(lambda: self._submit_command(cmd, source="VOICE", tag="voice"))

    def _toggle_assistant_active(self) -> None:
        if self._assistant_active:
            self._assistant_active = False
            self.assistant.voice.stop_speaking()
            if self.wake_listener.is_running:
                self.wake_listener.stop()
            self.wake_btn.configure(
                text="◉  START WAKE WORD",
                bg=PANEL_ALT,
                fg=DIM,
                highlightbackground=BORDER,
                state="disabled",
            )
            self.ptt_btn.configure(state="disabled")
            self.entry.configure(state="disabled")
            self.exec_btn.configure(state="disabled")
            self.power_btn.configure(
                text="⏻  ACTIVATE ASSISTANT",
                bg=EMERALD_DIM,
                fg=EMERALD,
                activebackground="#17593a",
                activeforeground=TEXT,
                highlightbackground="#1e5c40",
            )
            self._set_status("DEACTIVATED", DIM, "off")
            self._append_console("SYSTEM", "Assistant deactivated.", tag="warn")
            self._set_service_state_async(active=False)
        else:
            self._assistant_active = True
            self.wake_btn.configure(
                text="◉  START WAKE WORD",
                bg=PANEL_ALT,
                fg=TEXT,
                highlightbackground=BORDER,
                state="normal",
            )
            self.ptt_btn.configure(state="normal")
            self.entry.configure(state="normal")
            self.exec_btn.configure(state="normal")
            self.assistant.voice.set_tts_enabled(self.tts_var.get())
            self.power_btn.configure(
                text="⏻  DEACTIVATE",
                bg=CRIMSON_DIM,
                fg=CRIMSON,
                activebackground="#5e212a",
                activeforeground=TEXT,
                highlightbackground=CRIMSON,
            )
            self._set_status("STANDBY", EMERALD, "idle")
            self._append_console("SYSTEM", "Assistant activated and standing by.", tag="system")
            self._set_service_state_async(active=True)

    def _set_service_state_async(self, *, active: bool) -> None:
        if not shutil.which("systemctl"):
            return
        action = "start" if active else "stop"

        def worker() -> None:
            try:
                proc = subprocess.run(
                    ["systemctl", "--user", action, "fox-voice-assistant.service"],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    check=False,
                )
                if proc.returncode == 0:
                    label = "started" if active else "stopped"
                    self._safe_after(
                        lambda: self._append_console("SYSTEM", f"Background service {label}.", tag="system")
                    )
            except (OSError, subprocess.TimeoutExpired):
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _toggle_wake_word(self) -> None:
        if not self._assistant_active:
            return
        self._sync_settings()
        if self.wake_listener.is_running:
            self.wake_listener.stop()
            self.wake_btn.configure(text="◉  START WAKE WORD", bg=PANEL_ALT, fg=TEXT, highlightbackground=BORDER)
            self._set_status("STANDBY", EMERALD, "idle")
            self._append_console("SYSTEM", "Wake-word listener disarmed.", tag="system")
            return

        ok, msg = self.wake_listener.start()
        if ok:
            self.wake_btn.configure(text="◉  STOP WAKE WORD", bg=CRIMSON_DIM, fg=CRIMSON, highlightbackground=CRIMSON)
            self._set_status(f"Wake mode: {self.config.wake_word}", CYAN, "wake")
            self._append_console("SYSTEM", msg, tag="system")
        else:
            self._append_console("WARN", msg, tag="warn")

    def _push_to_talk_async(self) -> None:
        if not self._assistant_active:
            return
        from assistant.voice import DONE_WORDS, match_wake_word
        import re as _re

        self._sync_settings(save=False)
        self.assistant.voice.stop_speaking()
        if not self.assistant.voice.has_microphone_stack():
            self._append_console("WARN", "Voice libraries missing. Run `./install_kali.sh` on Kali first.", tag="warn")
            return
        self.ptt_btn.configure(state="disabled", text="◉  LISTENING...")
        was_wake_running = self.wake_listener.is_running
        if was_wake_running:
            self.wake_listener.pause()

        def worker() -> None:
            try:
                text = self.assistant.voice.listen_once(
                    on_status=self._set_status_threadsafe,
                    wait_for_mic=True,
                )
                if not text:
                    self._safe_after(lambda: self._append_console("WARN", "No intelligible speech captured.", tag="warn"))
                    return

                # Continuous hands-free follow-up loop after Push-to-Talk (with talk-to-interrupt)
                current = text
                while current and self._alive:
                    self._safe_after(lambda t=current: self.transcript_var.set(f'"{t}"'))
                    self._last_ptt_barge = None
                    done = threading.Event()
                    self._safe_after(
                        lambda t=current, ev=done: self._submit_command(t, source="VOICE", tag="voice", wait_done=ev)
                    )
                    done.wait(timeout=45)
                    if not self._alive:
                        break

                    reply_barge = self._last_ptt_barge
                    self._last_ptt_barge = None
                    if reply_barge:
                        self._safe_after(lambda b=reply_barge: self._show_transcript(b))
                        kind, next_cmd = classify_interrupt_utterance(reply_barge, self.config.wake_word)
                        if kind == "stop":
                            break
                        if kind == "command" and next_cmd:
                            current = next_cmd
                            continue
                        self.assistant.voice.play_wake_chime()
                        follow_up = self.assistant.voice.listen_once(
                            timeout=7,
                            phrase_time_limit=10,
                            ambient_duration=0.0,
                            on_status=self._set_status_threadsafe,
                            wait_for_mic=True,
                        )
                    else:
                        self._set_status_threadsafe("FOLLOW-UP...")
                        prompt_barge = self.assistant.voice.speak_interruptible(
                            "Anything else you need, sir?",
                            on_status=self._set_status_threadsafe,
                        )
                        if not self._alive:
                            break
                        if prompt_barge:
                            follow_up = prompt_barge
                        else:
                            self._safe_after(lambda: self.ptt_btn.configure(text="◉  FOLLOW-UP..."))
                            follow_up = self.assistant.voice.listen_once(
                                timeout=7,
                                phrase_time_limit=10,
                                ambient_duration=0.0,
                                on_status=self._set_status_threadsafe,
                                wait_for_mic=True,
                            )
                    if not follow_up:
                        break
                    cleaned = _re.sub(r"[?!.,]+$", "", follow_up.strip().lower())
                    if cleaned in DONE_WORDS or cleaned in STOP_INTERRUPT_WORDS:
                        self._safe_after(lambda t=follow_up: self.transcript_var.set(f'"{t}"'))
                        if cleaned not in STOP_INTERRUPT_WORDS:
                            self.assistant.voice.speak_interruptible(
                                "Very well, sir. Standing by.",
                                on_status=self._set_status_threadsafe,
                            )
                        break
                    matched, remainder = match_wake_word(follow_up, self.config.wake_word)
                    current = remainder if (matched and remainder) else follow_up
            finally:
                if was_wake_running and self._alive:
                    self.wake_listener.resume()
                self._safe_after(lambda: self.ptt_btn.configure(state="normal", text="▸  PUSH TO TALK"))
                status_after = f"Wake mode: {self.config.wake_word}" if was_wake_running else "STANDBY"
                self._set_status_threadsafe(status_after)

        threading.Thread(target=worker, daemon=True).start()

    def _preload_model_async(self) -> None:
        self._sync_settings(save=False)

        def worker() -> None:
            ok, msg = self.assistant.voice.preload_model(on_status=self._set_status_threadsafe)
            tag = "system" if ok else "warn"
            self._safe_after(lambda: self._append_console("SYSTEM", msg, tag=tag))
            self._set_status_threadsafe("STANDBY")

        threading.Thread(target=worker, daemon=True).start()

    def _toggle_remote(self) -> None:
        if self.remote_server.is_running:
            self.remote_server.stop()
            self.remote_btn.configure(text="START PHONE REMOTE", bg=CYAN_DIM, fg=CYAN, highlightbackground=CYAN)
            self._append_console("SYSTEM", "Mobile phone remote server stopped.", tag="system")
            return
        try:
            self.remote_server.start_background()
            self.remote_btn.configure(text="STOP PHONE REMOTE", bg=CRIMSON_DIM, fg=CRIMSON, highlightbackground=CRIMSON)
            self._append_console(
                "REMOTE",
                f"Phone Deck ONLINE -> {self.remote_server.lan_url}\n"
                f"Pairing PIN: {self.remote_server.pin}\n"
                f"Open that URL on your phone (same Wi-Fi) and tap 'Add to Home Screen'.",
                tag="system",
            )
        except OSError as exc:
            self._append_console("WARN", f"Could not start phone remote server: {exc}", tag="warn")

    def _test_tts(self) -> None:
        self._sync_settings(save=False)
        self.assistant.voice.speak(f"{self.config.assistant_name} online and ready, sir.")

    def _on_close(self) -> None:
        self._alive = False
        self.assistant.voice.stop_speaking()
        for ev in list(self._pending_confirms):
            ev.set()
        self._pending_confirms.clear()
        if self.wake_listener.is_running:
            self.wake_listener.stop()
        if self.remote_server.is_running:
            self.remote_server.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(assistant: VoiceAssistant) -> None:
    """Create and run the desktop HUD."""
    app = KaliAssistantGUI(assistant)
    app.run()
