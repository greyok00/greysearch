"""Add this MCP server to the AI agents on this computer, or take it out again.

An agent is found by its command or by its settings folder. Settings files are
only touched when they are plain JSON; every other entry in them stays as it was.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


def _home(*parts: str) -> Path:
    return Path.home().joinpath(*parts)


def _config(*parts: str) -> Path:
    if sys.platform == "darwin":
        return _home("Library", "Application Support", *parts)
    return Path(os.environ.get("XDG_CONFIG_HOME") or _home(".config")).joinpath(*parts)


def _xdg(*parts: str) -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or _home(".config")).joinpath(*parts)


@dataclass(frozen=True)
class Agent:
    key: str
    title: str
    command: str = ""
    file: Path | None = None
    section: str = "mcpServers"
    shape: str = "plain"

    def found(self) -> bool:
        if self.command and shutil.which(self.command):
            return True
        return self.file is not None and self.file.parent.is_dir()


def known() -> list[Agent]:
    claude_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    claude_file = Path(claude_dir, ".claude.json") if claude_dir else _home(".claude.json")
    return [
        Agent("claude", "Claude Code", "claude", claude_file, shape="cli"),
        Agent("codex", "Codex", "codex", shape="cli"),
        Agent("opencode", "OpenCode", "opencode", _xdg("opencode", "opencode.json"), "mcp", "opencode"),
        Agent("gemini", "Gemini CLI", "gemini", _home(".gemini", "settings.json")),
        Agent("qwen", "Qwen Code", "qwen", _home(".qwen", "settings.json")),
        Agent("crush", "Crush", "crush", _xdg("crush", "crush.json"), "mcp", "typed"),
        Agent("cursor", "Cursor", "cursor", _home(".cursor", "mcp.json")),
        Agent("windsurf", "Windsurf", "windsurf", _home(".codeium", "windsurf", "mcp_config.json")),
        Agent("vscode", "VS Code", "code", _config("Code", "User", "mcp.json"), "servers", "typed"),
        Agent("claude-desktop", "Claude Desktop", "", _config("Claude", "claude_desktop_config.json")),
    ]


def _entry(shape: str, command: list[str]) -> dict:
    if shape == "opencode":
        return {"type": "local", "command": command, "enabled": True}
    entry: dict = {"command": command[0], "args": command[1:]}
    return {"type": "stdio", **entry} if shape == "typed" else entry


def _read(path: Path) -> dict:
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("the file does not hold a JSON object")
    return data


def _write(path: Path, data: dict) -> None:
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.write("\n")
        os.chmod(name, mode)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def _edit(path: Path, section: str, name: str, entry: dict | None) -> str:
    """Set or remove one entry. Returns added, changed, same, removed or absent."""
    data = _read(path)
    servers = data.get(section)
    if servers is not None and not isinstance(servers, dict):
        raise ValueError(f'"{section}" is not a JSON object')
    present = (servers or {}).get(name)
    if entry is None:
        if present is None:
            return "absent"
        del servers[name]
        _write(path, data)
        return "removed"
    if present == entry:
        return "same"
    data[section] = {**(servers or {}), name: entry}
    _write(path, data)
    return "added" if present is None else "changed"


def _run(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, cwd=Path.home())


def _cli(agent: Agent, name: str, command: list[str] | None) -> str:
    """Claude Code and Codex have their own commands for this."""
    if not shutil.which(agent.command):
        raise ValueError(f"the {agent.command} command is not on the PATH")
    scope = ["-s", "user"] if agent.key == "claude" else []
    if agent.key == "claude":
        present = _read(agent.file).get("mcpServers", {}).get(name)
        now = [present.get("command"), *present.get("args", [])] if present else None
    else:
        shown = _run(agent.command, "mcp", "get", name, "--json")
        now = None
        if shown.returncode == 0:
            transport = json.loads(shown.stdout).get("transport", {})
            now = [transport.get("command"), *transport.get("args", [])]
    if command is None and now is None:
        return "absent"
    if command is not None and now == command:
        return "same"
    if now is not None:
        _checked(_run(agent.command, "mcp", "remove", *scope, name))
        if command is None:
            return "removed"
    _checked(_run(agent.command, "mcp", "add", *scope, name, "--", *command))
    return "added" if now is None else "changed"


def _checked(done: subprocess.CompletedProcess) -> None:
    if done.returncode:
        raise ValueError((done.stderr or done.stdout).strip() or f"exit code {done.returncode}")


WORDS = {
    "added": "connected",
    "changed": "connected, replacing an older entry",
    "same": "already connected",
    "removed": "disconnected",
    "absent": "was not connected",
}


def snippet(name: str, command: list[str]) -> str:
    return json.dumps({"mcpServers": {name: _entry("plain", command)}}, indent=2)


def apply(name: str, command: list[str] | None, keys: list[str] | None = None,
          file: str | None = None) -> int:
    """Connect to the named agents, or to every agent found. None disconnects."""
    if file:
        targets = [Agent("file", file, file=Path(file).expanduser())]
    else:
        table = {agent.key: agent for agent in known()}
        unknown = [key for key in keys or [] if key not in table]
        if unknown:
            print(f"Unknown agent: {', '.join(unknown)}. Known: {', '.join(table)}", file=sys.stderr)
            return 2
        targets = [table[key] for key in keys] if keys else [a for a in table.values() if a.found()]
    failed = 0
    for agent in targets:
        try:
            if agent.shape == "cli":
                result = _cli(agent, name, command)
            else:
                result = _edit(agent.file, agent.section, name,
                               None if command is None else _entry(agent.shape, command))
            print(f"  {agent.title}: {WORDS[result]}")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            failed += 1
            print(f"  {agent.title}: not changed. {error}", file=sys.stderr)
    if command is not None and (failed or not targets):
        if not targets:
            print("No AI agent was found on this computer.")
        print("For any other agent, add this to its MCP settings:\n")
        print(snippet(name, command))
    elif command is not None:
        print("Start a new session in the agent to use it.")
    return 1 if failed else 0
