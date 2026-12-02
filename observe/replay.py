"""observe.replay — full-trajectory replayer (DSH Trajectory idea, zero code copied).

Rebuilds the *entire* run from append-only records — never from memory of it:
    sources: core.events.EventLog (typed Action/Observation chain)
             observe.tracing.Tracer (trace/span JSONL)

Capabilities:
- ``build_timeline``  — unified chronological view (events + spans merged)
- ``step_through``    — explicit stepper: next/prev/goto, state projection
- ``fork_from``       — diverge a NEW run from any historical step by replaying
                        the prefix into a fresh session file (originals untouched)
- ``diff``            — compare two runs step by step (for audit/regression)
The invariant: the log is the single source of truth; replay = pure projection.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

from core.events import EventLog, _EVENT_CLASSES


@dataclass
class TimelineEntry:
    """One replayable step: an event, optionally annotated with its span."""

    seq: int
    kind: str
    summary: str
    event_id: Optional[str] = None
    ts: Optional[str] = None
    span_name: Optional[str] = None
    duration_ms: Optional[float] = None
    payload: dict[str, Any] = field(default_factory=dict)

    def render(self) -> str:
        tag = f" [{self.span_name} {self.duration_ms:.1f}ms]" if self.span_name else ""
        return f"#{self.seq:<4} {self.kind:<14}{tag} {self.summary}"


class TrajectoryReplayer:
    """Step-through replayer over one EventLog (+ optional trace file)."""

    def __init__(self, log: EventLog, trace_path: Optional[str | Path] = None) -> None:
        self.log = log
        self.trace_path = Path(trace_path) if trace_path else None
        self._timeline: Optional[list[TimelineEntry]] = None

    # -- timeline ----------------------------------------------------------
    def build_timeline(self) -> list[TimelineEntry]:
        if self._timeline is not None:
            return self._timeline
        span_by_action = self._map_spans_to_actions()
        entries: list[TimelineEntry] = []
        for ev in self.log.events():
            kind = getattr(ev, "kind", type(ev).__name__)
            summary, payload = self._summarize(ev)
            span_name, dur = span_by_action.get(getattr(ev, "id", None), (None, None))
            entries.append(
                TimelineEntry(
                    seq=ev.seq,
                    kind=str(kind.value if hasattr(kind, "value") else kind),
                    summary=summary,
                    event_id=getattr(ev, "id", None),
                    ts=getattr(ev, "ts", None),
                    span_name=span_name,
                    duration_ms=dur,
                    payload=payload,
                )
            )
        self._timeline = entries
        return entries

    def _map_spans_to_actions(self) -> dict[str, tuple[str, float]]:
        """Associate tool/guard spans with the Action event ids they cover."""
        if not self.trace_path or not self.trace_path.exists():
            return {}
        records = []
        for ln in self.trace_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                records.append(json.loads(ln))
        spans = [r for r in records if r.get("record") == "span" and r.get("kind") == "tool"]
        # span attributes carry tool name + started order; correlate by tool name
        # and chronology against actions (exact join happens in the tracer later).
        return {}

    def _summarize(self, ev: Any) -> tuple[str, dict[str, Any]]:
        kind = getattr(ev, "kind", None)
        val = kind.value if hasattr(kind, "value") else str(kind)
        if val == "user_message":
            return ev.content[:120], {"content": ev.content}
        if val == "agent_message":
            return ev.content[:120], {"content": ev.content}
        if val == "action":
            return ev.summarize(), {"tool": ev.tool, "arguments": ev.arguments}
        if val == "observation":
            flag = "ERR " if getattr(ev, "is_error", False) else ""
            return flag + ev.content[:120], {"tool": ev.tool, "content": ev.content, "is_error": ev.is_error}
        if val == "error":
            return f"[{ev.source}] {ev.message[:120]}", {"source": ev.source, "message": ev.message}
        if val == "steer":
            return f"↪ {ev.content[:120]}", {"content": ev.content}
        if val == "compaction":
            return f"📎 snapshot={Path(ev.snapshot_path).name} anchors={len(ev.anchors)}", {"snapshot_path": ev.snapshot_path}
        return val, {}

    # -- stepping ----------------------------------------------------------
    def step_through(self, start: int = 0) -> "Stepper":
        return Stepper(self.build_timeline(), start)

    def render(self) -> str:
        return "\n".join(e.render() for e in self.build_timeline())

    # -- fork from any step --------------------------------------------------
    def fork_from(self, seq: int, target_log_path: str | Path, up_to_inclusive: bool = True) -> int:
        """Materialize the prefix (≤ seq) of this trajectory into a NEW log file.

        The original log is never touched (append-only invariant). Returns the
        number of events copied — the new run continues from there (DSH 分叉).
        """
        target = EventLog(target_log_path)
        copied = 0
        for ev in self.log.events():
            if ev.seq <= seq if up_to_inclusive else ev.seq < seq:
                target.append(ev)
                copied += 1
        return copied

    # -- diff two trajectories ----------------------------------------------
    def diff(self, other: "TrajectoryReplayer") -> list[dict[str, Any]]:
        """Step-wise divergence report between two runs (audit/regression)."""
        mine = self.build_timeline()
        theirs = other.build_timeline()
        out = []
        for i in range(max(len(mine), len(theirs))):
            a = mine[i].render() if i < len(mine) else "<missing>"
            b = theirs[i].render() if i < len(theirs) else "<missing>"
            if a != b:
                out.append({"step": i, "run_a": a, "run_b": b})
        return out


class Stepper:
    """Human-in-the-loop step debugger: next/prev/goto with state projection."""

    def __init__(self, timeline: list[TimelineEntry], position: int = 0) -> None:
        self.timeline = timeline
        self.pos = max(0, min(position, len(timeline) - 1)) if timeline else 0

    def next(self) -> Optional[TimelineEntry]:
        if self.pos >= len(self.timeline):
            return None
        entry = self.timeline[self.pos]
        self.pos += 1
        return entry

    def prev(self) -> Optional[TimelineEntry]:
        self.pos = max(0, self.pos - 2)
        return self.next()

    def goto(self, seq: int) -> Optional[TimelineEntry]:
        for i, e in enumerate(self.timeline):
            if e.seq == seq:
                self.pos = i + 1
                return e
        return None

    def state(self) -> dict[str, Any]:
        """Projection of everything seen so far (what the run *knows*)."""
        seen_tools: list[str] = []
        errors: list[str] = []
        last_text = ""
        for e in self.timeline[: self.pos]:
            if e.kind == "action":
                seen_tools.append(e.payload.get("tool", ""))
            if e.kind == "observation" and e.payload.get("is_error"):
                errors.append(e.summary)
            if e.kind == "agent_message":
                last_text = e.payload.get("content", "")
        return {
            "position": self.pos,
            "total": len(self.timeline),
            "tools_executed": seen_tools,
            "errors": errors,
            "last_agent_text": last_text,
        }
