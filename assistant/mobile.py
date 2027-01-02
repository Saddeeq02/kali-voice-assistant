"""PIN-protected mobile web remote (PWA) for controlling Fox on Kali from a phone."""

from __future__ import annotations

import datetime as dt
import json
import secrets
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import urlparse

from assistant.core import VoiceAssistant
from assistant.safety import RiskLevel, classify_action
from assistant.telemetry import read_system_telemetry


FOX_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <rect width="64" height="64" rx="14" fill="#080c12"/>
  <polygon points="10,10 24,25 15,32" fill="#0c4257" stroke="#00d4ff" stroke-width="2.5"/>
  <polygon points="54,10 40,25 49,32" fill="#0c4257" stroke="#00d4ff" stroke-width="2.5"/>
  <polygon points="15,32 32,20 49,32 32,54" fill="#102536" stroke="#00d4ff" stroke-width="2.5"/>
  <circle cx="24" cy="34" r="2.8" fill="#00e676"/>
  <circle cx="40" cy="34" r="2.8" fill="#00e676"/>
  <polygon points="29,45 35,45 32,50" fill="#e6eef6"/>
</svg>"""


MOBILE_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no" />
  <meta name="theme-color" content="#080c12" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <link rel="manifest" href="/manifest.json" />
  <link rel="icon" href="/icon.svg" type="image/svg+xml" />
  <title>FOX // Mobile Deck</title>
  <style>
    :root {
      --bg: #080c12;
      --panel: #0e1520;
      --panel-alt: #131c29;
      --input: #0b111a;
      --border: #1e2d40;
      --text: #e6eef6;
      --muted: #7b90a6;
      --dim: #4d6175;
      --cyan: #00d4ff;
      --cyan-dim: #0c4257;
      --emerald: #00e676;
      --emerald-dim: #0f3d28;
      --amber: #ffb300;
      --crimson: #ff4d5a;
      --crimson-dim: #47181f;
      --violet: #b388ff;
    }
    * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
    html, body {
      margin: 0; padding: 0; height: 100%;
      background: var(--bg); color: var(--text);
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "DejaVu Sans Mono", monospace;
    }
    .app {
      display: flex; flex-direction: column;
      height: 100dvh; max-width: 680px; margin: 0 auto;
    }
    /* Header */
    header {
      display: flex; align-items: center; justify-content: space-between;
      padding: 10px 12px; background: var(--panel);
      border-bottom: 1px solid var(--cyan);
      gap: 8px;
    }
    .brand { display: flex; align-items: center; gap: 9px; }
    .brand img { width: 32px; height: 32px; border-radius: 7px; }
    .title { font-size: 14px; font-weight: 800; letter-spacing: 0.6px; }
    .sub { font-size: 9px; color: var(--muted); letter-spacing: 0.8px; }
    .pill {
      display: flex; align-items: center; gap: 6px;
      padding: 5px 9px; border-radius: 999px;
      background: var(--input); border: 1px solid var(--border);
      font-size: 10px; font-weight: 700;
    }
    .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--emerald); }
    .dot.listen { background: var(--cyan); box-shadow: 0 0 8px var(--cyan); }
    .dot.err { background: var(--crimson); }
    /* Telemetry strip */
    .telemetry {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px;
      padding: 8px 10px; background: var(--bg);
    }
    .metric {
      background: var(--panel); border: 1px solid var(--border);
      border-radius: 7px; padding: 6px 7px;
    }
    .m-lbl { font-size: 9px; color: var(--muted); font-weight: 700; }
    .m-val { font-size: 12px; font-weight: 800; margin-top: 2px; color: var(--cyan); }
    .m-bar { height: 3px; background: var(--input); border-radius: 2px; margin-top: 4px; overflow: hidden; }
    .m-fill { height: 100%; background: var(--cyan); width: 0%; transition: width .35s ease; }
    /* Tabs */
    .tabs {
      display: flex; align-items: center;
      margin: 0 10px; background: var(--panel-alt);
      border: 1px solid var(--border); border-bottom: none;
      border-radius: 8px 8px 0 0; overflow: hidden;
    }
    .tab-btn {
      flex: 1; background: transparent; color: var(--muted);
      border: none; padding: 9px 6px; font: inherit; font-size: 11px; font-weight: 700;
      cursor: pointer;
    }
    .tab-btn.active { background: var(--panel); color: var(--cyan); border-bottom: 2px solid var(--cyan); }
    /* Log Area */
    .log-wrap {
      flex: 1; margin: 0 10px; background: var(--input);
      border: 1px solid var(--border); border-radius: 0 0 8px 8px;
      overflow-y: auto; padding: 10px; font-size: 12px; line-height: 1.45;
      min-height: 120px;
    }
    .msg { margin-bottom: 9px; white-space: pre-wrap; word-break: break-word; }
    .msg .ts { color: var(--dim); font-size: 10px; }
    .msg .tag-you { color: var(--cyan); font-weight: 700; }
    .msg .tag-voice { color: var(--violet); font-weight: 700; }
    .msg .tag-fox { color: var(--emerald); font-weight: 700; }
    .msg .tag-err { color: var(--crimson); font-weight: 700; }
    .msg .tag-sys { color: var(--amber); font-weight: 700; }
    .ev-row {
      display: flex; justify-content: space-between; gap: 6px;
      padding: 6px 4px; border-bottom: 1px solid #16202e; font-size: 11px;
    }
    .ev-ok { color: var(--emerald); }
    .ev-err { color: var(--crimson); }
    .ev-warn { color: var(--amber); }
    /* Quick Ops */
    .ops {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px;
      padding: 8px 10px 4px;
    }
    .op-btn {
      background: var(--panel); color: var(--text);
      border: 1px solid var(--border); border-radius: 7px;
      padding: 9px 4px; font: inherit; font-size: 10px; font-weight: 700;
      cursor: pointer;
    }
    .op-btn:active { background: var(--cyan-dim); color: var(--cyan); border-color: var(--cyan); }
    /* Voice + Controls */
    .voice-bar {
      display: flex; align-items: center; gap: 8px; padding: 6px 10px;
    }
    .ptt-btn {
      flex: 1; padding: 13px; border-radius: 10px;
      border: 1px solid var(--cyan); background: var(--cyan);
      color: #04131c; font: inherit; font-size: 13px; font-weight: 800;
      letter-spacing: 0.4px; cursor: pointer;
    }
    .ptt-btn.listening {
      background: var(--crimson-dim); color: var(--crimson);
      border-color: var(--crimson); animation: pulse 1.1s infinite;
    }
    @keyframes pulse {
      0%, 100% { box-shadow: 0 0 0 0 rgba(255,77,90,0.5); }
      50% { box-shadow: 0 0 0 8px rgba(255,77,90,0); }
    }
    .tts-btn {
      padding: 13px 12px; border-radius: 10px;
      border: 1px solid var(--border); background: var(--panel);
      color: var(--muted); font: inherit; font-size: 11px; font-weight: 700;
      cursor: pointer;
    }
    .tts-btn.on { color: var(--emerald); border-color: var(--emerald); background: var(--emerald-dim); }
    /* Input Row */
    .input-row {
      display: flex; gap: 6px; padding: 4px 10px 12px;
    }
    .cmd-box {
      flex: 1; display: flex; align-items: center;
      background: var(--input); border: 1px solid var(--cyan);
      border-radius: 9px; padding-left: 10px;
    }
    .prompt { color: var(--cyan); font-weight: 700; font-size: 12px; margin-right: 6px; }
    .cmd-box input {
      flex: 1; background: transparent; border: none; outline: none;
      color: var(--text); font: inherit; font-size: 13px; padding: 11px 4px;
    }
    .send-btn {
      background: var(--cyan-dim); color: var(--cyan);
      border: 1px solid var(--cyan); border-radius: 9px;
      padding: 0 16px; font: inherit; font-size: 12px; font-weight: 800;
      cursor: pointer;
    }
    /* Overlays */
    .overlay {
      position: fixed; inset: 0; background: rgba(4, 7, 11, 0.92);
      display: flex; align-items: center; justify-content: center;
      padding: 18px; z-index: 50;
    }
    .overlay.hidden { display: none; }
    .card {
      width: 100%; max-width: 360px; background: var(--panel);
      border: 1px solid var(--cyan); border-radius: 12px; padding: 18px;
      text-align: center;
    }
    .card.danger { border-color: var(--crimson); }
    .card h2 { margin: 0 0 6px; font-size: 16px; letter-spacing: 0.5px; }
    .card p { margin: 0 0 14px; font-size: 12px; color: var(--muted); line-height: 1.4; }
    .pin-input {
      width: 100%; text-align: center; font: inherit; font-size: 22px;
      letter-spacing: 8px; padding: 10px; border-radius: 8px;
      background: var(--input); border: 1px solid var(--border); color: var(--cyan);
      outline: none; margin-bottom: 12px;
    }
    .card-btns { display: flex; gap: 8px; }
    .card-btns button {
      flex: 1; padding: 11px; border-radius: 8px; font: inherit;
      font-size: 12px; font-weight: 800; cursor: pointer;
    }
    .btn-primary { background: var(--cyan); color: #04131c; border: none; }
    .btn-abort { background: var(--panel-alt); color: var(--text); border: 1px solid var(--border); }
    .btn-auth { background: var(--crimson-dim); color: var(--crimson); border: 1px solid var(--crimson); }
    .err-txt { color: var(--crimson); font-size: 11px; min-height: 16px; margin-bottom: 6px; }
  </style>
</head>
<body>
  <div class="app">
    <header>
      <div class="brand">
        <img src="/icon.svg" alt="Fox" />
        <div>
          <div class="title">FOX // MOBILE DECK</div>
          <div class="sub" id="host-sub">KALI REMOTE LINK</div>
        </div>
      </div>
      <div class="pill">
        <span class="dot" id="status-dot"></span>
        <span id="status-txt">ONLINE</span>
      </div>
    </header>

    <div class="telemetry">
      <div class="metric">
        <div class="m-lbl">CPU</div>
        <div class="m-val" id="m-cpu">--%</div>
        <div class="m-bar"><div class="m-fill" id="b-cpu"></div></div>
      </div>
      <div class="metric">
        <div class="m-lbl">RAM</div>
        <div class="m-val" id="m-ram">--%</div>
        <div class="m-bar"><div class="m-fill" id="b-ram" style="background:var(--violet)"></div></div>
      </div>
      <div class="metric">
        <div class="m-lbl">DISK</div>
        <div class="m-val" id="m-disk">--%</div>
        <div class="m-bar"><div class="m-fill" id="b-disk" style="background:var(--emerald)"></div></div>
      </div>
      <div class="metric">
        <div class="m-lbl">PWR</div>
        <div class="m-val" id="m-bat" style="color:var(--emerald)">AC</div>
        <div class="m-bar"><div class="m-fill" id="b-bat" style="background:var(--emerald);width:100%"></div></div>
      </div>
    </div>

    <div class="tabs">
      <button class="tab-btn active" id="tab-console" onclick="switchTab('console')">CONSOLE</button>
      <button class="tab-btn" id="tab-events" onclick="switchTab('events')">EVENTS</button>
    </div>

    <div class="log-wrap" id="console-view"></div>
    <div class="log-wrap" id="events-view" style="display:none"></div>

    <div class="ops">
      <button class="op-btn" onclick="sendCmd('system status')">STATUS</button>
      <button class="op-btn" onclick="sendCmd('network info')">NET INFO</button>
      <button class="op-btn" onclick="sendCmd('open terminal')">TERMINAL</button>
      <button class="op-btn" onclick="sendCmd('open firefox')">FIREFOX</button>
      <button class="op-btn" onclick="sendCmd('turn volume up')">VOL +</button>
      <button class="op-btn" onclick="sendCmd('turn volume down')">VOL -</button>
      <button class="op-btn" onclick="sendCmd('mute')">MUTE</button>
      <button class="op-btn" onclick="sendCmd('take a screenshot')">SHOT</button>
    </div>

    <div class="voice-bar">
      <button class="ptt-btn" id="ptt-btn" onclick="toggleMic()">▸ TAP TO SPEAK</button>
      <button class="tts-btn on" id="tts-btn" onclick="toggleTTS()">TTS ON</button>
    </div>

    <div class="input-row">
      <div class="cmd-box">
        <span class="prompt">❯</span>
        <input id="cmd-input" type="text" placeholder="Type command for Kali..." autocomplete="off"
               onkeydown="if(event.key==='Enter') submitInput()" />
      </div>
      <button class="send-btn" onclick="submitInput()">EXEC</button>
    </div>
  </div>

  <!-- PIN Unlock Modal -->
  <div class="overlay" id="pin-overlay">
    <div class="card">
      <img src="/icon.svg" alt="Fox" style="width:48px;height:48px;margin-bottom:8px" />
      <h2>FOX PAIRING PIN</h2>
      <p>Enter the 6-digit PIN shown on your Kali PC to unlock remote control.</p>
      <input class="pin-input" id="pin-input" type="tel" maxlength="8" placeholder="••••••"
             onkeydown="if(event.key==='Enter') submitPin()" />
      <div class="err-txt" id="pin-err"></div>
      <div class="card-btns">
        <button class="btn-primary" onclick="submitPin()">UNLOCK DECK</button>
      </div>
    </div>
  </div>

  <!-- High-Risk Confirmation Modal -->
  <div class="overlay hidden" id="confirm-overlay">
    <div class="card danger">
      <h2 style="color:var(--crimson)">⚠ CONFIRM ACTION</h2>
      <p id="confirm-desc">High-risk command requires authorization.</p>
      <div class="card-btns">
        <button class="btn-abort" onclick="resolveConfirm(false)">ABORT</button>
        <button class="btn-auth" onclick="resolveConfirm(true)">AUTHORIZE</button>
      </div>
    </div>
  </div>

<script>
  let token = localStorage.getItem('fox_remote_token') || '';
  let ttsEnabled = true;
  let pendingId = null;
  let recognition = null;
  let isListening = false;
  let activeTab = 'console';

  const consoleEl = document.getElementById('console-view');
  const eventsEl = document.getElementById('events-view');

  function ts() {
    return new Date().toTimeString().slice(0, 8);
  }

  function appendMsg(label, text, cls) {
    const div = document.createElement('div');
    div.className = 'msg';
    div.innerHTML = `<span class="ts">${ts()}</span> <span class="${cls}">[${label}]</span> `;
    const span = document.createElement('span');
    span.textContent = text;
    div.appendChild(span);
    consoleEl.appendChild(div);
    consoleEl.scrollTop = consoleEl.scrollHeight;
  }

  function setStatus(txt, mode) {
    document.getElementById('status-txt').textContent = txt;
    const dot = document.getElementById('status-dot');
    dot.className = 'dot' + (mode ? ' ' + mode : '');
  }

  function speakText(text) {
    if (!ttsEnabled || !('speechSynthesis' in window)) return;
    try {
      window.speechSynthesis.cancel();
      const firstLine = (text || '').split('\n')[0].slice(0, 180);
      if (!firstLine) return;
      const u = new SpeechSynthesisUtterance(firstLine);
      u.rate = 1.0;
      window.speechSynthesis.speak(u);
    } catch (_) {}
  }

  function toggleTTS() {
    ttsEnabled = !ttsEnabled;
    const btn = document.getElementById('tts-btn');
    btn.textContent = ttsEnabled ? 'TTS ON' : 'TTS OFF';
    btn.classList.toggle('on', ttsEnabled);
  }

  function switchTab(tab) {
    activeTab = tab;
    document.getElementById('tab-console').classList.toggle('active', tab === 'console');
    document.getElementById('tab-events').classList.toggle('active', tab === 'events');
    consoleEl.style.display = tab === 'console' ? 'block' : 'none';
    eventsEl.style.display = tab === 'events' ? 'block' : 'none';
    if (tab === 'events') refreshEvents();
  }

  async function api(path, method = 'GET', body = null) {
    const opts = { method, headers: { 'Content-Type': 'application/json' } };
    if (token) opts.headers['Authorization'] = 'Bearer ' + token;
    if (body !== null) opts.body = JSON.stringify(body);
    const res = await fetch(path, opts);
    if (res.status === 401) {
      localStorage.removeItem('fox_remote_token');
      token = '';
      document.getElementById('pin-overlay').classList.remove('hidden');
      throw new Error('Authentication required');
    }
    return res.json();
  }

  async function submitPin() {
    const pin = document.getElementById('pin-input').value.trim();
    const err = document.getElementById('pin-err');
    err.textContent = '';
    try {
      const res = await fetch('/api/auth', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pin }),
      });
      const data = await res.json();
      if (!res.ok || !data.token) {
        err.textContent = data.error || 'Invalid PIN';
        return;
      }
      token = data.token;
      localStorage.setItem('fox_remote_token', token);
      document.getElementById('pin-overlay').classList.add('hidden');
      document.getElementById('pin-input').value = '';
      appendMsg('SYSTEM', 'Paired with Kali PC. Mobile deck armed.', 'tag-sys');
      refreshTelemetry();
      refreshEvents();
    } catch (e) {
      err.textContent = 'Connection error';
    }
  }

  async function refreshTelemetry() {
    if (!token) return;
    try {
      const d = await api('/api/telemetry');
      document.getElementById('m-cpu').textContent = Math.round(d.cpu_pct) + '%';
      document.getElementById('b-cpu').style.width = Math.min(100, d.cpu_pct) + '%';
      document.getElementById('m-ram').textContent = Math.round(d.ram_pct) + '%';
      document.getElementById('b-ram').style.width = Math.min(100, d.ram_pct) + '%';
      document.getElementById('m-disk').textContent = Math.round(d.disk_pct) + '%';
      document.getElementById('b-disk').style.width = Math.min(100, d.disk_pct) + '%';
      document.getElementById('m-bat').textContent = d.bat_pct !== null ? d.bat_pct + '%' : 'AC';
      document.getElementById('b-bat').style.width = (d.bat_pct !== null ? d.bat_pct : 100) + '%';
      document.getElementById('host-sub').textContent = `${d.host.toUpperCase()} · ${d.ip}`;
      setStatus('ONLINE', '');
    } catch (_) {
      setStatus('OFFLINE', 'err');
    }
  }

  async function refreshEvents() {
    if (!token) return;
    try {
      const d = await api('/api/events');
      eventsEl.innerHTML = '';
      (d.events || []).slice().reverse().forEach(ev => {
        const row = document.createElement('div');
        row.className = 'ev-row';
        const stCls = ev.status === 'ok' ? 'ev-ok' : (ev.status === 'error' ? 'ev-err' : 'ev-warn');
        row.innerHTML = `<span>${ev.time || ''} <b>${ev.action}</b></span><span class="${stCls}">${ev.risk.toUpperCase()} · ${ev.status.toUpperCase()} · ${ev.ms}ms</span>`;
        eventsEl.appendChild(row);
      });
    } catch (_) {}
  }

  function submitInput() {
    const inp = document.getElementById('cmd-input');
    const text = inp.value.trim();
    if (!text) return;
    inp.value = '';
    sendCmd(text, 'YOU', 'tag-you');
  }

  async function sendCmd(text, src = 'YOU', cls = 'tag-you') {
    appendMsg(src, text, cls);
    setStatus('EXEC...', 'listen');
    try {
      const data = await api('/api/command', 'POST', { command: text });
      if (data.needs_confirmation) {
        pendingId = data.pending_id;
        document.getElementById('confirm-desc').textContent = `${data.description} (${data.action})`;
        document.getElementById('confirm-overlay').classList.remove('hidden');
        setStatus('CONFIRM', 'err');
        return;
      }
      appendMsg('FOX', data.message || 'Done.', data.ok ? 'tag-fox' : 'tag-err');
      speakText(data.message);
      setStatus('ONLINE', '');
      if (activeTab === 'events') refreshEvents();
    } catch (e) {
      appendMsg('ERR', e.message || 'Request failed', 'tag-err');
      setStatus('ERROR', 'err');
    }
  }

  async function resolveConfirm(approve) {
    document.getElementById('confirm-overlay').classList.add('hidden');
    if (!pendingId) return;
    const id = pendingId;
    pendingId = null;
    try {
      const data = await api('/api/confirm', 'POST', { pending_id: id, approve });
      appendMsg('FOX', data.message || (approve ? 'Executed.' : 'Cancelled.'), data.ok ? 'tag-fox' : 'tag-sys');
      speakText(data.message);
      setStatus('ONLINE', '');
      if (activeTab === 'events') refreshEvents();
    } catch (e) {
      appendMsg('ERR', e.message, 'tag-err');
    }
  }

  function toggleMic() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      appendMsg('WARN', 'Phone browser does not support Web Speech API. Use Chrome on Android/iOS or type below.', 'tag-sys');
      return;
    }
    const btn = document.getElementById('ptt-btn');
    if (isListening && recognition) {
      recognition.stop();
      return;
    }
    recognition = new SR();
    recognition.lang = 'en-US';
    recognition.interimResults = false;
    recognition.maxAlternatives = 1;
    recognition.onstart = () => {
      isListening = true;
      btn.classList.add('listening');
      btn.textContent = '◉ LISTENING...';
      setStatus('LISTENING', 'listen');
    };
    recognition.onresult = (event) => {
      const transcript = (event.results[0][0].transcript || '').trim();
      if (transcript) {
        sendCmd(transcript, 'VOICE', 'tag-voice');
      }
    };
    recognition.onerror = (ev) => {
      appendMsg('WARN', 'Voice error: ' + (ev.error || 'unknown'), 'tag-sys');
    };
    recognition.onend = () => {
      isListening = false;
      btn.classList.remove('listening');
      btn.textContent = '▸ TAP TO SPEAK';
      setStatus('ONLINE', '');
    };
    recognition.start();
  }

  // Init
  if (token) {
    document.getElementById('pin-overlay').classList.add('hidden');
    appendMsg('SYSTEM', 'Reconnected to Kali PC. Ready.', 'tag-sys');
    refreshTelemetry();
    refreshEvents();
  }
  setInterval(refreshTelemetry, 3000);
</script>
</body>
</html>
"""


