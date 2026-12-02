"""guard.gatekeeper — independent Sentinel-style gatekeeper agent.

Model (Muse Sentinel idea, open-sourced):
    - The *agent* PROPOSES actions (core.loop emits typed Action events).
    - The *gatekeeper* is a separate authority that ALLOWS / DENIES / ASKS.
    - ASK pauses the loop and surfaces an approval card (审批卡片) to the human;
      approval is explicit (human-on-the-loop), never implicit.

v0 ships two concrete gatekeepers:
    ``PolicyGatekeeper``  — deterministic: PermissionPolicy + rule table
    ``LLMGatekeeper``     — pluggable model-in-the-loop reviewer (dry-run verdict
                            interface; wire any backend, defaults to deny-closed)

Both implement the same ``Gate`` protocol consumed by core.loop, so the loop
never knows which authority is on duty (mechanism/policy separation again).
Every decision is recorded to an append-only audit JSONL (Sentinel audit trail).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from core.agent import Agent
from core.events import Action
from core.loop import GateDecision, Gate, ALLOW, DENY, ASK
from .permissions import PermissionPolicy, PermissionTier


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class GateAuditRecord:
    """One line of the audit trail: who proposed what, and what the gate said."""

    ts: str
    decision_id: str
    action_id: str
    tool: str
    arguments_preview: str
    verdict: str
    reason: str
    policy_tier: str


class AuditTrail:
    """Append-only JSONL audit log for gate decisions."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, rec: GateAuditRecord) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec.__dict__, ensure_ascii=False) + "\n")

    def tail(self, n: int = 10) -> list[GateAuditRecord]:
        if not self.path.exists():
            return []
        lines = [ln for ln in self.path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [GateAuditRecord(**json.loads(ln)) for ln in lines[-n:]]


# --------------------------------------------------------------------------
# Policy gatekeeper (deterministic, default for MVP)
# --------------------------------------------------------------------------

class PolicyGatekeeper:
    """The independent gatekeeper: proposes ≠ decides (Sentinel separation).

    Composes a PermissionPolicy with an optional rule table of extra
    tool-level overrides (e.g. force-ask on ``payments``).
    """

    def __init__(
        self,
        policy: PermissionPolicy,
        audit_path: str | Path = "guard_audit.jsonl",
        #: tool_name → "ask" | "deny" overrides applied before policy resolution
        tool_overrides: Optional[dict[str, str]] = None,
    ) -> None:
        self.policy = policy
        self.audit = AuditTrail(audit_path)
        self.tool_overrides = tool_overrides or {}

    # -- Gate protocol ---------------------------------------------------
    def __call__(self, action: Action, agent: Agent, ctx: dict[str, Any]) -> GateDecision:
        override = self.tool_overrides.get(action.tool)
        if override == ASK:
            return self._finish(action, ASK, f"tool '{action.tool}' requires human approval card")
        if override == DENY:
            return self._finish(action, DENY, f"tool '{action.tool}' is hard-denied by rule table")

        tool = None
        try:
            tool = agent.toolbox.get(action.tool)
        except KeyError:
            return self._finish(action, DENY, f"unknown tool '{action.tool}'")

        allowed, reason = self.policy.allows_tool(action.tool, tool.danger, action.arguments)
        if allowed:
            return self._finish(action, ALLOW, reason)
        # policy denial: mutating actions under restrictive tiers become ASK
        # (human can still approve) — except hard-forbidden payloads, which stay DENY.
        if self.policy.tier is not PermissionTier.DANGER_FULL_ACCESS and tool.danger != "read_only":
            return self._finish(action, ASK, f"policy blocked, escalation card: {reason}")
        return self._finish(action, DENY, reason)

    # ------------------------------------------------------------------
    def _finish(self, action: Action, verdict: str, reason: str) -> GateDecision:
        self.audit.record(
            GateAuditRecord(
                ts=_now(),
                decision_id=uuid.uuid4().hex[:10],
                action_id=getattr(action, "id", ""),
                tool=action.tool,
                arguments_preview=json.dumps(action.arguments, ensure_ascii=False)[:160],
                verdict=verdict,
                reason=reason,
                policy_tier=self.policy.tier.value,
            )
        )
        if verdict == ALLOW:
            return GateDecision(verdict=ALLOW, reason=reason)
        if verdict == DENY:
            return GateDecision(verdict=DENY, reason=reason)
        return GateDecision(verdict=ASK, reason=reason, pending_action_id=getattr(action, "id", None))


# --------------------------------------------------------------------------
# LLM gatekeeper (model-in-the-loop reviewer, deny-closed by default)
# --------------------------------------------------------------------------

class LLMGatekeeper:
    """Second line of defense: a model reviews risky actions before firing.

    ``reviewer`` maps (action summary, context) → verdict string. Any backend
    can be wired; if the reviewer errors or returns garbage the gatekeeper
    fails *closed* (deny) — the Sentinel must never fail open.
    """

    def __init__(
        self,
        reviewer: Callable[[str, dict[str, Any]], str],
        audit_path: str | Path = "guard_audit_llm.jsonl",
        inner: Optional[Gate] = None,
    ) -> None:
        self.reviewer = reviewer
        self.audit = AuditTrail(audit_path)
        self.inner = inner  # optional first-stage deterministic gate

    def __call__(self, action: Action, agent: Agent, ctx: dict[str, Any]) -> GateDecision:
        if self.inner is not None:
            first = self.inner(action, agent, ctx)
            if first.verdict in (DENY, ASK):
                return first
        summary = f"{action.tool} {json.dumps(action.arguments, ensure_ascii=False)[:500]}"
        try:
            verdict = str(self.reviewer(summary, ctx)).strip().lower()
        except Exception as exc:  # noqa: BLE001 — fail closed
            return self._finish(action, DENY, f"reviewer error → fail-closed: {exc}")
        if verdict.startswith("allow"):
            return self._finish(action, ALLOW, f"llm reviewer: {verdict[:120]}")
        if verdict.startswith("ask"):
            return self._finish(action, ASK, f"llm reviewer: {verdict[:120]}")
        return self._finish(action, DENY, f"llm reviewer: {verdict[:120]}")

    def _finish(self, action: Action, verdict: str, reason: str) -> GateDecision:
        self.audit.record(
            GateAuditRecord(
                ts=_now(),
                decision_id=uuid.uuid4().hex[:10],
                action_id=getattr(action, "id", ""),
                tool=action.tool,
                arguments_preview="",
                verdict=verdict,
                reason=reason,
                policy_tier="llm",
            )
        )
        return GateDecision(
            verdict=verdict,
            reason=reason,
            pending_action_id=getattr(action, "id", None) if verdict == ASK else None,
        )


# --------------------------------------------------------------------------
# Approval card (审批卡片) — out-of-band UI record, forge-resistant by id
# --------------------------------------------------------------------------

@dataclass
class ApprovalCard:
    """A pending human decision, rendered for a fixed out-of-loop surface."""

    card_id: str
    action_id: str
    tool: str
    arguments: dict[str, Any]
    reason: str
    status: str = "pending"       # pending | approved | denied
    decided_by: str = ""

    def render(self) -> str:
        lines = [
            f"┌─ 审批卡片 {self.card_id} " + "─" * 20,
            f"│ action : {self.action_id}",
            f"│ tool   : {self.tool}",
            f"│ args   : {json.dumps(self.arguments, ensure_ascii=False)[:200]}",
            f"│ reason : {self.reason}",
            f"│ status : {self.status}  {('by ' + self.decided_by) if self.decided_by else ''}",
            "└" + "─" * 44,
        ]
        return "\n".join(lines)


class ApprovalBoard:
    """In-memory pending-ask board; the human approves/denies by card id."""

    def __init__(self) -> None:
        self._cards: dict[str, ApprovalCard] = {}

    def raise_card(self, action_id: str, tool: str, arguments: dict[str, Any], reason: str) -> ApprovalCard:
        card = ApprovalCard(card_id=uuid.uuid4().hex[:8], action_id=action_id, tool=tool, arguments=arguments, reason=reason)
        self._cards[card.card_id] = card
        return card

    def decide(self, card_id: str, approve: bool, by: str = "human") -> Optional[ApprovalCard]:
        card = self._cards.get(card_id)
        if card is None:
            return None
        card.status = "approved" if approve else "denied"
        card.decided_by = by
        return card

    def pending(self) -> list[ApprovalCard]:
        return [c for c in self._cards.values() if c.status == "pending"]
