"""mcp/ — MCP tool loading for Einstein-Harness (L1 工具池).

Public surface:
    MCPHost          — load servers from server_registry.yaml, register tools
    MCPConnection    — one live server connection (stdio | streamable HTTP)
    MCPServerSpec    — one registry entry
    load_registry    — parse the YAML registry
    classify_danger  — per-tool danger label (gate consumes Tool.danger)

纪律：加载 ≠ 放行 —— 所有 MCP 工具注册进 Toolbox 后与内置工具同走 guard 三档守门。
"""

from .client import (
    MCPConnection,
    MCPHost,
    MCPServerSpec,
    classify_danger,
    load_registry,
)

__all__ = [
    "MCPConnection",
    "MCPHost",
    "MCPServerSpec",
    "classify_danger",
    "load_registry",
]