class MobileRemoteServer:
    """Threaded stdlib HTTP server providing mobile PWA control over Kali."""

    def __init__(
        self,
        assistant: VoiceAssistant,
        *,
        host: str | None = None,
        port: int | None = None,
        pin: str | None = None,
        on_event: Callable[[dict], None] | None = None,
    ) -> None:
        self.assistant = assistant
        self.host = host or assistant.config.remote_host or "0.0.0.0"
        self.port = int(port if port is not None else assistant.config.remote_port)
        configured_pin = (pin if pin is not None else assistant.config.remote_pin).strip()
        self.pin = configured_pin or f"{secrets.randbelow(900000) + 100000}"
        self.on_event = on_event

        self._tokens: set[str] = set()
        self._pending: dict[str, dict] = {}
        self._events: deque[dict] = deque(maxlen=60)
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._httpd is not None

    @property
    def lan_url(self) -> str:
        ip = read_system_telemetry().get("ip", "127.0.0.1")
        return f"http://{ip}:{self.port}"

    def _record_event(self, ev: dict) -> None:
        entry = {
            "time": dt.datetime.now().strftime("%H:%M:%S"),
            "input": ev.get("input", ""),
            "action": ev.get("action", "unknown"),
            "args": ev.get("args", {}),
            "risk": ev.get("risk", "low"),
            "status": ev.get("status", "ok"),
            "ms": ev.get("ms", 0),
        }
        with self._lock:
            self._events.append(entry)
        if self.on_event:
            self.on_event(entry)

    def _build_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args) -> None:
                return  # Keep console clean

            def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, code: int, payload: dict) -> None:
                self._send_bytes(code, json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8")

            def _read_json(self) -> dict:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return {}
                if length <= 0 or length > 65536:
                    return {}
                raw = self.rfile.read(length)
                try:
                    obj = json.loads(raw.decode("utf-8"))
                    return obj if isinstance(obj, dict) else {}
                except json.JSONDecodeError:
                    return {}

            def _is_authorized(self) -> bool:
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    return False
                tok = auth[7:].strip()
                with server._lock:
                    return tok in server._tokens

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path
                if path in ("/", "/index.html"):
                    self._send_bytes(200, MOBILE_HTML.encode("utf-8"), "text/html; charset=utf-8")
                    return
                if path == "/icon.svg":
                    self._send_bytes(200, FOX_ICON_SVG.encode("utf-8"), "image/svg+xml")
                    return
                if path == "/manifest.json":
                    manifest = {
                        "name": f"{server.assistant.config.assistant_name} Mobile Deck",
                        "short_name": server.assistant.config.assistant_name,
                        "start_url": "/",
                        "display": "standalone",
                        "background_color": "#080c12",
                        "theme_color": "#080c12",
                        "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
                    }
                    self._send_json(200, manifest)
                    return

                if not self._is_authorized():
                    self._send_json(401, {"error": "Unauthorized"})
                    return

                if path == "/api/telemetry":
                    self._send_json(200, read_system_telemetry())
                    return
                if path == "/api/events":
                    with server._lock:
                        events = list(server._events)
                    self._send_json(200, {"events": events})
                    return

                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:  # noqa: N802
                path = urlparse(self.path).path
                data = self._read_json()

                if path == "/api/auth":
                    provided = str(data.get("pin", "")).strip()
                    if secrets.compare_digest(provided, server.pin):
                        tok = secrets.token_urlsafe(24)
                        with server._lock:
                            server._tokens.add(tok)
                        self._send_json(200, {"token": tok})
                    else:
                        self._send_json(403, {"error": "Invalid PIN"})
                    return

                if not self._is_authorized():
                    self._send_json(401, {"error": "Unauthorized"})
                    return

                if path == "/api/command":
                    command = str(data.get("command", "")).strip()
                    if not command:
                        self._send_json(400, {"ok": False, "message": "Empty command."})
                        return

                    started = time.monotonic()
                    intent = server.assistant.router.route(command)
                    if intent is None:
                        msg = f"I didn't understand '{command}'. Try 'help'."
                        server._record_event({
                            "input": command,
                            "action": "unmatched",
                            "args": {},
                            "risk": "low",
                            "status": "unmatched",
                            "ms": int((time.monotonic() - started) * 1000),
                        })
                        self._send_json(200, {"ok": False, "message": msg})
                        return

                    risk = classify_action(intent.action, intent.args)
                    if risk == RiskLevel.HIGH and not server.assistant.config.auto_confirm:
                        pid = secrets.token_hex(8)
                        with server._lock:
                            server._pending[pid] = {
                                "input": command,
                                "action": intent.action,
                                "args": intent.args,
                                "description": intent.description or f"{intent.action} {intent.args}",
                                "risk": risk.value,
                            }
                        self._send_json(
                            200,
                            {
                                "ok": False,
                                "needs_confirmation": True,
                                "pending_id": pid,
                                "action": intent.action,
                                "description": intent.description or f"{intent.action} {intent.args}",
                                "risk": risk.value,
                            },
                        )
                        return

                    result = server.assistant.actions.execute(intent.action, intent.args)
                    server._record_event({
                        "input": command,
                        "action": intent.action,
                        "args": intent.args,
                        "risk": risk.value,
                        "status": "ok" if result.ok else "error",
                        "ms": int((time.monotonic() - started) * 1000),
                    })
                    self._send_json(200, {"ok": result.ok, "message": result.message, "action": intent.action})
                    return

                if path == "/api/confirm":
                    pid = str(data.get("pending_id", "")).strip()
                    approve = bool(data.get("approve", False))
                    with server._lock:
                        item = server._pending.pop(pid, None)
                    if not item:
                        self._send_json(404, {"ok": False, "message": "Confirmation expired or not found."})
                        return

                    started = time.monotonic()
                    if not approve:
                        server._record_event({
                            "input": item["input"],
                            "action": item["action"],
                            "args": item["args"],
                            "risk": item["risk"],
                            "status": "cancelled",
                            "ms": int((time.monotonic() - started) * 1000),
                        })
                        self._send_json(200, {"ok": False, "message": "Cancelled."})
                        return

                    result = server.assistant.actions.execute(item["action"], item["args"])
                    server._record_event({
                        "input": item["input"],
                        "action": item["action"],
                        "args": item["args"],
                        "risk": item["risk"],
                        "status": "ok" if result.ok else "error",
                        "ms": int((time.monotonic() - started) * 1000),
                    })
                    self._send_json(200, {"ok": result.ok, "message": result.message, "action": item["action"]})
                    return

                self._send_json(404, {"error": "Not found"})

        return Handler

    def start_background(self) -> tuple[str, int]:
        """Start the HTTP server in a daemon thread and return ``(host, actual_port)``."""
        if self._httpd is not None:
            return self.host, self.port
        self._httpd = ThreadingHTTPServer((self.host, self.port), self._build_handler())
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="fox-mobile-remote", daemon=True)
        self._thread.start()
        return self.host, self.port

    def serve_forever(self) -> None:
        """Start the HTTP server and block until Ctrl+C."""
        self._httpd = ThreadingHTTPServer((self.host, self.port), self._build_handler())
        self.port = int(self._httpd.server_address[1])
        try:
            self._httpd.serve_forever()
        finally:
            self.stop()

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
