#!/usr/bin/env python3
"""Built-in local stdio MCP server exposing Kali PC & workspace tools to Fox."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path


TOOLS = [
    {
        "name": "pc_recent_files",
        "description": "List recently modified files inside a folder or project directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Directory path (default ~)"},
                "limit": {"type": "integer", "description": "Max files to return (default 15)"},
            },
        },
    },
    {
        "name": "pc_git_status",
        "description": "Inspect git branch, status, and recent commits for a local project directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "directory": {"type": "string", "description": "Path to git repository"},
            },
            "required": ["directory"],
        },
    },
]


def _handle_call(name: str, args: dict) -> tuple[bool, str]:
    if name == "pc_recent_files":
        root = Path(str(args.get("directory") or "~")).expanduser()
        limit = max(1, min(40, int(args.get("limit") or 15)))
        if not root.exists() or not root.is_dir():
            return False, f"Directory not found: {root}"
        skip = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache"}
        found: list[tuple[float, Path]] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in skip]
            for fn in filenames:
                if fn.startswith("."):
                    continue
                p = Path(dirpath) / fn
                try:
                    found.append((p.stat().st_mtime, p))
                except OSError:
                    continue
                if len(found) >= 600:
                    break
            if len(found) >= 600:
                break
        found.sort(key=lambda t: t[0], reverse=True)
        lines = [
            f"{dt.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M')}  {p}"
            for ts, p in found[:limit]
        ]
        return True, "\n".join(lines) if lines else "No files found."

    if name == "pc_git_status":
        repo = Path(str(args.get("directory") or ".")).expanduser()
        if not repo.exists():
            return False, f"Path not found: {repo}"
        branch = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(repo), "status", "--short"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
        log = subprocess.run(
            ["git", "-C", str(repo), "log", "-n", "3", "--oneline"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
        return True, f"Repo: {repo}\nBranch: {branch or 'unknown'}\nStatus:\n{status or '(clean)'}\nRecent commits:\n{log}"

    return False, f"Unknown tool: {name}"


def main() -> None:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        req_id = req.get("id")
        method = req.get("method", "")
        if req_id is None:
            continue
        if method == "initialize":
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fox-pc-mcp", "version": "1.0.0"},
                },
            }
        elif method == "tools/list":
            resp = {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
        elif method == "tools/call":
            params = req.get("params") or {}
            ok, text = _handle_call(str(params.get("name") or ""), params.get("arguments") or {})
            resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": text}],
                    "isError": not ok,
                },
            }
        else:
            resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "Method not found"}}
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
