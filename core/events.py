"""core.events — typed Action/Observation event chain (OpenHands-inspired).

Design rules (from Einstein-Harness design doc v1.4):
- All traffic between agent steps is a *typed* event, serialized to JSON.
- The event stream is **append-only**: records are never mutated or deleted,
  which gives full-trajectory auditability (DSH Trajectory idea).
- Every event carries a monotonic ``seq`` assigned by the owning EventLog,
  an id, a timestamp, and an optional parent id so branching sessions can
  reference their origin point.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterator, Literal, Optional

from pydantic import BaseModel, Field


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class EventKind(str, Enum):
    """Discriminant for the event union."""

    SYSTEM_PROMPT = "system_prompt"
    USER_MESSAGE = "user_message"
    AGENT_MESSAGE = "agent_message"
    ACTION = "action"
    OBSERVATION = "observation"
    ERROR = "error"
    COMPACTION = "compaction"  # lossless-compaction anchor record
    STEER = "steer"  # mid-run redirection (Pi-style)
    METRIC = "metric"


class EventBase(BaseModel):
    """Envelope fields stamped by the owning EventLog (id/seq/ts)."""

    id: Optional[str] = None
    seq: int = -1
    ts: Optional[str] = None
    parent_id: Optional[str] = None


class Action(EventBase):
    """A typed tool invocation proposed by the agent."""

    kind: Literal[EventKind.ACTION] = EventKind.ACTION
    tool: str = Field(..., description="Registered tool name")
    arguments: dict[str, Any] = Field(default_factory=dict)
    thought: Optional[str] = Field(None, description="Optional reasoning trace")

    def summarize(self, max_len: int = 120) -> str:
        body = json.dumps(self.arguments, ensure_ascii=False)
        return f"{self.tool}({body[:max_len]}{'…' if len(body) > max_len else ''})"


class Observation(EventBase):
    """The typed result of executing an Action (OpenHands symmetry)."""

    kind: Literal[EventKind.OBSERVATION] = EventKind.OBSERVATION
    action_id: str = Field(..., description="id of the Action this observes")
    tool: str
    content: str
    is_error: bool = False
    metrics: dict[str, Any] = Field(default_factory=dict)


class AgentMessage(EventBase):
    kind: Literal[EventKind.AGENT_MESSAGE] = EventKind.AGENT_MESSAGE
    content: str


class UserMessage(EventBase):
    kind: Literal[EventKind.USER_MESSAGE] = EventKind.USER_MESSAGE
    content: str


class SystemPrompt(EventBase):
    kind: Literal[EventKind.SYSTEM_PROMPT] = EventKind.SYSTEM_PROMPT
    content: str


class ErrorObservation(EventBase):
    kind: Literal[EventKind.ERROR] = EventKind.ERROR
    source: str = Field(..., description="loop|guard|tool|session")
    message: str


class CompactionRecord(EventBase):
    """Anchor record written when lossless compaction runs (zero deletion)."""

    kind: Literal[EventKind.COMPACTION] = EventKind.COMPACTION
    snapshot_path: str
    anchors: list[str] = Field(default_factory=list, description="📎 anchor lines")
    covered_upto_seq: int


class SteerRecord(EventBase):
    """Mid-run steering injected between steps (Pi-style mid-run pivot)."""

    kind: Literal[EventKind.STEER] = EventKind.STEER
    content: str


Event = Action | Observation | AgentMessage | UserMessage | SystemPrompt | ErrorObservation | CompactionRecord | SteerRecord

_EVENT_CLASSES: dict[str, type[BaseModel]] = {
    EventKind.ACTION.value: Action,
    EventKind.OBSERVATION.value: Observation,
    EventKind.AGENT_MESSAGE.value: AgentMessage,
    EventKind.USER_MESSAGE.value: UserMessage,
    EventKind.SYSTEM_PROMPT.value: SystemPrompt,
    EventKind.ERROR.value: ErrorObservation,
    EventKind.COMPACTION.value: CompactionRecord,
    EventKind.STEER.value: SteerRecord,
    EventKind.METRIC.value: SteerRecord,  # metrics piggyback on steer shape for v0
}


class EventLog:
    """Append-only typed event log with JSONL persistence.

    The log owns ``seq`` numbering and ``id`` assignment so callers cannot
    produce gaps or duplicates. Reading is a plain generator, which makes
    replay/fork trivial (DSH Trajectory replay idea).
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seq: int = -1

    # -- writing ---------------------------------------------------------
    def append(self, event: Event) -> BaseModel & Any:
        """Stamp id/seq/ts onto a copy of *event*, persist, return the stamped copy."""
        self._seq += 1
        stamped = event.model_copy(
            update={
                "id": getattr(event, "id", None) or uuid.uuid4().hex[:12],
                "seq": self._seq,
                "ts": getattr(event, "ts", None) or _now_iso(),
                "parent_id": getattr(event, "parent_id", None),
            }
        )
        with self.path.open("a", encoding="utf-8") as f:
            f.write(stamped.model_dump_json() + "\n")
        return stamped

    # -- reading ---------------------------------------------------------
    def iter_events(self) -> Iterator[BaseModel]:
        """Replay all events in order (the log is the single source of truth).

        Header/link/marker records (``record`` key) are skipped — they belong
        to the session layer, not the event chain.
        """
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                record = json.loads(line)
                if "record" in record:
                    continue  # meta/link record — session-layer, not an event
                cls = _EVENT_CLASSES.get(record.get("kind", ""), None)
                if cls is None:
                    raise ValueError(f"unknown event kind in log: {record.get('kind')!r}")
                yield cls.model_validate(record)

    def events(self) -> list[BaseModel]:
        return list(self.iter_events())

    @property
    def last_seq(self) -> int:
        return self._seq

    def rewind_to(self, seq: int) -> None:
        """Truncate in-memory counter after a fork (files stay append-only)."""
        self._seq = seq
