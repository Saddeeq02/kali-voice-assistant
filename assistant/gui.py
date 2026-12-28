"""Dark Kali-themed Tkinter desktop GUI for the Kali Linux Voice Assistant."""

from __future__ import annotations

import datetime as dt
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from assistant.core import VoiceAssistant
from assistant.voice import WakeWordListener
from config import Config


# Kali-inspired dark palette
BG = "#0f1419"
SURFACE = "#171f27"
SURFACE_ALT = "#1f2a35"
BORDER = "#2a3846"
TEXT = "#e6edf3"
MUTED = "#8b9eb0"
ACCENT = "#2ea8ff"
ACCENT_DARK = "#1c6ca8"
GREEN = "#2ecc71"
AMBER = "#f5a623"
RED = "#ff5f56"


class KaliAssistantGUI:
    """Interactive desktop UI with wake-word toggle, push-to-talk, settings, and chat log."""

    def __init__(self, assistant: VoiceAssistant) -> None:
        self.assistant = assistant
        self.config: Config = assistant.config

        self.root = tk.Tk()
        self.root.title(f"{self.config.assistant_name} Voice Assistant")
        self.root.geometry("860x640")
        self.root.minsize(720, 520)
        self.root.configure(bg=BG)

        self.wake_listener = WakeWordListener(
            self.assistant.voice,
            on_command=self._on_voice_command,
            on_status=self._set_status_threadsafe,
            on_wake=self._on_wake_detected,
        )

        self._build_styles()
        self._build_layout()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self._append_message(
            self.config.assistant_name,
            f"Ready! Click 'Push to Talk', toggle 'Wake Word ({self.config.wake_word})', or type a command below.",
            tag="assistant",
        )
        if not self.assistant.voice.has_microphone_stack():
            self._append_message(
                "System",
                "Microphone libraries (SpeechRecognition / PyAudio) are not installed yet. "
                "Text mode & quick actions work now. Run `./install_kali.sh` on Kali for full voice support.",
                tag="warn",
            )

    def _build_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TCombobox", fieldbackground=SURFACE_ALT, background=SURFACE_ALT, foreground=TEXT)

    def _build_layout(self) -> None:
        # Header
        header = tk.Frame(self.root, bg=SURFACE, height=62, highlightthickness=1, highlightbackground=BORDER)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        title_wrap = tk.Frame(header, bg=SURFACE)
        title_wrap.pack(side="left", padx=16, pady=10)
        tk.Label(
            title_wrap,
            text=f"{self.config.assistant_name} Voice Assistant",
            font=("DejaVu Sans", 15, "bold"),
            fg=TEXT,
            bg=SURFACE,
        ).pack(anchor="w")
        tk.Label(
            title_wrap,
            text="Offline-ready Kali Linux system control",
            font=("DejaVu Sans", 9),
            fg=MUTED,
            bg=SURFACE,
        ).pack(anchor="w")

        status_wrap = tk.Frame(header, bg=SURFACE)
        status_wrap.pack(side="right", padx=16)
        self.status_dot = tk.Canvas(status_wrap, width=12, height=12, bg=SURFACE, highlightthickness=0)
        self.status_dot.pack(side="left", padx=(0, 6))
        self._dot_id = self.status_dot.create_oval(1, 1, 11, 11, fill=GREEN, outline="")
        self.status_var = tk.StringVar(value="Idle")
        tk.Label(
            status_wrap,
            textvariable=self.status_var,
            font=("DejaVu Sans", 10, "bold"),
            fg=TEXT,
            bg=SURFACE,
        ).pack(side="left")

        # Settings bar
        settings = tk.Frame(self.root, bg=BG, pady=8, padx=14)
        settings.pack(fill="x")

        tk.Label(settings, text="Wake word:", fg=MUTED, bg=BG, font=("DejaVu Sans", 9)).pack(side="left")
        self.wake_var = tk.StringVar(value=self.config.wake_word)
        wake_entry = tk.Entry(
            settings,
            textvariable=self.wake_var,
            width=12,
            bg=SURFACE_ALT,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=("DejaVu Sans", 9),
        )
        wake_entry.pack(side="left", padx=(4, 12), ipady=3)
        wake_entry.bind("<FocusOut>", lambda _e: self._sync_settings())
        wake_entry.bind("<Return>", lambda _e: self._sync_settings())

        tk.Label(settings, text="STT:", fg=MUTED, bg=BG, font=("DejaVu Sans", 9)).pack(side="left")
        self.stt_var = tk.StringVar(value=self.config.stt_backend)
        stt_box = ttk.Combobox(
            settings,
            textvariable=self.stt_var,
            values=["faster-whisper", "auto", "google", "none"],
            state="readonly",
            width=14,
        )
        stt_box.pack(side="left", padx=(4, 12))
        stt_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        tk.Label(settings, text="Whisper:", fg=MUTED, bg=BG, font=("DejaVu Sans", 9)).pack(side="left")
        self.model_var = tk.StringVar(value=self.config.whisper_model)
        model_box = ttk.Combobox(
            settings,
            textvariable=self.model_var,
            values=["tiny", "base", "small"],
            state="readonly",
            width=7,
        )
        model_box.pack(side="left", padx=(4, 12))
        model_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        tk.Label(settings, text="LLM:", fg=MUTED, bg=BG, font=("DejaVu Sans", 9)).pack(side="left")
        self.llm_var = tk.StringVar(value=self.config.llm_backend)
        llm_box = ttk.Combobox(
            settings,
            textvariable=self.llm_var,
            values=["offline", "ollama", "gemini"],
            state="readonly",
            width=8,
        )
        llm_box.pack(side="left", padx=(4, 12))
        llm_box.bind("<<ComboboxSelected>>", lambda _e: self._sync_settings())

        self.tts_var = tk.BooleanVar(value=self.config.tts_enabled)
        tk.Checkbutton(
            settings,
            text="Speak replies",
            variable=self.tts_var,
            command=self._sync_settings,
            fg=TEXT,
            bg=BG,
            activebackground=BG,
            activeforeground=TEXT,
            selectcolor=SURFACE_ALT,
            font=("DejaVu Sans", 9),
        ).pack(side="left")

        # Main split: chat log + quick actions sidebar
        main = tk.Frame(self.root, bg=BG, padx=14)
        main.pack(fill="both", expand=True)

        # Chat log
        log_frame = tk.Frame(main, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
        log_frame.pack(side="left", fill="both", expand=True, padx=(0, 10))

        self.log = scrolledtext.ScrolledText(
            log_frame,
            wrap="word",
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            font=("DejaVu Sans Mono", 10),
            relief="flat",
            padx=12,
            pady=10,
            state="disabled",
        )
        self.log.pack(fill="both", expand=True)
        self.log.tag_configure("user", foreground="#79c0ff", font=("DejaVu Sans Mono", 10, "bold"))
        self.log.tag_configure("assistant", foreground=TEXT)
        self.log.tag_configure("system", foreground=GREEN)
        self.log.tag_configure("warn", foreground=AMBER)
        self.log.tag_configure("error", foreground=RED)
        self.log.tag_configure("time", foreground=MUTED, font=("DejaVu Sans Mono", 8))

        # Sidebar quick actions
        side = tk.Frame(main, bg=SURFACE, width=185, highlightthickness=1, highlightbackground=BORDER)
        side.pack(side="right", fill="y")
        side.pack_propagate(False)

        tk.Label(
            side,
            text="Quick Actions",
            fg=MUTED,
            bg=SURFACE,
            font=("DejaVu Sans", 9, "bold"),
            pady=10,
        ).pack(fill="x")

        quick_commands = [
            ("System Status", "system status"),
            ("Network Info", "network info"),
            ("Battery Status", "battery status"),
            ("Open Terminal", "open terminal"),
            ("Open Firefox", "open firefox"),
            ("Open Wireshark", "open wireshark"),
            ("Volume Up", "turn volume up"),
            ("Volume Down", "turn volume down"),
            ("Mute Audio", "mute"),
            ("Screenshot", "take a screenshot"),
            ("Help", "help"),
        ]
        for label, cmd in quick_commands:
            btn = tk.Button(
                side,
                text=label,
                command=lambda c=cmd: self._submit_command(c),
                bg=SURFACE_ALT,
                fg=TEXT,
                activebackground=ACCENT_DARK,
                activeforeground=TEXT,
                relief="flat",
                anchor="w",
                padx=12,
                pady=5,
                font=("DejaVu Sans", 9),
                cursor="hand2",
            )
            btn.pack(fill="x", padx=8, pady=2)

        tk.Button(
            side,
            text="Preload Offline Model",
            command=self._preload_model_async,
            bg="#1b3a2e",
            fg="#a7f3d0",
            activebackground="#235340",
            activeforeground=TEXT,
            relief="flat",
            pady=6,
            font=("DejaVu Sans", 8, "bold"),
            cursor="hand2",
        ).pack(side="bottom", fill="x", padx=8, pady=10)

        # Bottom controls: voice buttons + text input
        bottom = tk.Frame(self.root, bg=BG, padx=14, pady=12)
        bottom.pack(fill="x", side="bottom")

        controls = tk.Frame(bottom, bg=BG)
        controls.pack(fill="x", pady=(0, 8))

        self.wake_btn = tk.Button(
            controls,
            text="Start Wake Word",
            command=self._toggle_wake_word,
            bg=SURFACE_ALT,
            fg=TEXT,
            activebackground=ACCENT_DARK,
            activeforeground=TEXT,
            relief="flat",
            padx=14,
            pady=7,
            font=("DejaVu Sans", 10, "bold"),
            cursor="hand2",
        )
        self.wake_btn.pack(side="left", padx=(0, 8))

        self.ptt_btn = tk.Button(
            controls,
            text="Push to Talk",
            command=self._push_to_talk_async,
            bg=ACCENT,
            fg="#08121a",
            activebackground=ACCENT_DARK,
            activeforeground=TEXT,
            relief="flat",
            padx=14,
            pady=7,
            font=("DejaVu Sans", 10, "bold"),
            cursor="hand2",
        )
        self.ptt_btn.pack(side="left", padx=(0, 8))

        tk.Button(
            controls,
            text="Clear Log",
            command=self._clear_log,
            bg=SURFACE,
            fg=MUTED,
            activebackground=SURFACE_ALT,
            activeforeground=TEXT,
            relief="flat",
            padx=12,
            pady=7,
            font=("DejaVu Sans", 9),
            cursor="hand2",
        ).pack(side="right")

        entry_row = tk.Frame(bottom, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER)
        entry_row.pack(fill="x")

        self.input_var = tk.StringVar()
        self.entry = tk.Entry(
            entry_row,
            textvariable=self.input_var,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            font=("DejaVu Sans", 11),
        )
        self.entry.pack(side="left", fill="x", expand=True, padx=12, pady=10)
        self.entry.bind("<Return>", lambda _e: self._on_send_clicked())
        self.entry.focus_set()

        tk.Button(
            entry_row,
            text="Send",
            command=self._on_send_clicked,
            bg=ACCENT,
            fg="#08121a",
            activebackground=ACCENT_DARK,
            activeforeground=TEXT,
            relief="flat",
            padx=18,
            pady=8,
            font=("DejaVu Sans", 10, "bold"),
            cursor="hand2",
        ).pack(side="right", padx=6, pady=5)

    def _sync_settings(self) -> None:
        self.config.wake_word = self.wake_var.get().strip() or "hey kali"
        self.config.stt_backend = self.stt_var.get()
        self.config.whisper_model = self.model_var.get()
        self.config.llm_backend = self.llm_var.get()
        self.assistant.voice.set_tts_enabled(self.tts_var.get())

    def _set_status(self, text: str, color: str | None = None) -> None:
        self.status_var.set(text)
        if color is None:
            low = text.lower()
            if "error" in low or "failed" in low:
                color = RED
            elif "listening" in low or "awake" in low or "wake mode" in low or "transcribing" in low:
                color = ACCENT
            elif "loading" in low or "calibrating" in low:
                color = AMBER
            else:
                color = GREEN
        self.status_dot.itemconfig(self._dot_id, fill=color)

    def _set_status_threadsafe(self, text: str) -> None:
        self.root.after(0, lambda: self._set_status(text))

    def _append_message(self, sender: str, text: str, tag: str = "assistant") -> None:
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{stamp}] ", "time")
        self.log.insert("end", f"{sender}: ", tag)
        self.log.insert("end", f"{text}\n\n", tag if tag in ("warn", "error", "system") else "assistant")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _confirm_dialog(self, prompt: str) -> bool:
        """Thread-safe Tkinter confirmation dialog for high-risk actions."""
        result_holder = [False]
        done = threading.Event()

        def ask() -> None:
            result_holder[0] = messagebox.askyesno("Confirm Action", prompt, parent=self.root)
            done.set()

        if threading.current_thread() is threading.main_thread():
            ask()
        else:
            self.root.after(0, ask)
            done.wait()
        return result_holder[0]

    def _on_send_clicked(self) -> None:
        text = self.input_var.get().strip()
        if not text:
            return
        self.input_var.set("")
        self._submit_command(text)

    def _submit_command(self, text: str, source: str = "You") -> None:
        self._sync_settings()
        self._append_message(source, text, tag="user")
        self._set_status("Processing...", AMBER)

        def worker() -> None:
            result = self.assistant.handle_text(text, confirm_fn=self._confirm_dialog)
            tag = "assistant" if result.ok else "error"
            self.root.after(0, lambda: self._append_message(self.config.assistant_name, result.message, tag=tag))
            self.assistant.voice.speak(result.message)
            status_after = f"Wake mode: say '{self.config.wake_word}'" if self.wake_listener.is_running else "Idle"
            self._set_status_threadsafe(status_after)

        threading.Thread(target=worker, daemon=True).start()

    def _on_wake_detected(self) -> None:
        self.root.after(
            0,
            lambda: self._append_message("Wake", f"Wake word '{self.config.wake_word}' detected!", tag="system"),
        )

    def _on_voice_command(self, cmd: str) -> None:
        self.root.after(0, lambda: self._submit_command(cmd, source="You (voice)"))

    def _toggle_wake_word(self) -> None:
        self._sync_settings()
        if self.wake_listener.is_running:
            self.wake_listener.stop()
            self.wake_btn.configure(text="Start Wake Word", bg=SURFACE_ALT)
            self._set_status("Idle", GREEN)
            self._append_message("System", "Wake-word listener stopped.", tag="system")
            return

        ok, msg = self.wake_listener.start()
        if ok:
            self.wake_btn.configure(text="Stop Wake Word", bg="#8b2635")
            self._set_status(f"Wake mode: say '{self.config.wake_word}'", ACCENT)
            self._append_message("System", msg, tag="system")
        else:
            self._append_message("System", msg, tag="warn")

    def _push_to_talk_async(self) -> None:
        self._sync_settings()
        if not self.assistant.voice.has_microphone_stack():
            self._append_message(
                "System",
                "Voice dependencies missing. Run `./install_kali.sh` on Kali first.",
                tag="warn",
            )
            return
        self.ptt_btn.configure(state="disabled", text="Listening...")

        def worker() -> None:
            text = self.assistant.voice.listen_once(on_status=self._set_status_threadsafe)
            self.root.after(0, lambda: self.ptt_btn.configure(state="normal", text="Push to Talk"))
            if text:
                self.root.after(0, lambda: self._submit_command(text, source="You (voice)"))
            else:
                self.root.after(0, lambda: self._append_message("System", "Didn't catch that. Try again.", tag="warn"))
                self._set_status_threadsafe("Idle")

        threading.Thread(target=worker, daemon=True).start()

    def _preload_model_async(self) -> None:
        self._sync_settings()

        def worker() -> None:
            ok, msg = self.assistant.voice.preload_model(on_status=self._set_status_threadsafe)
            tag = "system" if ok else "warn"
            self.root.after(0, lambda: self._append_message("System", msg, tag=tag))
            self._set_status_threadsafe("Idle")

        threading.Thread(target=worker, daemon=True).start()

    def _on_close(self) -> None:
        if self.wake_listener.is_running:
            self.wake_listener.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def launch_gui(assistant: VoiceAssistant) -> None:
    """Create and run the desktop GUI."""
    app = KaliAssistantGUI(assistant)
    app.run()
