"""Clean, spacious, draggable bottom-left floating wake HUD for Fox."""

from __future__ import annotations

import math
import queue
import threading
import tkinter as tk
from typing import Callable


# Clean obsidian/slate palette matching the Command Deck
BG = "#0f172a"
CARD_INNER = "#111c33"
BORDER = "#334155"
BORDER_GLOW = "#38bdf8"
CHIP_BG = "#162238"
CHIP_HOVER = "#1e2f4d"
CORE_BG = "#020617"

TEXT = "#f8fafc"
MUTED = "#cbd5e1"
CYAN = "#22d3ee"
CYAN_SOFT = "#67e8f9"
INDIGO = "#818cf8"
INDIGO_SOFT = "#a5b4fc"
ROSE = "#f43f5e"
ROSE_SOFT = "#fda4af"
SKY_SOFT = "#7dd3fc"
EMERALD = "#34d399"
AMBER = "#fbbf24"


class MiniWakeHUD:
    """Thread-safe, draggable, always-on-top dark glass popup anchored bottom-left."""

    def __init__(
        self,
        assistant_name: str = "FOX",
        *,
        on_mic: Callable[[], None] | None = None,
        on_look: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        on_chip: Callable[[str], None] | None = None,
    ) -> None:
        self.assistant_name = assistant_name.upper()
        self.on_mic = on_mic
        self.on_look = on_look
        self.on_stop = on_stop
        self.on_chip = on_chip
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="fox-mini-hud", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._queue.put(("quit", ""))

    def show_status(self, status: str) -> None:
        self._queue.put(("status", status))

    def show_heard(self, text: str) -> None:
        self._queue.put(("heard", text))

    def show_reply(self, text: str) -> None:
        self._queue.put(("reply", text))

    def show_level(self, level: float) -> None:
        self._queue.put(("level", f"{max(0.0, min(1.0, level)):.3f}"))

    def hide(self) -> None:
        self._queue.put(("hide", ""))

    def _run(self) -> None:
        try:
            root = tk.Tk()
        except Exception:
            return

        root.title(f"{self.assistant_name} HUD")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=BORDER_GLOW)
        try:
            root.attributes("-alpha", 0.78)
        except tk.TclError:
            pass

        width, height = 440, 142
        margin_x, margin_y = 20, 54
        sh = root.winfo_screenheight()
        pos = [margin_x, max(10, sh - height - margin_y)]
        root.minsize(width, height)
        root.maxsize(width, height)
        root.geometry(f"{width}x{height}+{pos[0]}+{pos[1]}")

        # Outer 1px glowing border frame
        card = tk.Frame(root, bg=BG, padx=12, pady=10)
        card.pack(fill="both", expand=True, padx=1, pady=1)

        # Drag-to-move support
        drag = {"x": 0, "y": 0}

        def start_drag(event) -> None:
            drag["x"] = event.x_root - root.winfo_x()
            drag["y"] = event.y_root - root.winfo_y()

        def do_drag(event) -> None:
            nx = event.x_root - drag["x"]
            ny = event.y_root - drag["y"]
            pos[0], pos[1] = nx, ny
            root.geometry(f"{width}x{height}+{nx}+{ny}")

        # ── Top Row: Glowing Orb + Status/Text + Ghost Buttons ──
        top_row = tk.Frame(card, bg=BG, cursor="fleur")
        top_row.pack(fill="x")
        top_row.bind("<Button-1>", start_drag)
        top_row.bind("<B1-Motion>", do_drag)

        orb_size = 46
        orb = tk.Canvas(top_row, width=orb_size, height=orb_size, bg=BG, highlightthickness=0, cursor="fleur")
        orb.pack(side="left", padx=(0, 10))
        orb.bind("<Button-1>", start_drag)
        orb.bind("<B1-Motion>", do_drag)

        cx = cy = orb_size / 2
        halo_arcs = [
            orb.create_arc(3, 3, orb_size - 3, orb_size - 3, start=0, extent=120, style="arc", outline=CYAN, width=3.5),
            orb.create_arc(3, 3, orb_size - 3, orb_size - 3, start=120, extent=120, style="arc", outline=INDIGO, width=3.5),
            orb.create_arc(3, 3, orb_size - 3, orb_size - 3, start=240, extent=120, style="arc", outline=ROSE, width=3.5),
        ]
        core_id = orb.create_oval(cx - 14, cy - 14, cx + 14, cy + 14, fill=CORE_BG, outline=BORDER, width=1.2)
        glyph_bars = [
            orb.create_line(cx - 5, cy - 2, cx - 5, cy + 2, fill=CYAN_SOFT, width=2, capstyle="round"),
            orb.create_line(cx, cy - 5, cx, cy + 5, fill=CYAN_SOFT, width=2, capstyle="round"),
            orb.create_line(cx + 5, cy - 3, cx + 5, cy + 3, fill=CYAN_SOFT, width=2, capstyle="round"),
        ]

        # Center column: state + spectrum on top, transcript/reply below
        mid = tk.Frame(top_row, bg=BG, cursor="fleur")
        mid.pack(side="left", fill="both", expand=True, padx=(0, 8))
        mid.bind("<Button-1>", start_drag)
        mid.bind("<B1-Motion>", do_drag)

        state_row = tk.Frame(mid, bg=BG, cursor="fleur")
        state_row.pack(fill="x", pady=(1, 3))
        state_row.bind("<Button-1>", start_drag)
        state_row.bind("<B1-Motion>", do_drag)

        state_lbl = tk.Label(
            state_row,
            text="LISTENING",
            fg=CYAN_SOFT,
            bg=BG,
            font=("DejaVu Sans Mono", 8, "bold"),
            cursor="fleur",
        )
        state_lbl.pack(side="left")
        state_lbl.bind("<Button-1>", start_drag)
        state_lbl.bind("<B1-Motion>", do_drag)

        spec = tk.Canvas(state_row, width=110, height=14, bg=BG, highlightthickness=0)
        spec.pack(side="left", padx=(8, 0))
        wave_line = spec.create_line(0, 7, 110, 7, fill=CYAN_SOFT, width=2.0, smooth=True, capstyle="round")

        text_lbl = tk.Label(
            mid,
            text="“Listening, sir...”",
            fg=TEXT,
            bg=BG,
            font=("DejaVu Sans", 9, "bold"),
            anchor="w",
            justify="left",
            wraplength=248,
            cursor="fleur",
        )
        text_lbl.pack(fill="x")
        text_lbl.bind("<Button-1>", start_drag)
        text_lbl.bind("<B1-Motion>", do_drag)

        # Right side: MIC & Close buttons
        def _tap(cb: Callable[[], None] | None) -> None:
            if cb is not None:
                threading.Thread(target=cb, daemon=True).start()

        btns = tk.Frame(top_row, bg=BG)
        btns.pack(side="right", anchor="center")

        mic_btn = tk.Button(
            btns,
            text="MIC",
            command=lambda: _tap(self.on_mic),
            bg=CHIP_BG,
            fg=CYAN_SOFT,
            activebackground=CHIP_HOVER,
            activeforeground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("DejaVu Sans Mono", 7, "bold"),
            padx=7,
            pady=5,
            cursor="hand2",
        )
        mic_btn.pack(side="left", padx=(0, 5))

        close_btn = tk.Button(
            btns,
            text="×",
            command=lambda: _tap(self.on_stop),
            bg="#1a1f2e",
            fg=MUTED,
            activebackground="#3f1d2e",
            activeforeground=ROSE_SOFT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("DejaVu Sans", 11, "bold"),
            padx=6,
            pady=1,
            cursor="hand2",
        )
        close_btn.pack(side="left")

        # Thin separator
        tk.Frame(card, bg=BORDER, height=1).pack(fill="x", pady=(10, 8))

        # ── Bottom Row: Well-spaced Command Chips ──
        chip_row = tk.Frame(card, bg=BG)
        chip_row.pack(fill="x")

        def _run_chip(cmd: str) -> None:
            if cmd == "__look__" and self.on_look is not None:
                _tap(self.on_look)
            elif self.on_chip is not None:
                _tap(lambda: self.on_chip(cmd))

        for label, cmd in (
            ("Terminal", "open terminal"),
            ("Look at Screen", "__look__"),
            ("Mute PC", "mute"),
        ):
            b = tk.Button(
                chip_row,
                text=label,
                command=lambda c=cmd: _run_chip(c),
                bg=CHIP_BG,
                fg=MUTED,
                activebackground=CHIP_HOVER,
                activeforeground=TEXT,
                relief="flat",
                highlightthickness=1,
                highlightbackground=BORDER,
                font=("DejaVu Sans Mono", 8, "bold"),
                pady=5,
                cursor="hand2",
            )
            b.pack(side="left", expand=True, fill="x", padx=3)

        # State & Animation
        root.withdraw()
        visible = [False]
        active = [True]
        phase = [0.0]
        live_level = [0.0]
        smooth_level = [0.0]
        hide_job: list[str | None] = [None]

        def schedule_hide(delay_ms: int = 6000) -> None:
            if hide_job[0] is not None:
                try:
                    root.after_cancel(hide_job[0])
                except tk.TclError:
                    pass

            def _do_hide() -> None:
                visible[0] = False
                root.withdraw()

            hide_job[0] = root.after(delay_ms, _do_hide)

        def cancel_hide() -> None:
            if hide_job[0] is not None:
                try:
                    root.after_cancel(hide_job[0])
                except tk.TclError:
                    pass
                hide_job[0] = None

        def reveal() -> None:
            if not visible[0]:
                visible[0] = True
                root.deiconify()
            root.geometry(f"{width}x{height}+{pos[0]}+{pos[1]}")
            root.lift()
            root.attributes("-topmost", True)

        def set_line(txt: str, color: str = TEXT) -> None:
            clean = txt.strip().replace("\n", " ")
            if len(clean) > 76:
                clean = clean[:73].rstrip() + "..."
            text_lbl.configure(text=f"“{clean}”", fg=color)

        def animate() -> None:
            if self._stop_event.is_set():
                return
            if visible[0]:
                # Smoothly follow real mic amplitude: straight line when silent, ripples when talking
                smooth_level[0] += (live_level[0] - smooth_level[0]) * 0.35
                lvl = smooth_level[0]
                if lvl < 0.04:
                    spec.coords(wave_line, 0, 7, 110, 7)
                    spec.itemconfig(wave_line, fill=CYAN_SOFT if active[0] else BORDER)
                else:
                    phase[0] += 0.45
                    pts: list[float] = []
                    for i in range(23):
                        px = i * 5
                        env = math.sin((i / 22.0) * math.pi)
                        py = 7 + math.sin(phase[0] + i * 0.75) * (5.8 * lvl * env)
                        pts.extend((px, py))
                    spec.coords(wave_line, *pts)
                    spec.itemconfig(wave_line, fill=EMERALD if lvl > 0.45 else CYAN_SOFT)

                if active[0]:
                    phase[0] += 0.22
                    deg = (phase[0] * 35) % 360
                    for idx, arc in enumerate(halo_arcs):
                        orb.itemconfig(arc, start=(deg + idx * 120) % 360)
                    pulse = 13.0 + (1.3 * max(0.3, lvl)) * math.sin(phase[0] * 0.9)
                    orb.coords(core_id, cx - pulse, cy - pulse, cx + pulse, cy + pulse)
                    for idx, g in enumerate(glyph_bars):
                        gx = cx + (idx - 1) * 5
                        gamp = 2.0 + 4.0 * max(0.15, lvl) * abs(math.sin(phase[0] * 1.3 + idx * 0.8))
                        orb.coords(g, gx, cy - gamp, gx, cy + gamp)
            root.after(40, animate)

        def poll() -> None:
            if self._stop_event.is_set():
                root.destroy()
                return
            try:
                while True:
                    kind, payload = self._queue.get_nowait()
                    if kind == "quit":
                        root.destroy()
                        return
                    if kind == "hide":
                        visible[0] = False
                        root.withdraw()
                        continue
                    if kind == "level":
                        try:
                            live_level[0] = float(payload)
                        except ValueError:
                            pass
                        continue
                    if kind == "status":
                        low = payload.lower()
                        if "wake mode" in low or "idle" in low or "standing by" in low:
                            active[0] = False
                            schedule_hide(3500)
                            continue
                        reveal()
                        cancel_hide()
                        active[0] = True
                        if "transcrib" in low or "process" in low or "think" in low:
                            color = AMBER
                        elif "error" in low or "no speech" in low:
                            color = ROSE_SOFT
                        elif "speak" in low or "welcome" in low:
                            color = EMERALD
                        else:
                            color = CYAN_SOFT
                        state_lbl.configure(text=payload.upper()[:16], fg=color)
                        root.configure(bg=color)
                    elif kind == "heard":
                        reveal()
                        cancel_hide()
                        active[0] = True
                        set_line(payload, TEXT)
                    elif kind == "reply":
                        reveal()
                        active[0] = True
                        state_lbl.configure(text="SPEAKING", fg=EMERALD)
                        root.configure(bg=EMERALD)
                        set_line(payload, MUTED)
                        schedule_hide(6500)
            except queue.Empty:
                pass
            root.after(55, poll)

        root.after(55, poll)
        root.after(45, animate)
        root.mainloop()
