"""Read-only background system explorer and persistent learning memory for Fox."""

from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import platform
import re
import shutil
import subprocess
import threading
from pathlib import Path


PROJECT_LOGS_DIR = Path(__file__).resolve().parent.parent / "logs"
DEFAULT_KNOWLEDGE_FILE = Path(
    os.getenv("KVA_KNOWLEDGE_FILE", str(PROJECT_LOGS_DIR / "knowledge.json"))
).expanduser()
DEFAULT_CONVERSATIONS_FILE = Path(
    os.getenv("KVA_CONVERSATIONS_FILE", str(PROJECT_LOGS_DIR / "conversations.jsonl"))
).expanduser()
DEFAULT_UNIFIED_LOG_FILE = Path(
    os.getenv("KVA_LOG_FILE", str(PROJECT_LOGS_DIR / "fox-unified.log"))
).expanduser()

LEGACY_STATE_DIR = Path("~/.local/state").expanduser()
LEGACY_KNOWLEDGE_FILE = LEGACY_STATE_DIR / "fox-knowledge.json"
LEGACY_LOG_FILE = LEGACY_STATE_DIR / "kali-voice-assistant.log"
LEGACY_NOTES_FILE = LEGACY_STATE_DIR / "fox-notes.txt"

_RETRIEVAL_STOPWORDS: set[str] = {
    "the", "and", "for", "you", "can", "please", "hey", "fox", "sir",
    "what", "how", "are", "that", "this", "with", "from", "your", "have",
    "just", "about", "into", "right", "now", "could", "would",
}

CURATED_TOOLS: tuple[str, ...] = (
    "agy",
    "antigravity",
    "antigravity-ide",
    "nmap",
    "wireshark",
    "tshark",
    "burpsuite",
    "msfconsole",
    "sqlmap",
    "hydra",
    "gobuster",
    "ffuf",
    "nikto",
    "john",
    "hashcat",
    "aircrack-ng",
    "tcpdump",
    "git",
    "docker",
    "python3",
    "node",
    "npm",
    "pnpm",
    "go",
    "cargo",
    "code",
    "google-chrome",
    "firefox-esr",
)

PROJECT_MARKERS: dict[str, str] = {
    "pyproject.toml": "Python",
    "requirements.txt": "Python",
    "manage.py": "Django",
    "package.json": "Node/JS",
    "tsconfig.json": "TypeScript",
    "Cargo.toml": "Rust",
    "go.mod": "Go",
    "composer.json": "PHP",
    "artisan": "Laravel",
    "Dockerfile": "Docker",
    "Makefile": "Make",
}

SKIP_DIR_NAMES: set[str] = {
    ".git",
    ".svn",
    ".hg",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".cache",
    ".local",
    ".config",
    ".mozilla",
    ".ssh",
    ".gnupg",
    ".aws",
    ".kube",
    ".npm",
    ".cargo",
    ".rustup",
    "snap",
}


def _read_git_branch(project_dir: Path) -> str:
    head = project_dir / ".git" / "HEAD"
    try:
        if head.is_file():
            raw = head.read_text(encoding="utf-8", errors="ignore").strip()
            if raw.startswith("ref: refs/heads/"):
                return raw.removeprefix("ref: refs/heads/").strip()
            return raw[:8]
    except OSError:
        pass
    return ""


def _detect_cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    try:
        if cpuinfo.exists():
            for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name") and ":" in line:
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


