"""guard.authz — three-tier per-tool authorization.

EH 0.4.2 refinement #1b: tool-level authorization with three modes per tool,
distinct from PermissionTier (which gates tool *classes*):

    ASK_EVERY_TIME   — raise an approval card each call (default)
    ALWAYS_ALLOW     — memorized; skip the card, still audited
    DENY             — never run, audited

The tri-state is *per agent + per tool* and persisted so an agent learns
its operator's choices without re-asking.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class AuthzMode(str, Enum):
    ASK_EVERY_TIME = "ask_every_time"
    ALWAYS_ALLOW = "always_allow"
    DENY = "deny"


DEFAULT_MODE = AuthzMode.ASK_EVERY_TIME


@dataclass
class AuthzDecision:
    tool: str
    mode: AuthzMode
    card_needed: bool
    reason: str


class ToolAuthz:
    """Per-agent, per-tool tri-state authorization with persistence."""

    def __init__(self, store: str | Path | None = None) -> None:
        self.store = Path(store) if store else Path("var/authz.json")
        self._modes: dict[str, AuthzMode] = {}
        self._load()

    # ── persistence ──
    def _load(self) -> None:
        if self.store.exists():
            try:
                raw = json.loads(self.store.read_text(encoding="utf-8"))
                self._modes = {k: AuthzMode(v) for k, v in raw.items()}
            except Exception:
                self._modes = {}

    def _save(self) -> None:
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_text(
            json.dumps({k: v.value for k, v in self._modes.items()},
                       ensure_ascii=False, indent=1),
            encoding="utf-8")

    # ── API ──
    def set_mode(self, tool: str, mode: AuthzMode) -> None:
        self._modes[tool] = AuthzMode(mode)
        self._save()

    def get_mode(self, tool: str) -> AuthzMode:
        return self._modes.get(tool, DEFAULT_MODE)

    def authorize(self, agent: str, tool: str, arguments: dict) -> AuthzDecision:
        """Pure decision — no I/O. Audit is the caller's job."""
        mode = self.get_mode(tool)
        if mode is AuthzMode.ALWAYS_ALLOW:
            return AuthzDecision(tool, mode, card_needed=False,
                                 reason="always_allow (memorized)")
        if mode is AuthzMode.DENY:
            return AuthzDecision(tool, mode, card_needed=False,
                                 reason="denied by operator preference")
        return AuthzDecision(tool, mode, card_needed=True,
                             reason="ask every time (default)")
