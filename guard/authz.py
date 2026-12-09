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
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class AuthzMode(str, Enum):
    ASK_EVERY_TIME = "ask_every_time"
    ALWAYS_ALLOW = "always_allow"
    DENY = "deny"


DEFAULT_MODE = AuthzMode.ASK_EVERY_TIME

#: ALWAYS_ALLOW auto-expires after this many days (compliance: no permanent
#: grants without review; expired grants fall back to ASK_EVERY_TIME).
ALWAYS_ALLOW_TTL_DAYS = 30


@dataclass
class AuthzDecision:
    tool: str
    mode: AuthzMode
    card_needed: bool
    reason: str


class ToolAuthz:
    """Per-agent, per-tool tri-state authorization with persistence."""

    def __init__(self, store: str | Path | None = None,
                 ttl_days: int = ALWAYS_ALLOW_TTL_DAYS) -> None:
        self.store = Path(store) if store else Path("var/authz.json")
        self.ttl_days = ttl_days
        self._modes: dict[str, AuthzMode] = {}
        self._granted_at: dict[str, float] = {}   # ALWAYS_ALLOW grant epoch
        self._load()

    # ── persistence ──
    def _load(self) -> None:
        if self.store.exists():
            try:
                raw = json.loads(self.store.read_text(encoding="utf-8"))
                now = time.time()
                for k, v in raw.items():
                    if isinstance(v, dict):
                        self._modes[k] = AuthzMode(v["mode"])
                        self._granted_at[k] = v.get("granted_at", now)  # legacy: treat as fresh
                    else:
                        # legacy plain-string format: no timestamp → treat as just granted
                        self._modes[k] = AuthzMode(v)
                        if AuthzMode(v) is AuthzMode.ALWAYS_ALLOW:
                            self._granted_at[k] = now
            except Exception:
                self._modes = {}

    def _save(self) -> None:
        self.store.parent.mkdir(parents=True, exist_ok=True)
        out = {}
        for k, v in self._modes.items():
            if v is AuthzMode.ALWAYS_ALLOW:
                out[k] = {"mode": v.value, "granted_at": self._granted_at.get(k, 0)}
            else:
                out[k] = v.value
        self.store.write_text(json.dumps(out, ensure_ascii=False, indent=1),
                              encoding="utf-8")

    # ── API ──
    def set_mode(self, tool: str, mode: AuthzMode) -> None:
        if mode is AuthzMode.ALWAYS_ALLOW and self.ttl_days <= 0:
            raise ValueError("ttl_days <= 0: permanent grants disabled; use ASK_EVERY_TIME")
        self._modes[tool] = AuthzMode(mode)
        if mode is AuthzMode.ALWAYS_ALLOW:
            self._granted_at[tool] = time.time()
        else:
            self._granted_at.pop(tool, None)
        self._save()

    def _mode_effective(self, tool: str) -> AuthzMode:
        """Resolve mode; ALWAYS_ALLOW past TTL falls back to ASK_EVERY_TIME."""
        mode = self._modes.get(tool, DEFAULT_MODE)
        if mode is AuthzMode.ALWAYS_ALLOW:
            granted = self._granted_at.get(tool, 0)
            if time.time() - granted > self.ttl_days * 86400:
                return AuthzMode.ASK_EVERY_TIME   # TTL expired
        return mode

    def get_mode(self, tool: str) -> AuthzMode:
        return self._mode_effective(tool)

    def authorize(self, agent: str, tool: str, arguments: dict) -> AuthzDecision:
        """Pure decision — no I/O. Audit is the caller's job."""
        mode = self._mode_effective(tool)
        if mode is AuthzMode.ALWAYS_ALLOW:
            return AuthzDecision(tool, mode, card_needed=False,
                                 reason="always_allow (within TTL)")
        if mode is AuthzMode.DENY:
            return AuthzDecision(tool, mode, card_needed=False,
                                 reason="denied by operator preference")
        return AuthzDecision(tool, mode, card_needed=True,
                             reason="ask every time (default or TTL expired)")