class SystemKnowledge:
    """Thread-safe read-only system indexer and persistent learning memory."""

    def __init__(
        self,
        path: Path = DEFAULT_KNOWLEDGE_FILE,
        *,
        conversations_path: Path | None = None,
        unified_log_path: Path | None = None,
        search_roots: tuple[Path, ...] | None = None,
    ) -> None:
        self.path = path
        self.conversations_path = conversations_path or (path.parent / "conversations.jsonl")
        self.unified_log_path = unified_log_path or (path.parent / "fox-unified.log")
        home = Path.home()
        self.search_roots = search_roots or (
            home,
            home / "Downloads",
            home / "Documents",
            home / "Desktop",
            home / "Projects",
            home / "workspace",
            home / "dev",
        )
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_failed_phrase: str = ""
        self._last_failed_ts: float = 0.0
        self.data: dict = {
            "updated_at": "",
            "legacy_migrated": False,
            "system": {},
            "tools": [],
            "projects": {},
            "facts": [],
            "app_counts": {},
            "action_counts": {},
            "muted_notifications": [],
            "notif_stats": {},
            "window_habits": {},
            "learned_aliases": {},
            "log_learning_stats": {},
        }
        self._maybe_migrate_legacy_files()
        self._load()
        if self.path == DEFAULT_KNOWLEDGE_FILE and not self.data.get("legacy_migrated"):
            self.consolidate_historical_logs()

    def _maybe_migrate_legacy_files(self) -> None:
        """Move/copy legacy ~/.local/state knowledge and notes into the unified logs/ folder once."""
        if self.path != DEFAULT_KNOWLEDGE_FILE:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists() and LEGACY_KNOWLEDGE_FILE.exists():
                shutil.copy2(LEGACY_KNOWLEDGE_FILE, self.path)
            notes_dst = self.path.parent / "notes.txt"
            if not notes_dst.exists() and LEGACY_NOTES_FILE.exists():
                shutil.copy2(LEGACY_NOTES_FILE, notes_dst)
        except OSError:
            pass

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                with self._lock:
                    for key in (
                        "updated_at",
                        "legacy_migrated",
                        "system",
                        "tools",
                        "projects",
                        "facts",
                        "app_counts",
                        "action_counts",
                        "muted_notifications",
                        "notif_stats",
                        "window_habits",
                        "learned_aliases",
                        "log_learning_stats",
                    ):
                        if key in loaded and type(loaded[key]) is type(self.data[key]):
                            self.data[key] = loaded[key]
        except (OSError, json.JSONDecodeError):
            pass

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                payload = json.dumps(self.data, indent=2) + "\n"
            self.path.write_text(payload, encoding="utf-8")
            return True
        except OSError:
            return False

    def explore_once(self) -> dict:
        """Perform a fast, strictly read-only metadata scan of OS, tools, and user projects."""
        sys_info: dict[str, str | int | float] = {
            "host": platform.node(),
            "os": f"{platform.system()} {platform.release()}",
            "cpu": _detect_cpu_model(),
            "cores": os.cpu_count() or 1,
            "desktop": os.environ.get("XDG_CURRENT_DESKTOP", "") or os.environ.get("DESKTOP_SESSION", ""),
        }
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            try:
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("MemTotal:"):
                        kb = int(line.split()[1])
                        sys_info["ram_gib"] = round(kb / 1048576, 1)
                        break
            except (OSError, ValueError, IndexError):
                pass
        try:
            du = shutil.disk_usage("/")
            sys_info["disk_total_gib"] = round(du.total / (1024**3), 1)
            sys_info["disk_free_gib"] = round(du.free / (1024**3), 1)
        except OSError:
            pass

        # Discover installed tools (including ~/.local/bin/agy)
        extra_paths = f"{os.environ.get('PATH', '')}:{Path.home() / '.local/bin'}:{Path.home() / '.gemini/bin'}"
        tools: list[str] = []
        for tool in CURATED_TOOLS:
            if shutil.which(tool, path=extra_paths):
                tools.append(tool)

        # Shallow, privacy-safe project discovery (metadata only — never reads source/env contents)
        projects: dict[str, dict] = {}
        seen_dirs: set[Path] = set()
        for root in self.search_roots:
            if not root.exists() or not root.is_dir():
                continue
            candidates: list[Path] = []
            try:
                for child in root.iterdir():
                    if not child.is_dir() or child.name.startswith(".") or child.name in SKIP_DIR_NAMES:
                        continue
                    candidates.append(child)
                    # Check 1 level deeper inside project container folders (not directly under ~)
                    if root != Path.home() and len(candidates) < 80:
                        try:
                            for sub in child.iterdir():
                                if sub.is_dir() and not sub.name.startswith(".") and sub.name not in SKIP_DIR_NAMES:
                                    candidates.append(sub)
                        except OSError:
                            pass
            except OSError:
                continue

            for cand in candidates:
                if len(projects) >= 60:
                    break
                try:
                    resolved = cand.resolve()
                except OSError:
                    continue
                if resolved in seen_dirs:
                    continue
                seen_dirs.add(resolved)

                has_git = (cand / ".git").exists()
                stacks: list[str] = []
                for marker, label in PROJECT_MARKERS.items():
                    if (cand / marker).exists() and label not in stacks:
                        stacks.append(label)
                if not has_git and not stacks:
                    continue
                branch = _read_git_branch(cand) if has_git else ""
                key = cand.name.lower()
                projects[key] = {
                    "name": cand.name,
                    "path": str(cand),
                    "stack": stacks or (["Git"] if has_git else []),
                    "branch": branch,
                }

        stamp = dt.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.data["updated_at"] = stamp
            self.data["system"] = sys_info
            self.data["tools"] = tools
            self.data["projects"] = projects
        self.save()
        return {
            "tools_count": len(tools),
            "projects_count": len(projects),
            "updated_at": stamp,
        }

    def start_background_explorer(self, interval_sec: float = 900.0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()

        def _loop() -> None:
            try:
                self.explore_once()
                self.learn_from_logs()
            except Exception:
                pass
            while not self._stop_event.wait(interval_sec):
                try:
                    self.explore_once()
                    self.learn_from_logs()
                except Exception:
                    pass

        self._thread = threading.Thread(target=_loop, name="fox-system-explorer", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def learn_fact(self, fact: str) -> bool:
        cleaned = re.sub(r"\s+", " ", fact.strip())
        if not cleaned or len(cleaned) < 3:
            return False
        # Never persist obvious secret patterns
        if re.search(r"(api[_-]?key|password|secret|token)\s*[:=]", cleaned, re.IGNORECASE):
            return False
        with self._lock:
            facts: list[str] = self.data["facts"]
            low_existing = {f.lower() for f in facts}
            if cleaned.lower() in low_existing:
                return True
            facts.append(cleaned[:220])
            if len(facts) > 80:
                self.data["facts"] = facts[-80:]
        return self.save()

    def forget_fact(self, query: str) -> int:
        q = query.strip().lower()
        if not q:
            return 0
        with self._lock:
            before = len(self.data["facts"])
            self.data["facts"] = [f for f in self.data["facts"] if q not in f.lower()]
            removed = before - len(self.data["facts"])
        if removed:
            self.save()
        return removed

    def list_facts(self) -> list[str]:
        with self._lock:
            return list(self.data["facts"])

    def record_usage(self, action: str, target: str = "") -> None:
        with self._lock:
            ac: dict[str, int] = self.data["action_counts"]
            ac[action] = int(ac.get(action, 0)) + 1
            if target:
                tkey = target.strip().lower()[:50]
                apc: dict[str, int] = self.data["app_counts"]
                apc[tkey] = int(apc.get(tkey, 0)) + 1
        self.save()

    @staticmethod
    def _clean_notif_key(raw: str) -> str:
        s = re.sub(r"^\(\d+\)\s*", "", (raw or "").strip().lower())
        s = re.sub(r"^https?://", "", s).strip("/")
        return re.sub(r"\s+", " ", s)[:80]

    def is_notification_muted(self, app: str, summary: str) -> bool:
        app_k = self._clean_notif_key(app)
        sum_k = self._clean_notif_key(summary)
        with self._lock:
            muted: list[str] = list(self.data.get("muted_notifications", []))
        for item in muted:
            m = item.strip().lower()
            if not m:
                continue
            if m in (app_k, sum_k) or (len(m) >= 3 and (m in sum_k or m in app_k)):
                return True
        return False

    def mute_notification_source(self, source: str) -> bool:
        key = self._clean_notif_key(source)
        if not key or len(key) < 2:
            return False
        with self._lock:
            muted: list[str] = self.data["muted_notifications"]
            if key not in muted:
                muted.append(key)
        return self.save()

    def unmute_notification_source(self, source: str) -> int:
        key = self._clean_notif_key(source)
        if not key:
            return 0
        with self._lock:
            muted: list[str] = self.data["muted_notifications"]
            before = len(muted)
            self.data["muted_notifications"] = [m for m in muted if key not in m and m not in key]
            removed = before - len(self.data["muted_notifications"])
            stats: dict[str, dict] = self.data["notif_stats"]
            for sk, entry in stats.items():
                if (key in sk or sk in key) and isinstance(entry, dict):
                    entry["ignore_streak"] = 0
        if removed:
            self.save()
        return removed

    def record_notification_outcome(self, app: str, summary: str, *, was_read: bool) -> bool:
        """Learn from user's notification response; returns True if source was newly auto-muted."""
        key = self._clean_notif_key(summary) or self._clean_notif_key(app)
        if not key:
            return False
        auto_muted = False
        with self._lock:
            stats: dict[str, dict] = self.data["notif_stats"]
            entry = stats.get(key)
            if not isinstance(entry, dict):
                entry = {"read": 0, "ignored": 0, "ignore_streak": 0}
                stats[key] = entry
            if was_read:
                entry["read"] = int(entry.get("read", 0)) + 1
                entry["ignore_streak"] = 0
            else:
                entry["ignored"] = int(entry.get("ignored", 0)) + 1
                entry["ignore_streak"] = int(entry.get("ignore_streak", 0)) + 1
                if entry["ignore_streak"] >= 3:
                    muted: list[str] = self.data["muted_notifications"]
                    if key not in muted:
                        muted.append(key)
                        auto_muted = True
        self.save()
        if auto_muted:
            self.learn_fact(f"Auto-silenced voice notifications from '{summary or app}' after being ignored 3 times.")
        return auto_muted

    def record_active_window(self, title: str) -> None:
        """Passively learn high-level app/workspace habits without storing private message text."""
        raw = (title or "").strip()
        if not raw:
            return
        low = raw.lower()
        label = ""
        known_Map = (
            ("whatsapp", "WhatsApp Web"),
            ("antigravity", "Antigravity IDE"),
            ("visual studio code", "VS Code"),
            ("youtube", "YouTube"),
            ("github", "GitHub"),
            ("gmail", "Gmail"),
            ("instagram", "Instagram"),
            ("telegram", "Telegram"),
            ("discord", "Discord"),
            ("wireshark", "Wireshark"),
            ("burp", "Burp Suite"),
            ("terminal", "Terminal"),
            ("qterminal", "Terminal"),
            ("google chrome", "Google Chrome"),
            ("firefox", "Firefox"),
        )
        for needle, friendly in known_Map:
            if needle in low:
                label = friendly
                break
        if not label:
            with self._lock:
                for pkey, pinfo in self.data.get("projects", {}).items():
                    if len(pkey) >= 3 and pkey in low:
                        label = f"Project: {pinfo.get('name', pkey)}"
                        break
        if not label:
            return
        with self._lock:
            wh: dict[str, int] = self.data["window_habits"]
            wh[label] = int(wh.get(label, 0)) + 1
        self.save()

    def resolve_project_path(self, query: str) -> Path | None:
        """Resolve a spoken project/folder name (e.g. 'sankara pos') to a discovered path."""
        raw = query.strip().strip("\"'")
        if not raw:
            return None
        direct = Path(raw).expanduser()
        if direct.exists():
            return direct

        norm = re.sub(r"[\s_-]+", "-", raw.lower()).strip("-")
        with self._lock:
            projects: dict[str, dict] = dict(self.data.get("projects", {}))
        if not projects:
            self.explore_once()
            with self._lock:
                projects = dict(self.data.get("projects", {}))

        norm_map = {re.sub(r"[\s_-]+", "-", k): info["path"] for k, info in projects.items()}
        if norm in norm_map:
            return Path(norm_map[norm])
        for k_norm, p_str in norm_map.items():
            if norm in k_norm or k_norm in norm:
                return Path(p_str)
        matches = difflib.get_close_matches(norm, list(norm_map.keys()), n=1, cutoff=0.55)
        if matches:
            return Path(norm_map[matches[0]])
        return None

    def summary_report(self) -> str:
        """Human-readable summary for 'what have you learned' / 'explore system'."""
        with self._lock:
            sys_info = dict(self.data.get("system", {}))
            tools = list(self.data.get("tools", []))
            projects = dict(self.data.get("projects", {}))
            facts = list(self.data.get("facts", []))
            apps = dict(self.data.get("app_counts", {}))
            habits = dict(self.data.get("window_habits", {}))
            muted = list(self.data.get("muted_notifications", []))

        lines: list[str] = []
        if sys_info:
            cpu = sys_info.get("cpu", "unknown CPU")
            ram = sys_info.get("ram_gib", "?")
            free = sys_info.get("disk_free_gib", "?")
            lines.append(f"System: {cpu} ({sys_info.get('cores', '?')} cores), {ram} GiB RAM, {free} GiB free disk.")
        if tools:
            lines.append(f"Installed tools ({len(tools)}): {', '.join(tools[:16])}" + ("..." if len(tools) > 16 else ""))
        if projects:
            proj_items = [
                f"{p['name']} ({'/'.join(p['stack'][:2])})" if p.get("stack") else p["name"]
                for p in list(projects.values())[:10]
            ]
            lines.append(f"Discovered projects ({len(projects)}): {', '.join(proj_items)}")
        if apps:
            top_apps = sorted(apps.items(), key=lambda kv: kv[1], reverse=True)[:5]
            lines.append("Most used apps/targets: " + ", ".join(f"{k} ({v})" for k, v in top_apps))
        if habits:
            top_habits = sorted(habits.items(), key=lambda kv: kv[1], reverse=True)[:5]
            lines.append("Observed workspace habits: " + ", ".join(f"{k} ({v})" for k, v in top_habits))
        if muted:
            lines.append("Auto-muted notification sources: " + ", ".join(muted[:10]))
        if facts:
            lines.append("Learned facts & preferences:\n" + "\n".join(f"- {f}" for f in facts[-10:]))
        with self._lock:
            aliases = dict(self.data.get("learned_aliases", {}))
            lstats = dict(self.data.get("log_learning_stats", {}))
        if lstats.get("turns_analyzed"):
            lines.append(
                f"Conversation log memory ({self.conversations_path.name}): "
                f"{lstats.get('turns_analyzed', 0)} turns analyzed, "
                f"{len(aliases)} learned phrase correction(s)."
            )
        if not lines:
            return "Still indexing your system, sir — say 'explore my system' to scan right now."
        return "\n".join(lines)

    def prompt_context(self, query: str = "") -> str:
        """Compact high-signal block injected into Gemini/Ollama system context."""
        with self._lock:
            tools = list(self.data.get("tools", []))
            projects = dict(self.data.get("projects", {}))
            facts = list(self.data.get("facts", []))
            apps = dict(self.data.get("app_counts", {}))
            habits = dict(self.data.get("window_habits", {}))
            muted = list(self.data.get("muted_notifications", []))

        parts: list[str] = []
        if tools:
            parts.append("Available tools: " + ", ".join(tools[:22]))
        if projects:
            p_strs = [f"{p['name']}={p['path']}" for p in list(projects.values())[:12]]
            parts.append("Known user projects: " + "; ".join(p_strs))
        if apps:
            top_apps = [k for k, _ in sorted(apps.items(), key=lambda kv: kv[1], reverse=True)[:5]]
            parts.append("Frequent user targets: " + ", ".join(top_apps))
        if habits:
            top_h = [k for k, _ in sorted(habits.items(), key=lambda kv: kv[1], reverse=True)[:5]]
            parts.append("User workspace habits: " + ", ".join(top_h))
        if muted:
            parts.append("Muted notification sources: " + ", ".join(muted[:8]))
        if facts:
            parts.append("Learned user facts: " + " | ".join(facts[-8:]))
        if query:
            similar = self.retrieve_similar_turns(query, limit=3)
            if similar:
                ex_lines = [
                    f"  * '{t['user']}' -> {t['action']}({json.dumps(t.get('args', {}))}): {str(t.get('reply', ''))[:110]}"
                    for t in similar
                ]
                parts.append("Relevant past conversations from logs:\n" + "\n".join(ex_lines))
        return "\n".join(parts)

    # ── Unified Logging, Historical Consolidation & Self-Learning ───────────

    @staticmethod
    def _norm_phrase(text: str) -> str:
        s = re.sub(r"^(?:hey|ok|okay|hi)\s+(?:fox|kali|box|folks)[\s,.:;!?-]*", "", (text or "").strip(), flags=re.IGNORECASE)
        s = re.sub(r"[^a-z0-9\s-]", " ", s.lower())
        return re.sub(r"\s+", " ", s).strip()

    @staticmethod
    def _is_noise_or_echo_turn(user_text: str) -> bool:
        low = (user_text or "").lower()
        if not low or len(low) < 2:
            return True
        # Filter past speaker self-echo artifacts so Fox never learns garbage from old logs
        echo_markers = ("engine config", "name resolution", "minus freak", "anything else you need, sir")
        if any(m in low for m in echo_markers):
            return True
        return len(low.split()) > 28

    def append_unified_log(self, category: str, message: str) -> None:
        """Write every Fox event, transcript, reply, and error into one unified log file."""
        clean_msg = (message or "").rstrip()
        if not clean_msg:
            return
        stamp = dt.datetime.now().isoformat(timespec="seconds")
        cat = (category or "INFO").upper()
        try:
            self.unified_log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_lock:
                with self.unified_log_path.open("a", encoding="utf-8") as fh:
                    for ln in clean_msg.splitlines():
                        fh.write(f"[{stamp}] [{cat}] {ln}\n")
        except OSError:
            pass

    def append_conversation_turn(
        self,
        *,
        user_text: str,
        action: str,
        args: dict | None = None,
        ok: bool = True,
        reply: str = "",
        source: str = "voice",
        latency_ms: int = 0,
    ) -> None:
        """Append a structured turn to logs/conversations.jsonl and learn live corrections."""
        cleaned_user = (user_text or "").strip()
        if not cleaned_user:
            return
        now_mono = dt.datetime.now().timestamp()
        record = {
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
            "source": source,
            "user": cleaned_user,
            "action": action,
            "args": args or {},
            "ok": bool(ok),
            "reply": re.sub(r"\s+", " ", (reply or "").strip())[:260],
            "ms": int(latency_ms),
        }
        try:
            self.conversations_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_lock:
                with self.conversations_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass

        # Live correction learning: if previous short phrase failed and user immediately succeeded with a concrete action
        norm = self._norm_phrase(cleaned_user)
        if not ok or action == "unmatched":
            if not self._is_noise_or_echo_turn(cleaned_user) and 1 <= len(norm.split()) <= 7:
                self._last_failed_phrase = norm
                self._last_failed_ts = now_mono
        else:
            if (
                self._last_failed_phrase
                and (now_mono - self._last_failed_ts) <= 75.0
                and action not in ("answer", "unmatched", "run_shell")
                and self._last_failed_phrase != norm
            ):
                # Only bind alias when phrases share phonetic similarity (e.g. STT mishearing recovery)
                sim = difflib.SequenceMatcher(None, self._last_failed_phrase, norm).ratio()
                if sim >= 0.52:
                    self.learn_phrase_alias(self._last_failed_phrase, action, args or {})
            self._last_failed_phrase = ""

    def learn_phrase_alias(self, phrase: str, action: str, args: dict | None = None) -> bool:
        norm = self._norm_phrase(phrase)
        if not norm or len(norm) < 3 or not action or action in ("unmatched",):
            return False
        with self._lock:
            aliases: dict[str, dict] = self.data["learned_aliases"]
            aliases[norm] = {"action": action, "args": dict(args or {})}
            if len(aliases) > 150:
                oldest = list(aliases.keys())[0]
                aliases.pop(oldest, None)
        return self.save()

    def match_learned_alias(self, text: str) -> dict | None:
        """Return a learned {'action': ..., 'args': ...} mapping if text matches a learned log correction."""
        norm = self._norm_phrase(text)
        if not norm:
            return None
        with self._lock:
            aliases: dict[str, dict] = dict(self.data.get("learned_aliases", {}))
        if not aliases:
            return None
        if norm in aliases:
            return dict(aliases[norm])
        close = difflib.get_close_matches(norm, list(aliases.keys()), n=1, cutoff=0.86)
        if close:
            return dict(aliases[close[0]])
        return None

    def consolidate_historical_logs(self) -> dict:
        """Import scattered historical logs (~/.local/state + journalctl) into the unified logs/ folder."""
        self.unified_log_path.parent.mkdir(parents=True, exist_ok=True)
        imported_lines = 0
        imported_turns = 0

        # 1) Consolidate legacy state log + saved GUI logs into fox-unified.log & conversations.jsonl
        legacy_files: list[Path] = []
        if LEGACY_LOG_FILE.exists():
            legacy_files.append(LEGACY_LOG_FILE)
        if LEGACY_STATE_DIR.exists():
            legacy_files.extend(sorted(LEGACY_STATE_DIR.glob("fox-*.log")))

        pending_ts = ""
        pending_input = ""
        turn_records: list[dict] = []
        unified_chunks: list[str] = []

        for lfile in legacy_files:
            try:
                raw_lines = lfile.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for ln in raw_lines:
                if not ln.strip():
                    continue
                unified_chunks.append(ln)
                imported_lines += 1
                m_in = re.match(r"^\[([^\]]+)\]\s+INPUT:\s+(.+)$", ln)
                if m_in:
                    pending_ts, pending_input = m_in.group(1), m_in.group(2).strip()
                    continue
                m_un = re.match(r"^\[([^\]]+)\]\s+UNMATCHED:\s+(.+)$", ln)
                if m_un:
                    u_txt = m_un.group(2).strip()
                    if not self._is_noise_or_echo_turn(u_txt):
                        turn_records.append(
                            {
                                "ts": m_un.group(1),
                                "source": "history",
                                "user": u_txt,
                                "action": "unmatched",
                                "args": {},
                                "ok": False,
                                "reply": "",
                                "ms": 0,
                            }
                        )
                    pending_input = ""
                    continue
                m_act = re.match(r"^\[([^\]]+)\]\s+ACTION:\s+([a-zA-Z0-9_]+)\s+(\{.*\})\s+->\s+ok=(True|False)$", ln)
                if m_act and pending_input:
                    act_name = m_act.group(2)
                    ok_val = m_act.group(4) == "True"
                    parsed_args: dict = {}
                    try:
                        import ast

                        ev = ast.literal_eval(m_act.group(3))
                        if isinstance(ev, dict):
                            parsed_args = ev
                    except Exception:
                        parsed_args = {}
                    if not self._is_noise_or_echo_turn(pending_input):
                        reply_txt = str(parsed_args.get("text", ""))[:240] if act_name == "answer" else ""
                        turn_records.append(
                            {
                                "ts": pending_ts or m_act.group(1),
                                "source": "history",
                                "user": pending_input,
                                "action": act_name,
                                "args": {} if act_name == "answer" else parsed_args,
                                "ok": ok_val,
                                "reply": reply_txt,
                                "ms": 0,
                            }
                        )
                    pending_input = ""

        # 2) Snapshot recent systemd journal history into fox-unified.log as well
        if shutil.which("journalctl"):
            try:
                jproc = subprocess.run(
                    ["journalctl", "--user", "-u", "fox-voice-assistant.service", "-n", "400", "--no-pager"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if jproc.returncode == 0 and jproc.stdout.strip():
                    for jln in jproc.stdout.splitlines():
                        if any(tag in jln for tag in ("[Heard]", "[Fox]", "[Wake]", "[Notification]", "[Barge-in]")):
                            unified_chunks.append(f"[JOURNAL] {jln.strip()}")
                            imported_lines += 1
            except Exception:
                pass

        try:
            if unified_chunks and not self.unified_log_path.exists():
                self.unified_log_path.write_text("\n".join(unified_chunks) + "\n", encoding="utf-8")
            if turn_records and not self.conversations_path.exists():
                with self.conversations_path.open("w", encoding="utf-8") as fh:
                    for rec in turn_records:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                imported_turns = len(turn_records)
        except OSError:
            pass

        with self._lock:
            self.data["legacy_migrated"] = True
        self.save()
        self.learn_from_logs()
        return {"imported_lines": imported_lines, "imported_turns": imported_turns}

    def _read_conversation_turns(self, max_turns: int = 500) -> list[dict]:
        if not self.conversations_path.exists():
            return []
        try:
            with self._log_lock:
                lines = self.conversations_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        turns: list[dict] = []
        for ln in lines[-max_turns:]:
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict) and obj.get("user"):
                    turns.append(obj)
            except json.JSONDecodeError:
                continue
        return turns

    def learn_from_logs(self) -> dict:
        """Analyze logs/conversations.jsonl to mine corrections, STT mishearings, and usage stats."""
        turns = self._read_conversation_turns(max_turns=800)
        total = len(turns)
        ok_count = 0
        fail_count = 0
        newly_learned = 0

        for idx, turn in enumerate(turns):
            u_txt = str(turn.get("user") or "").strip()
            act = str(turn.get("action") or "")
            is_ok = bool(turn.get("ok")) and act != "unmatched"
            if is_ok:
                ok_count += 1
            else:
                fail_count += 1

            if self._is_noise_or_echo_turn(u_txt):
                continue

            # Mine user corrections ("I'm not talking about X, I'm talking about Y") or adjacent retry pairs
            if not is_ok and idx + 1 < total:
                nxt = turns[idx + 1]
                nxt_ok = bool(nxt.get("ok")) and nxt.get("action") not in ("unmatched", "answer", "run_shell")
                nxt_user = str(nxt.get("user") or "").strip()
                if nxt_ok and not self._is_noise_or_echo_turn(nxt_user):
                    u_norm = self._norm_phrase(u_txt)
                    n_norm = self._norm_phrase(nxt_user)
                    if (
                        1 <= len(u_norm.split()) <= 7
                        and u_norm != n_norm
                        and difflib.SequenceMatcher(None, u_norm, n_norm).ratio() >= 0.52
                    ):
                        with self._lock:
                            aliases = self.data["learned_aliases"]
                            if u_norm not in aliases:
                                aliases[u_norm] = {
                                    "action": str(nxt["action"]),
                                    "args": dict(nxt.get("args") or {}),
                                }
                                newly_learned += 1

            m_corr = re.search(
                r"\b(?:not talking about .+ talking about|i meant|i said)\s+([a-zA-Z0-9_-]+(?:\s+[a-zA-Z0-9_-]+)?)",
                u_txt,
                re.IGNORECASE,
            )
            if m_corr:
                topic = m_corr.group(1).strip()
                self.learn_fact(f"Clarified frequent voice topic: '{topic}'.")

        stats = {
            "turns_analyzed": total,
            "success_turns": ok_count,
            "failed_turns": fail_count,
            "aliases_total": len(self.data.get("learned_aliases", {})),
            "newly_learned": newly_learned,
            "last_analyzed": dt.datetime.now().isoformat(timespec="seconds"),
        }
        with self._lock:
            self.data["log_learning_stats"] = stats
        self.save()
        return stats

    def retrieve_similar_turns(self, query: str, *, limit: int = 3) -> list[dict]:
        """Retrieve top relevant past successful turns from logs/conversations.jsonl as few-shot memory."""
        q_norm = self._norm_phrase(query)
        if not q_norm:
            return []
        q_tokens = {w for w in q_norm.split() if len(w) >= 3 and w not in _RETRIEVAL_STOPWORDS}
        turns = self._read_conversation_turns(max_turns=350)
        if not turns:
            return []

        scored: list[tuple[float, dict]] = []
        seen_users: set[str] = {q_norm}
        for turn in reversed(turns):
            if not turn.get("ok") or turn.get("action") == "unmatched":
                continue
            u_raw = str(turn.get("user") or "")
            if self._is_noise_or_echo_turn(u_raw):
                continue
            u_norm = self._norm_phrase(u_raw)
            if not u_norm or u_norm in seen_users:
                continue
            u_tokens = {w for w in u_norm.split() if len(w) >= 3 and w not in _RETRIEVAL_STOPWORDS}
            jacc = (len(q_tokens & u_tokens) / max(1, len(q_tokens | u_tokens))) if (q_tokens and u_tokens) else 0.0
            seq = difflib.SequenceMatcher(None, q_norm, u_norm).ratio()
            score = 0.55 * jacc + 0.45 * seq
            if score >= 0.36:
                seen_users.add(u_norm)
                scored.append((score, turn))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [item[1] for item in scored[:limit]]

    def self_diagnostic_report(
        self,
        *,
        ollama_models: list[str] | None = None,
        whisper_cached: bool = False,
        piper_ready: bool = False,
    ) -> str:
        """Audit unified logs, offline AI stack readiness, and self-learning progress."""
        stats = self.learn_from_logs()
        total = stats["turns_analyzed"]
        ok_n = stats["success_turns"]
        rate = f"{(ok_n / total * 100):.0f}%" if total > 0 else "N/A"
        models = ollama_models or []
        offline_llm = f"ONLINE ({', '.join(models[:3])})" if models else "NOT LOADED (run `ollama pull qwen2.5:3b`)"
        offline_stt = "READY (faster-whisper cached)" if whisper_cached else "NOT CACHED"
        offline_tts = "READY (Piper neural)" if piper_ready else "FALLBACK (espeak-ng)"

        lines = [
            f"Self-inspection complete, sir. All logs are unified in {self.path.parent}:",
            f"- Conversation memory: {total} turns logged ({rate} success rate), {stats['aliases_total']} learned phrase correction(s).",
            f"- Offline Brain (Ollama): {offline_llm} | Offline Ears: {offline_stt} | Offline Voice: {offline_tts}.",
            f"- Indexed workspace: {len(self.data.get('projects', {}))} projects and {len(self.data.get('facts', []))} learned facts.",
        ]
        return "\n".join(lines)
