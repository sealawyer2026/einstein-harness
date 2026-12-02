"""mcp.client — MCP (Model Context Protocol) tool loading for Einstein-Harness.

Design doc v1.4 → L1 工具与执行层:「MCP 工具池」.

Ideas absorbed (zero code copied — MCP is an open protocol; we talk it via the
official `mcp` SDK as a dependency, the same way we would use any client lib):
- Anthropic MCP: external tools arrive as JSON-RPC servers over stdio or
  streamable HTTP; a client discovers tools via ``tools/list`` and calls them
  via ``tools/call``.
- DSH/OpenHands: every foreign tool is UNTRUSTED until the gatekeeper says so —
  loading ≠ permission. Each MCP tool is registered with a danger label and,
  from then on, walks the exact same three-tier PermissionPolicy gate as the
  built-in kernel tools (guard/permissions.py). There is no MCP bypass lane.

Mechanism/policy separation is preserved: this module is mechanism (transport +
registry); policy lives in guard.* and is applied by the caller via
``apply_gate_bridge()`` or by simply running the loaded tools through
PolicyGatekeeper in a normal AgentLoop (the gate reads ``Tool.danger``).
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional

import yaml

from core.tools import Tool, ToolResult, Toolbox

# ---------------------------------------------------------------------------
# Gate bridge: lets a guard.Gate gatekeeper consult an MCP-loaded tool's
# danger label without importing guard.* (avoids any import cycle; guard
# already depends only on core.*).
# ---------------------------------------------------------------------------

try:  # guard.gatekeeper exposes __all__ with Gate in current tree
    from guard.gatekeeper import Gate as _Gate  # noqa: F401 — typing only
    _GATE_IMPORT_OK = True
except Exception:  # pragma: no cover — guard optional at import time
    _GATE_IMPORT_OK = False
    _Gate = Any  # type: ignore[assignment,misc]


# ---------------------------------------------------------------------------
# Registry config
# ---------------------------------------------------------------------------

@dataclass
class MCPServerSpec:
    """One entry of server_registry.yaml: how to reach an MCP server."""

    name: str
    transport: Literal["stdio", "http"]
    # stdio
    command: Optional[str] = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: Optional[str] = None
    # http (streamable HTTP)
    url: Optional[str] = None
    headers: dict[str, str] = field(default_factory=dict)
    # policy
    #: default danger label for tools from this server unless per-tool overrides
    default_danger: str = "workspace_write"
    #: tool name → danger label overrides ("read_only" | "workspace_write" | "danger_full_access")
    tool_danger: dict[str, str] = field(default_factory=dict)
    #: tool names hard-excluded at load time (belt-and-suspenders; gate still applies)
    exclude_tools: list[str] = field(default_factory=list)
    enabled: bool = True


def _expand_env(value: str) -> str:
    """Expand ${VAR} references against the process environment (no shell).

    Unknown variables expand to empty string — loud in logs, harmless in args.
    """
    import re as _re

    return _re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: os.environ.get(m.group(1), ""), value)


def _parse_server_spec(name: str, raw: dict[str, Any]) -> MCPServerSpec:
    transport = raw.get("transport", "stdio")
    if transport not in ("stdio", "http"):
        raise ValueError(f"server '{name}': unknown transport {transport!r}")
    return MCPServerSpec(
        name=name,
        transport=transport,
        command=_expand_env(str(raw["command"])) if raw.get("command") else None,
        args=[_expand_env(str(a)) for a in raw.get("args", [])],
        env={str(k): _expand_env(str(v)) for k, v in raw.get("env", {}).items()},
        cwd=_expand_env(str(raw["cwd"])) if raw.get("cwd") else None,
        url=_expand_env(str(raw["url"])) if raw.get("url") else None,
        headers={str(k): _expand_env(str(v)) for k, v in raw.get("headers", {}).items()},
        default_danger=raw.get("default_danger", "workspace_write"),
        tool_danger={str(k): str(v) for k, v in raw.get("tool_danger", {}).items()},
        exclude_tools=list(raw.get("exclude_tools", [])),
        enabled=bool(raw.get("enabled", True)),
    )


def load_registry(path: str | Path) -> dict[str, Any]:
    """Parse server_registry.yaml → {"version", "workspace_roots", "servers": {name: spec}}."""
    p = Path(path)
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    servers_raw = data.get("servers") or {}
    servers: dict[str, MCPServerSpec] = {}
    for name, raw in servers_raw.items():
        spec = _parse_server_spec(str(name), dict(raw or {}))
        if spec.transport == "stdio" and not spec.command:
            raise ValueError(f"server '{name}': stdio transport requires 'command'")
        if spec.transport == "http" and not spec.url:
            raise ValueError(f"server '{name}': http transport requires 'url'")
        servers[spec.name] = spec
    return {
        "version": data.get("version", 1),
        "workspace_roots": list(data.get("workspace_roots", [])),
        "servers": servers,
    }


# ---------------------------------------------------------------------------
# Connection (one asyncio event loop owned by MCPHost; sync facade for the
# rest of the harness, which is sync-first)
# ---------------------------------------------------------------------------

class MCPConnection:
    """A live connection to one MCP server (stdio subprocess or streamable HTTP).

    The context-manager protocol owns the full lifecycle:
    stdio → spawn subprocess, speak JSON-RPC over stdio; http → streamable
    HTTP session. ``close()`` terminates the subprocess (task 结束销毁).
    """

    def __init__(self, spec: MCPServerSpec, timeout_s: float = 60.0) -> None:
        self.spec = spec
        self.timeout_s = timeout_s
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stack: Optional[Any] = None  # AsyncExitStack
        self._session: Optional[Any] = None
        self.server_info: dict[str, Any] = {}

    # -- async internals ----------------------------------------------------
    async def _open(self) -> None:
        from contextlib import AsyncExitStack

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self._stack = AsyncExitStack()
        try:
            if self.spec.transport == "stdio":
                if not self.spec.command:
                    raise ValueError("stdio transport requires command")
                params = StdioServerParameters(
                    command=self.spec.command,
                    args=list(self.spec.args),
                    env={**os.environ, **self.spec.env} if self.spec.env else None,
                    cwd=self.spec.cwd,
                )
                streams = await self._stack.enter_async_context(stdio_client(params))
            else:
                from mcp.client.streamable_http import streamable_http_client
                if not self.spec.url:
                    raise ValueError("http transport requires url")
                streams = await self._stack.enter_async_context(
                    streamable_http_client(self.spec.url)
                )
            read_stream, write_stream = streams[0], streams[1]
            session = await self._stack.enter_async_context(
                ClientSession(read_stream, write_stream,
                              read_timeout_seconds=self.timeout_s)
            )
            await asyncio.wait_for(session.initialize(), timeout=self.timeout_s)
            self._session = session
            si = getattr(session, "server_info", None) or getattr(
                getattr(session, "result", None), "serverInfo", None)
            if si is not None:
                self.server_info = {
                    "name": getattr(si, "name", ""),
                    "version": getattr(si, "version", ""),
                }
        except BaseException:
            await self._close_async()
            raise

    async def _close_async(self) -> None:
        session, self._session = self._session, None
        stack, self._stack = self._stack, None
        if stack is not None:
            try:
                await stack.aclose()
            except Exception:
                pass  # best-effort teardown; subprocess reaped by the transport

    async def _list_tools_async(self) -> list[dict[str, Any]]:
        result = await asyncio.wait_for(self._session.list_tools(), timeout=self.timeout_s)
        return [
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": getattr(t, "inputSchema", None) and getattr(t.inputSchema, "model_dump", lambda: t.inputSchema)(),
            }
            for t in result.tools
        ]

    async def _call_tool_async(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        from mcp.types import CallToolResult

        result = await asyncio.wait_for(
            self._session.call_tool(name, arguments or {}), timeout=self.timeout_s
        )
        assert isinstance(result, CallToolResult)
        texts: list[str] = []
        for item in result.content:
            text = getattr(item, "text", None)
            if text is not None:
                texts.append(text)
            else:
                texts.append(json.dumps(getattr(item, "model_dump", lambda: {})(), ensure_ascii=False))
        return {
            "is_error": bool(getattr(result, "isError", False)),
            "texts": texts,
        }

    # -- sync facade ---------------------------------------------------------
    def __enter__(self) -> "MCPConnection":
        self._loop = asyncio.new_event_loop()
        try:
            self._loop.run_until_complete(asyncio.wait_for(self._open(), timeout=self.timeout_s + 10))
        except BaseException:
            self._loop.close()
            self._loop = None
            raise
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        loop, self._loop = self._loop, None
        if loop is None:
            return
        try:
            loop.run_until_complete(self._close_async())
        finally:
            try:
                loop.close()
            except Exception:
                pass

    def list_tools(self) -> list[dict[str, Any]]:
        return self._run(self._list_tools_async())

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._run(self._call_tool_async(name, arguments))

    def _run(self, coro: Any) -> Any:
        if self._loop is None:
            raise RuntimeError("MCPConnection not opened (use as context manager)")
        return self._loop.run_until_complete(coro)


# ---------------------------------------------------------------------------
# Danger classification for foreign tools (conservative defaults)
# ---------------------------------------------------------------------------

_READ_ONLY_TOOL_HINTS = (
    "read", "list", "search", "get", "fetch", "stat", "tree", "allowed", "info", "head",
)
_WRITE_TOOL_HINTS = (
    "write", "create", "edit", "append", "move", "copy", "mkdir", "rename", "delete",
    "remove", "patch", "put", "post", "update",
)


def classify_danger(spec: MCPServerSpec, tool_name: str) -> str:
    """Per-tool danger label: explicit override > server default > name heuristic.

    Heuristic is conservative: any mutating hint → workspace_write; anything
    unknown stays at the server default. NEVER auto-assigns danger_full_access.
    """
    if tool_name in spec.tool_danger:
        label = spec.tool_danger[tool_name]
        if label not in ("read_only", "workspace_write", "danger_full_access"):
            raise ValueError(f"server '{spec.name}': invalid danger label {label!r} for tool {tool_name!r}")
        return label
    if spec.default_danger == "read_only":
        lowered = tool_name.lower()
        if any(h in lowered for h in _WRITE_TOOL_HINTS):
            return "workspace_write"  # a "write" hint overrides read-only default
        return "read_only"
    return spec.default_danger  # workspace_write / danger_full_access stay as declared


# ---------------------------------------------------------------------------
# MCPHost — the facade the rest of the harness talks to
# ---------------------------------------------------------------------------

class MCPHost:
    """Loads MCP servers from a registry and exposes their tools as Tool objects.

    Loaded tools are registered into a Toolbox under ``mcp__<server>__<tool>``
    with a per-tool danger label — afterwards they are ordinary citizens of the
    guard pipeline (three-tier PermissionPolicy → PolicyGatekeeper → loop).
    """

    def __init__(
        self,
        toolbox: Toolbox,
        registry_path: str | Path,
        audit_path: str | Path = "mcp_audit.jsonl",
        timeout_s: float = 60.0,
    ) -> None:
        self.toolbox = toolbox
        registry = load_registry(registry_path)
        self.registry_version = registry["version"]
        self.workspace_roots = registry["workspace_roots"]
        self._specs: dict[str, MCPServerSpec] = registry["servers"]
        self._conns: dict[str, MCPConnection] = {}
        self._audit_path = Path(audit_path)
        self.timeout_s = timeout_s

    # -- audit ---------------------------------------------------------------
    def _audit(self, record: dict[str, Any]) -> None:
        from datetime import datetime, timezone

        record = {"ts": datetime.now(timezone.utc).isoformat(), **record}
        self._audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self._audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    # -- loading ---------------------------------------------------------------
    def load_server(self, name: str) -> list[str]:
        """Connect to one server and register its tools. Idempotent per server.

        Returns the registered tool names. Raises on transport failure (caller
        decides whether to degrade; smoke tests catch and report honestly).
        """
        if name in self._conns:
            return [t.name for t in self.toolbox._tools.values()  # noqa: SLF001
                    if getattr(t, "mcp_server", None) == name]
        spec = self._specs.get(name)
        if spec is None:
            raise KeyError(f"unknown MCP server in registry: {name}")
        if not spec.enabled:
            self._audit({"event": "skip_disabled", "server": name})
            return []

        conn = MCPConnection(spec, timeout_s=self.timeout_s)
        conn.__enter__()
        self._conns[name] = conn   # register first so _make_tool can bind it
        registered: list[str] = []
        try:
            for tinfo in conn.list_tools():
                tname = tinfo["name"]
                if tname in spec.exclude_tools:
                    self._audit({"event": "tool_excluded", "server": name, "tool": tname})
                    continue
                reg_name = f"mcp__{name}__{tname}"
                danger = classify_danger(spec, tname)
                tool = self._make_tool(reg_name, tname, tinfo, name, danger)
                self.toolbox.register(tool)
                registered.append(reg_name)
        except BaseException:
            self._conns.pop(name, None)
            conn.close()
            raise
        self._audit({
            "event": "server_loaded",
            "server": name,
            "transport": spec.transport,
            "tools": [r.split("__", 2)[2] for r in registered],
            "server_info": conn.server_info,
        })
        return registered

    def close_server(self, name: str) -> None:
        """Tear down one server connection (subprocess killed; task 结束销毁)."""
        conn = self._conns.pop(name, None)
        if conn is not None:
            conn.close()
            self._audit({"event": "server_closed", "server": name})

    def close_all(self) -> None:
        for name in list(self._conns):
            self.close_server(name)

    # -- tool construction -----------------------------------------------------
    def _make_tool(
        self, reg_name: str, remote_name: str, tinfo: dict[str, Any], server: str, danger: str
    ) -> Tool:
        conn = self._conns[server]  # set by caller just before registration
        desc = (tinfo.get("description") or f"MCP tool {remote_name} on {server}").strip()

        def handler(_remote=remote_name, _conn=conn, **kwargs: Any) -> str:
            result = _conn.call_tool(_remote, kwargs)
            body = "\n".join(result["texts"])
            return body

        tool = Tool(
            name=reg_name,
            description=f"[mcp:{server}] {desc}",
            danger=danger,
            handler=handler,
        )
        # side-channel metadata (Tool is a plain dataclass; extra attrs survive)
        tool.mcp_server = server          # type: ignore[attr-defined]
        tool.mcp_remote_name = remote_name  # type: ignore[attr-defined]
        tool.mcp_input_schema = tinfo.get("input_schema")  # type: ignore[attr-defined]
        return tool

    # -- introspection -----------------------------------------------------------
    @property
    def loaded_servers(self) -> list[str]:
        return sorted(self._conns)

    def tools_of(self, server: str) -> list[str]:
        return sorted(
            t.name for t in self.toolbox._tools.values()  # noqa: SLF001 — host owns the pool
            if getattr(t, "mcp_server", None) == server
        )

    def status(self) -> dict[str, Any]:
        return {
            "registry_version": self.registry_version,
            "loaded_servers": self.loaded_servers,
            "tools": {
                s: self.tools_of(s) for s in self.loaded_servers
            },
        }


# ---------------------------------------------------------------------------
# Guard bridge helper (optional convenience)
# ---------------------------------------------------------------------------

def gate_for_loaded_tools(gatekeeper: Any) -> Any:
    """Identity bridge: a guard PolicyGatekeeper already consults Tool.danger,
    which MCP-loaded tools carry. Kept as an explicit seam so tests/集成点 can
    assert "MCP 工具自动过 guard 守门" without a special-cased code path.
    """
    return gatekeeper


# ---------------------------------------------------------------------------
# CLI: python3 -m mcp.mcp_client list --registry server_registry.yaml
# ---------------------------------------------------------------------------

def _main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("list", "call"):
        print("usage: python3 -m mcp.mcp_client list --registry PATH [server ...]\n"
              "       python3 -m mcp.mcp_client call --registry PATH SERVER TOOL [json_args]", file=sys.stderr)
        return 2
    mode = argv[0]
    rest = argv[1:]
    registry = Path("server_registry.yaml")
    args: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i] == "--registry":
            registry = Path(rest[i + 1])
            i += 2
        else:
            args.append(rest[i])
            i += 1
    from core.tools import default_toolbox

    host = MCPHost(default_toolbox(), registry, audit_path="mcp_audit.jsonl")
    try:
        if mode == "call":
            if len(args) < 2:
                print("call mode needs SERVER TOOL [json_args]", file=sys.stderr)
                return 2
            server, tool = args[0], args[1]
            reg_name = f"mcp__{server}__{tool}"
            call_args = json.loads(args[2]) if len(args) > 2 else {}
            host.load_server(server)   # 只加载目标 server
            result = host.toolbox.call(reg_name, call_args)
            print(result.content)
            return 0 if result.ok else 1
        # list mode
        for s in (args or list(host._specs)):
            tools = host.load_server(s)
            print(f"{s}: {len(tools)} tools -> {', '.join(t.split('__', 2)[2] for t in tools)}")
        return 0
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI 面向人，报错要可读
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        host.close_all()


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
