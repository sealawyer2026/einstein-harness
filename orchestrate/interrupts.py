"""orchestrate.interrupts — human-in-the-loop for graph runs (LangGraph idea).

Absorbed concept: a node raises an interrupt → graph checkpoints and pauses →
a human INSPECTS the checkpoint, optionally EDITS the channel state → RESUME
re-enters the graph from that checkpoint. We wire it to the existing guard
ASK pipeline (guard.gatekeeper ApprovalBoard) so tool-level and graph-level
interruptions share one approval surface (审批卡片).

Semantics:
- pause   — graph stopped_reason == "interrupted"; checkpoint persisted
- inspect — read-only projection of the checkpoint (state + interrupt payload)
- edit    — patch checkpoint state (audited; the checkpoint file is append-only,
            so edits create a NEW checkpoint record derived from the old one)
- resume  — run again from the (possibly edited) checkpoint; the interrupted
            node is re-entered unless the edit removed its trigger condition
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from orchestrate.graph import Checkpoint, CheckpointStore, Graph, GraphResult


@dataclass
class InterruptHandle:
    """What the human sees after a pause: the paused world, plus actions."""

    checkpoint_id: str
    superstep: int
    node: str
    reason: str
    payload: dict[str, Any]
    state_preview: dict[str, Any]

    def render(self) -> str:
        lines = [
            f"┌─ 中断卡片 {self.checkpoint_id} " + "─" * 24,
            f"│ node    : {self.node}",
            f"│ reason  : {self.reason}",
            f"│ payload : {json.dumps(self.payload, ensure_ascii=False)[:200]}",
            f"│ state   : {json.dumps(self.state_preview, ensure_ascii=False)[:200]}",
            "│ actions : inspect / edit <json> / resume / cancel",
            "└" + "─" * 48,
        ]
        return "\n".join(lines)


class InterruptController:
    """Pause / inspect / edit / resume over one graph + its checkpoint store.

    ``gate_ask`` optionally routes ASK decisions (tool level) through the same
    controller surface — the guard's ApprovalBoard remains the card issuer.
    """

    def __init__(
        self,
        graph: Graph,
        store: CheckpointStore,
        audit_path: Optional[str | Path] = None,
    ) -> None:
        self.graph = graph
        self.store = store
        self.audit_path = Path(audit_path) if audit_path else None
        self._last_interrupt: Optional[InterruptHandle] = None

    # -- pause ---------------------------------------------------------------
    def run_until_interrupt(self, initial_state: dict, ctx: Optional[dict] = None, max_supersteps: int = 32) -> GraphResult:
        result = self.graph.run(initial_state, self.store, ctx=ctx, max_supersteps=max_supersteps)
        if result.stopped_reason == "interrupted" and result.interrupt:
            self._last_interrupt = InterruptHandle(
                checkpoint_id=result.checkpoint_id or "",
                superstep=result.supersteps,
                node=result.interrupt.get("node", ""),
                reason=result.interrupt.get("reason", ""),
                payload=result.interrupt.get("payload", {}),
                state_preview={k: v for k, v in result.final_state.items() if k != "messages"},
            )
            self._audit("pause", {"checkpoint_id": result.checkpoint_id, "node": self._last_interrupt.node})
        return result

    # -- inspect ---------------------------------------------------------------
    def inspect(self, checkpoint_id: Optional[str] = None) -> Optional[InterruptHandle]:
        cp = self._find(checkpoint_id)
        if cp is None or cp.interrupt is None:
            return None
        h = InterruptHandle(
            checkpoint_id=cp.checkpoint_id,
            superstep=cp.superstep,
            node=cp.interrupt.get("node", ""),
            reason=cp.interrupt.get("reason", ""),
            payload=cp.interrupt.get("payload", {}),
            state_preview=dict(cp.state),
        )
        self._last_interrupt = h
        return h

    # -- edit ------------------------------------------------------------------
    def edit(self, state_patch: dict[str, Any], checkpoint_id: Optional[str] = None) -> Checkpoint:
        """Derive a NEW checkpoint = old state ⊕ patch (append-only lineage)."""
        cp = self._find(checkpoint_id)
        if cp is None:
            raise ValueError("no interrupt checkpoint to edit")
        new_state = dict(cp.state)
        new_state.update(state_patch)
        edited = Checkpoint(
            graph_id=cp.graph_id,
            superstep=cp.superstep,
            state=new_state,
            pending_nodes=cp.pending_nodes,
            history=cp.history,
            status="edited",
            interrupt=cp.interrupt,
        )
        # derive lineage: record which checkpoint this came from
        edited.ts = cp.ts  # keep original timing; lineage via _derived_from
        self.store.save(edited)
        self._audit("edit", {"from": cp.checkpoint_id, "to": edited.checkpoint_id, "patch": state_patch})
        return edited

    # -- resume ------------------------------------------------------------------
    def resume(self, checkpoint_id: Optional[str] = None, ctx: Optional[dict] = None, max_supersteps: int = 32) -> GraphResult:
        cp = self._find(checkpoint_id)
        if cp is None:
            raise ValueError("no checkpoint to resume from")
        self._audit("resume", {"checkpoint_id": cp.checkpoint_id})
        return self.graph.run(
            {},  # ignored when resume_from is given
            self.store,
            ctx=ctx,
            max_supersteps=max_supersteps,
            resume_from=cp,
            resume_interrupt=True,
        )

    # -- internals ---------------------------------------------------------------
    def _find(self, checkpoint_id: Optional[str]) -> Optional[Checkpoint]:
        cps = self.store.load_all()
        if checkpoint_id is None:
            # latest interrupted/edited checkpoint
            for cp in reversed(cps):
                if cp.status in ("interrupted", "edited"):
                    return cp
            return None
        for cp in cps:
            if cp.checkpoint_id == checkpoint_id:
                return cp
        return None

    def _audit(self, action: str, data: dict) -> None:
        if self.audit_path is None:
            return
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"action": action, **data}
        with self.audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
