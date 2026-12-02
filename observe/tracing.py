"""observe.tracing — two-level trace/span observability (OpenAI Agents SDK idea).

Zero framework code copied: only the *shape* is absorbed —
    trace  = one end-to-end workflow execution (root container)
    span   = a timed region inside it; spans nest via parent_id

Span kinds (workflow / run / tool) mirror the design doc §1.7. Every record is
a JSONL line, append-only, so the file itself is replayable (same invariant as
core.events). ``Tracer`` is a plain object — no global state, no background
threads; callers close spans explicitly or via context manager.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


SPAN_WORKFLOW = "workflow"
SPAN_RUN = "run"          # one agent loop turn (gather→act→verify)
SPAN_TOOL = "tool"        # one tool execution
SPAN_GUARD = "guard"      # one gatekeeper decision
SPAN_LLM = "llm"          # one model call


@dataclass
class Span:
    """A timed region. ``status``: running | ok | error."""

    id: str
    trace_id: str
    parent_id: Optional[str]
    name: str
    kind: str
    started_at: str
    ended_at: Optional[str] = None
    status: str = "running"
    error: Optional[str] = None
    attributes: dict[str, Any] = field(default_factory=dict)

    def duration_ms(self) -> Optional[float]:
        if not self.ended_at:
            return None
        from datetime import datetime as dt

        fmt = "%Y-%m-%dT%H:%M:%S.%f"
        try:
            a = dt.strptime(self.started_at.split("+")[0][:26], fmt)
            b = dt.strptime(self.ended_at.split("+")[0][:26], fmt)
            return (b - a).total_seconds() * 1000.0
        except Exception:
            return None


@dataclass
class Trace:
    """A workflow-level container of spans."""

    id: str
    name: str
    workflow_name: str
    started_at: str
    ended_at: Optional[str] = None
    status: str = "running"
    metadata: dict[str, Any] = field(default_factory=dict)


class Tracer:
    """Append-only JSONL tracer: one file, both trace and span records.

    Records carry ``{"record": "trace"|"span", ...}`` discriminants so the
    replay layer can rebuild the tree. Nesting = parent_id chain; the root
    span (kind=workflow) has parent_id=None.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._open_spans: dict[str, Span] = {}

    # -- internal ---------------------------------------------------------
    def _write(self, record: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    # -- traces -----------------------------------------------------------
    def start_trace(self, name: str, workflow_name: str, metadata: Optional[dict] = None) -> Trace:
        trace = Trace(
            id=uuid.uuid4().hex[:12],
            name=name,
            workflow_name=workflow_name,
            started_at=_now(),
            metadata=metadata or {},
        )
        self._write({"record": "trace", **asdict(trace)})
        return trace

    def end_trace(self, trace: Trace, status: str = "ok", error: Optional[str] = None) -> None:
        trace.ended_at = _now()
        trace.status = "error" if error else status
        if error:
            trace.metadata["error"] = error
        self._write({"record": "trace", **asdict(trace)})

    # -- spans ------------------------------------------------------------
    def start_span(
        self,
        trace: Trace,
        name: str,
        kind: str,
        parent: Optional[Span] = None,
        attributes: Optional[dict[str, Any]] = None,
    ) -> Span:
        span = Span(
            id=uuid.uuid4().hex[:12],
            trace_id=trace.id,
            parent_id=parent.id if parent else None,
            name=name,
            kind=kind,
            started_at=_now(),
            attributes=attributes or {},
        )
        self._open_spans[span.id] = span
        self._write({"record": "span", **asdict(span)})
        return span

    def end_span(self, span: Span, status: str = "ok", error: Optional[str] = None, attributes: Optional[dict] = None) -> None:
        span.ended_at = _now()
        span.status = "error" if error else status
        if error:
            span.error = error
        if attributes:
            span.attributes.update(attributes)
        self._open_spans.pop(span.id, None)
        self._write({"record": "span", **asdict(span)})

    # -- context helper ----------------------------------------------------
    class _SpanCtx:
        def __init__(self, tracer: "Tracer", span: Span) -> None:
            self.tracer, self.span = tracer, span

        def __enter__(self) -> Span:
            return self.span

        def __exit__(self, exc_type, exc, tb) -> None:
            if exc is not None:
                self.tracer.end_span(self.span, status="error", error=f"{type(exc).__name__}: {exc}")
            else:
                self.tracer.end_span(self.span, status="ok")

    def span(self, trace: Trace, name: str, kind: str, parent: Optional[Span] = None, attributes: Optional[dict] = None):
        return self._SpanCtx(self, self.start_span(trace, name, kind, parent=parent, attributes=attributes))

    # -- reads -------------------------------------------------------------
    def records(self) -> list[dict[str, Any]]:
        """Latest-version view of all records (append-only file → dedup by id).

        Each span/trace is written twice (start + end); the reader collapses
        them by id keeping the most recent line — the file itself stays
        append-only, exactly like the event chain.
        """
        if not self.path.exists():
            return []
        latest: dict[tuple, dict[str, Any]] = {}
        order: list[tuple] = []
        for ln in self.path.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            rec = json.loads(ln)
            key = (rec.get("record"), rec.get("id"))
            if key not in latest:
                order.append(key)
            latest[key] = rec
        return [latest[k] for k in order]

    def tree(self, trace_id: Optional[str] = None) -> dict[str, Any]:
        """Rebuild the span tree for a trace (latest trace when id omitted)."""
        traces = [r for r in self.records() if r["record"] == "trace"]
        spans = [r for r in self.records() if r["record"] == "span"]
        if trace_id is None:
            trace_id = traces[-1]["id"] if traces else None
        sel_traces = [t for t in traces if t["id"] == trace_id]
        sel_spans = [s for s in spans if s["trace_id"] == trace_id]

        def build(parent_id: Optional[str]) -> list[dict]:
            kids = [s for s in sel_spans if s["parent_id"] == parent_id]
            nodes = []
            for s in sorted(kids, key=lambda x: x["started_at"]):
                node = {
                    "name": s["name"],
                    "kind": s["kind"],
                    "status": s["status"],
                    "duration_ms": _dur(s),
                }
                if s.get("attributes"):
                    node["attributes"] = s["attributes"]
                children = build(s["id"])
                if children:
                    node["children"] = children
                nodes.append(node)
            return nodes

        return {"trace": sel_traces[-1] if sel_traces else None, "spans": build(None)}


def _dur(span_record: dict[str, Any]) -> Optional[float]:
    from datetime import datetime as dt

    fmt = "%Y-%m-%dT%H:%M:%S.%f"
    try:
        a = dt.strptime(span_record["started_at"].split("+")[0][:26], fmt)
        b = dt.strptime(span_record["ended_at"].split("+")[0][:26], fmt)
        return round((b - a).total_seconds() * 1000.0, 3)
    except Exception:
        return None
