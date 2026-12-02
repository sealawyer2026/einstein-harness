"""core.tools — minimal typed tool registry + built-in executable tools.

Tools are the *mechanism* half of the Kosong-style separation: the registry
knows nothing about policies. Policies (guard layer) sit in front of
``Toolbox.call`` at the loop level.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional


@dataclass
class ToolResult:
    """Uniform result envelope for every tool call."""

    ok: bool
    content: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Tool:
    """A named, typed executable unit."""

    name: str
    description: str
    # danger tiers mirror guard.permissions; "read_only" tools never mutate.
    danger: str = "read_only"  # read_only | workspace_write | danger_full_access
    handler: Optional[Callable[..., str]] = None

    def schema(self) -> dict[str, Any]:
        """JSON-ish schema for prompting models."""
        return {
            "name": self.name,
            "description": self.description,
            "danger": self.danger,
        }


class Toolbox:
    """Registry: name → Tool. Duplicate names are rejected loudly."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool name: {tool.name}")
        if tool.handler is None:
            raise ValueError(f"tool {tool.name} has no handler")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        return self._tools[name]

    def has(self, name: str) -> bool:
        return name in self._tools

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self._tools.values()]

    def call(self, name: str, arguments: dict[str, Any], workspace: str | Path = ".") -> ToolResult:
        """Execute a tool. Raises KeyError for unknown tools (callers observe as error)."""
        tool = self._tools[name]
        try:
            content = tool.handler(**arguments)  # type: ignore[misc]
            return ToolResult(ok=True, content=content, meta={"tool": name})
        except Exception as exc:  # noqa: BLE001 — tools must never crash the loop
            return ToolResult(ok=False, content=f"tool {name} failed: {exc}", meta={"tool": name, "error": True})


# --------------------------------------------------------------------------
# Built-in tools (real, working implementations — no stubs)
# --------------------------------------------------------------------------

def _read_file(path: str, max_bytes: int = 50_000) -> str:
    p = Path(path).expanduser()
    data = p.read_bytes()[:max_bytes]
    return data.decode("utf-8", errors="replace")


def _write_file(path: str, content: str) -> str:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"wrote {len(content.encode('utf-8'))} bytes to {p}"


def _list_dir(path: str = ".") -> str:
    entries = sorted(Path(path).expanduser().iterdir(), key=lambda e: (e.is_file(), e.name))
    return json.dumps([("d" if e.is_dir() else "f") + " " + e.name for e in entries], ensure_ascii=False, indent=0)


def _run_cmd(command: str, cwd: str = ".", timeout: int = 30) -> str:
    proc = subprocess.run(
        ["/bin/zsh", "-c", command],
        cwd=str(Path(cwd).expanduser()),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    out = proc.stdout[-8000:]
    err = proc.stderr[-2000:]
    return f"exit={proc.returncode}\nstdout:\n{out}\nstderr:\n{err}"


def default_toolbox() -> Toolbox:
    """A ready-to-use toolbox with the four kernel tools."""
    box = Toolbox()
    box.register(Tool("read_file", "Read a UTF-8 text file.", "read_only", _read_file))
    box.register(Tool("list_dir", "List a directory.", "read_only", _list_dir))
    box.register(Tool("write_file", "Write/create a text file.", "workspace_write", _write_file))
    box.register(Tool("run_cmd", "Run a shell command via zsh.", "danger_full_access", _run_cmd))
    return box
