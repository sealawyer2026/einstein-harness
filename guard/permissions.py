"""guard.permissions — three-tier permission presets (DSH-style).

Tiers (escalating):
    read_only            — may only read; any mutating tool is blocked
    workspace_write      — may write inside the declared workspace root; shell
                           commands constrained to non-mutating forms are still
                           gated by explicit command inspection
    danger_full_access   — everything allowed; every allow is audited loudly

The three presets map every tool danger label + shell commands onto an
effective verdict. Policies are pure data + pure functions: no I/O, fully
unit-testable.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class PermissionTier(str, Enum):
    READ_ONLY = "read_only"
    WORKSPACE_WRITE = "workspace_write"
    DANGER_FULL_ACCESS = "danger_full_access"


# tool danger labels (mirrors core.tools.Tool.danger)
TOOL_DANGER_READONLY = "read_only"
TOOL_DANGER_WORKSPACE = "workspace_write"
TOOL_DANGER_FULL = "danger_full_access"


#: shell commands that only *read* system state — allowed under read_only
SAFE_COMMAND_HEADS = frozenset(
    {
        "ls", "cat", "head", "tail", "grep", "rg", "find", "wc", "file", "stat",
        "pwd", "echo", "which", "du", "df", "ps", "git log", "git status", "git diff",
    }
)

#: never allowed regardless of tier (even danger tier must be asked by Sentinel)
FORBIDDEN_PATTERNS = (
    "rm -rf /",
    "mkfs",
    "dd if=",
    ":(){ :|:& };:",
)


@dataclass
class PermissionPolicy:
    """A named preset resolving (tool, args) → allowed/denied."""

    tier: PermissionTier
    workspace_root: Optional[str] = None
    #: extra tool names always denied even at danger tier (e.g. "payments")
    deny_tools: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def read_only(cls) -> "PermissionPolicy":
        return cls(tier=PermissionTier.READ_ONLY)

    @classmethod
    def workspace_write(cls, workspace_root: str) -> "PermissionPolicy":
        return cls(tier=PermissionTier.WORKSPACE_WRITE, workspace_root=workspace_root)

    @classmethod
    def danger_full_access(cls) -> "PermissionPolicy":
        return cls(tier=PermissionTier.DANGER_FULL_ACCESS)

    # ------------------------------------------------------------------
    def allows_tool(self, tool_name: str, tool_danger: str, arguments: dict) -> tuple[bool, str]:
        """Pure decision: (allowed, reason). Never raises."""
        if tool_name in self.deny_tools:
            return False, f"tool '{tool_name}' is on the hard-deny list"

        if self.tier is PermissionTier.READ_ONLY:
            if tool_danger == TOOL_DANGER_READONLY:
                return True, "read-only tool under read_only tier"
            if tool_name == "run_cmd":
                ok, why = self._inspect_command(arguments)
                return (True, f"run_cmd ok: {why}") if ok else (False, f"run_cmd blocked: {why}")
            return False, f"tier read_only blocks mutating tool '{tool_name}'"

        if self.tier is PermissionTier.WORKSPACE_WRITE:
            if tool_danger == TOOL_DANGER_FULL and tool_name == "run_cmd":
                ok, why = self._inspect_command(arguments)
                if ok:
                    return True, "safe command under workspace_write"
                return False, f"workspace_write blocks unsafe command: {why}"
            if tool_danger == TOOL_DANGER_FULL:
                return False, f"tier workspace_write blocks full-access tool '{tool_name}'"
            if tool_name in ("write_file",):
                if not self.workspace_root:
                    # v0.4.1: workspace_write with no declared root must NOT
                    # silently degrade to "write anywhere" — deny instead.
                    return False, "workspace_write tier requires an explicit workspace_root"
                ok, why = self._inside_workspace(arguments)
                return ok, f"path checked against workspace root: {why}"
            return True, f"tool '{tool_name}' allowed under workspace_write"

        # danger_full_access: everything except hard-forbidden payloads
        if tool_name == "run_cmd":
            cmd = str(arguments.get("command", ""))
            for pat in FORBIDDEN_PATTERNS:
                if pat in cmd:
                    return False, f"forbidden pattern: {pat}"
        return True, f"tool '{tool_name}' allowed under danger_full_access (audited)"

    # ------------------------------------------------------------------
    def _inspect_command(self, arguments: dict) -> tuple[bool, str]:
        """Parse a shell command; allow only heads in SAFE_COMMAND_HEADS.

        Red-team hardening (v0.4.1 audit 2026-12-02): the head whitelist alone is
        NOT a security boundary. Also rejected here:
        - newline/NUL smuggling ("ls\\nrm x" — zsh executes every line)
        - redirection & backgrounding ("echo x > file", "ls & touch y") — a
          read-only head with a write operator still mutates the system
        - process substitution via '<' catch-all ("cat <(rm x)")
        - mutating arguments of whitelisted heads (find -delete/-exec,
          git --output=)
        """
        cmd = str(arguments.get("command", ""))
        if not cmd:
            return False, "empty command"
        # chained/shell-expansion smuggling check BEFORE anything else
        for ch in ("&&", "||", ";", "|", "`", "$("):
            if ch in cmd:
                return False, f"chained/shell-expansion not allowed: {ch!r}"
        # v0.4.1: newline / carriage-return / NUL smuggling — zsh executes each line
        if "\n" in cmd or "\r" in cmd or "\x00" in cmd:
            return False, "multi-line/NUL command not allowed"
        # v0.4.1: redirection & backgrounding — read head + write operator still mutates
        for tok in (">>", "&>", ">&", ">", "<", "&"):
            if tok in cmd:
                return False, f"redirection/background operator not allowed: {tok!r}"
        try:
            parts = shlex.split(cmd)
        except ValueError as exc:
            return False, f"unparseable command: {exc}"
        if not parts:
            return False, "empty command"
        head = parts[0]
        # allow "git log"-style two-token heads
        joined = " ".join(parts[:2])
        if joined in SAFE_COMMAND_HEADS or head in SAFE_COMMAND_HEADS:
            # v0.4.1: whitelisted heads can still carry mutating arguments
            if head == "find":
                for bad in ("-delete", "-exec", "-execdir", "-ok", "-okdir", "-fls", "-fprint", "-fprintf"):
                    if bad in parts:
                        return False, f"find with mutating argument not allowed: {bad}"
            if head == "git":
                for arg in parts[1:]:
                    if arg.startswith("--output") or arg in ("push", "reset", "clean", "revert", "apply"):
                        return False, f"git mutating argument not allowed: {arg}"
            return True, f"safe read command: {head}"
        return False, f"command head '{head}' is not read-only"

    def _inside_workspace(self, arguments: dict) -> tuple[bool, str]:
        """Path-escape check for write_file style arguments.

        Red-team hardening (v0.4.1 audit 2026-12-02): containment is decided on
        *resolved* paths via ``is_relative_to`` — ``str.startswith(root)`` wrongly
        admitted sibling-prefix directories (``/ws-evil`` vs ``/ws``), and
        ``resolve()`` follows symlinks so a link pointing outside the root is
        caught before the handler writes through it.
        """
        from pathlib import Path as _P  # local import to keep module import light

        path = str(arguments.get("path", "") or arguments.get("file", "") or "")
        if not path:
            return False, "no path to check"
        root = self.workspace_root or ""
        if not root:
            # workspace_write tier with no declared root must NOT degrade to
            # "write anywhere" (v0.4.1: silent-fallback hole)
            return False, "workspace_write tier requires an explicit workspace_root"
        try:
            resolved = _P(path).expanduser().resolve()
            root_resolved = _P(root).expanduser().resolve()
        except Exception as exc:  # noqa: BLE001
            return False, f"path resolve failed: {exc}"
        ok = resolved.is_relative_to(root_resolved)
        return (
            ok,
            f"{resolved} {'inside' if ok else 'OUTSIDE'} workspace {root_resolved}",
        )
