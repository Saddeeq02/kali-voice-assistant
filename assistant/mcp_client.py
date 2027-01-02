"""Lightweight pure-Python MCP (Model Context Protocol) client over stdio JSON-RPC."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_MCP_CONFIG = Path(
    os.getenv("KVA_MCP_CONFIG", "~/.config/kali-voice-assistant/mcp_servers.json")
).expanduser()


@dataclass
class MCPServerConfig:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class MCPTool:
    server: str
    name: str
    description: str = ""
    input_schema: dict = field(default_factory=dict)

    @property
    def qualified_name(self) -> str:
        return f"{self.server}:{self.name}"


def load_mcp_configs(path: Path = DEFAULT_MCP_CONFIG) -> list[MCPServerConfig]:
    """Load configured MCP servers from JSON (``{"servers": {...}}``)."""
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    servers = raw.get("servers") if isinstance(raw, dict) else None
    if not isinstance(servers, dict):
        return []

    configs: list[MCPServerConfig] = []
    for name, spec in servers.items():
        if not isinstance(spec, dict) or not spec.get("command"):
            continue
        args = spec.get("args")
        env = spec.get("env")
        configs.append(
            MCPServerConfig(
                name=str(name),
                command=str(spec["command"]),
                args=[str(a) for a in args] if isinstance(args, list) else [],
                env={str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {},
            )
        )
    return configs


class MCPManager:
    """Discovers and invokes tools from configured local stdio MCP servers."""

    def __init__(self, config_path: Path = DEFAULT_MCP_CONFIG) -> None:
        self.config_path = config_path
        self._servers: dict[str, MCPServerConfig] = {}
        self._tools: dict[str, MCPTool] = {}
        self._lock = threading.Lock()

    def load_configs(self) -> int:
        with self._lock:
            self._servers = {cfg.name: cfg for cfg in load_mcp_configs(self.config_path)}
            return len(self._servers)

    def _rpc_session(
        self,
        cfg: MCPServerConfig,
        requests: list[tuple[str, dict]],
        *,
        timeout: int = 15,
    ) -> list[dict | None]:
        """Run a short-lived stdio JSON-RPC MCP session and return responses in order."""
        env = os.environ.copy()
        env.update(cfg.env)
        proc = subprocess.Popen(
            [cfg.command, *cfg.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=env,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            init_msg = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "fox-voice-assistant", "version": "0.2"},
                },
            }
            proc.stdin.write(json.dumps(init_msg) + "\n")
            proc.stdin.flush()
            proc.stdout.readline()

            notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            proc.stdin.write(json.dumps(notif) + "\n")
            proc.stdin.flush()

            responses: list[dict | None] = []
            for idx, (method, params) in enumerate(requests, start=2):
                payload = {"jsonrpc": "2.0", "id": idx, "method": method, "params": params}
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    responses.append(None)
                    continue
                try:
                    responses.append(json.loads(line))
                except json.JSONDecodeError:
                    responses.append(None)
            return responses
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=timeout)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def refresh_tools(self) -> tuple[int, list[str]]:
        """Query every configured MCP server for its tool list."""
        self.load_configs()
        discovered: dict[str, MCPTool] = {}
        errors: list[str] = []
        for name, cfg in list(self._servers.items()):
            try:
                resps = self._rpc_session(cfg, [("tools/list", {})], timeout=5)
                resp = resps[0] if resps else None
                tools = (resp or {}).get("result", {}).get("tools", []) if isinstance(resp, dict) else []
                for t in tools:
                    if not isinstance(t, dict) or not t.get("name"):
                        continue
                    tool = MCPTool(
                        server=name,
                        name=str(t["name"]),
                        description=str(t.get("description") or ""),
                        input_schema=t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {},
                    )
                    discovered[tool.qualified_name] = tool
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        with self._lock:
            self._tools = discovered
        return len(discovered), errors

    def list_tools(self) -> list[MCPTool]:
        with self._lock:
            return list(self._tools.values())

    def tool_prompt_summary(self, *, max_tools: int = 20) -> str:
        """Compact summary of connected MCP tools for LLM system prompt."""
        tools = self.list_tools()[:max_tools]
        if not tools:
            return ""
        lines = [f"- {t.server}:{t.name} — {t.description[:90]}" for t in tools]
        return "Connected MCP tools (call with action 'mcp_call', args {'server': '<s>', 'tool': '<t>', 'arguments': {...}}):\n" + "\n".join(lines)

    def call_tool(self, server: str, tool: str, arguments: dict | None = None) -> tuple[bool, str]:
        with self._lock:
            cfg = self._servers.get(server)
        if cfg is None:
            return False, f"MCP server '{server}' is not configured in {self.config_path}."
        try:
            resps = self._rpc_session(
                cfg,
                [("tools/call", {"name": tool, "arguments": arguments or {}})],
                timeout=10,
            )
            resp = resps[0] if resps else None
            if not isinstance(resp, dict):
                return False, f"No valid response from MCP server '{server}'."
            if "error" in resp:
                return False, f"MCP error from {server}:{tool}: {resp['error']}"
            content = resp.get("result", {}).get("content", [])
            if isinstance(content, list):
                texts = [str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("text")]
                if texts:
                    return True, "\n".join(texts)
            return True, json.dumps(resp.get("result", {}), indent=2)[:1500]
        except Exception as exc:
            return False, f"Failed to call {server}:{tool}: {exc}"
