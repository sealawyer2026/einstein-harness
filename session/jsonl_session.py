"""session.jsonl_session — Pi-style branching JSONL sessions (L2 runtime).

A session is an append-only JSONL of typed events (core.events). Branching is
implemented as *new files pointing at a parent record*: nothing is ever
rewritten, so audit/replay stays intact (DSH Trajectory idea).

Capabilities:
- append typed events            → ``append``
- fork at any event (branch)     → ``fork``   (child session shares history up to seq)
- roll back to an earlier point  → ``rollback_to`` (returns a NEW session; old file untouched)
- sub-sessions (agent runs)      → ``spawn_subsession`` with link records both sides
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from core.events import Event, EventLog, _EVENT_CLASSES, EventKind


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class SessionMeta:
    """Header record (seq=-1 sentinel) describing a session file."""

    session_id: str
    parent_id: Optional[str] = None
    fork_at_seq: Optional[int] = None      # parent seq where this branch starts
    kind: str = "main"                     # main | branch | sub
    created_at: str = field(default_factory=_now)
    label: str = ""


class Session:
    """One JSONL session file: meta header + append-only typed events."""

    def __init__(self, root: str | Path, meta: SessionMeta) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.meta = meta
        self.path = self.root / f"{meta.session_id}.jsonl"
        self.log = EventLog(self.path)
        if not self.path.exists():
            self._write_meta()

    # ------------------------------------------------------------------
    def _write_meta(self) -> None:
        with self.path.open("w", encoding="utf-8") as f:
            f.write(json.dumps({"record": "meta", **self.meta.__dict__}, ensure_ascii=False) + "\n")

    def read_meta(self) -> SessionMeta:
        with self.path.open("r", encoding="utf-8") as f:
            first = json.loads(f.readline())
        return SessionMeta(**{k: v for k, v in first.items() if k != "record"})

    # ------------------------------------------------------------------
    def append(self, event: Event) -> Any:
        return self.log.append(event)

    def events(self) -> list[Any]:
        return self.log.events()

    # ------------------------------------------------------------------
    # Branching / rollback / sub-sessions
    # ------------------------------------------------------------------
    def fork(self, label: str = "") -> "Session":
        """Create a branch sharing history up to current last seq.

        The child file gets its own meta header + a copy of all parent records,
        so it is fully self-contained and replayable (Pi branch semantics,
        materialized as files — no shared mutable state).
        """
        child_meta = SessionMeta(
            session_id=uuid.uuid4().hex[:12],
            parent_id=self.meta.session_id,
            fork_at_seq=self.log.last_seq,
            kind="branch",
            label=label,
        )
        child = Session(self.root, child_meta)
        # materialize shared history (append-only into child file)
        with child.path.open("a", encoding="utf-8") as out:
            for ev in self.log.iter_events():
                out.write(ev.model_dump_json() + "\n")
        child.log.rewind_to(self.log.last_seq)
        return child

    def rollback_to(self, seq: int, label: str = "") -> "Session":
        """Rollback = fork truncated at *seq*; the original file is never touched."""
        if seq < 0:
            raise ValueError("seq must be >= 0")
        rolled = self.fork(label=label or f"rollback@{seq}")
        keep = [ev for ev in rolled.log.iter_events() if ev.seq <= seq]
        # rewrite child file: meta + kept prefix (only the *new* file is rewritten)
        with rolled.path.open("w", encoding="utf-8") as out:
            out.write(json.dumps({"record": "meta", **rolled.meta.__dict__}, ensure_ascii=False) + "\n")
            for ev in keep:
                out.write(ev.model_dump_json() + "\n")
        rolled.log.rewind_to(seq)
        return rolled

    def spawn_subsession(self, label: str, scope_events: Optional[list[str]] = None) -> "Session":
        """Sub-session for a delegated task (e.g. one sub-agent run).

        A link record is appended on both sides, giving bidirectional
        provenance without shared state.
        """
        sub_meta = SessionMeta(
            session_id=uuid.uuid4().hex[:12],
            parent_id=self.meta.session_id,
            fork_at_seq=self.log.last_seq,
            kind="sub",
            label=label,
        )
        sub = Session(self.root, sub_meta)
        link_out = {"record": "link", "child": sub.meta.session_id, "kind": "sub", "label": label, "ts": _now()}
        link_in = {"record": "link", "parent": self.meta.session_id, "kind": "parent", "ts": _now()}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(link_out, ensure_ascii=False) + "\n")
        with sub.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(link_in, ensure_ascii=False) + "\n")
        return sub

    # ------------------------------------------------------------------
    def tree(self) -> dict[str, Any]:
        """Ancestry chain of this session (for trajectory UIs)."""
        chain = [{"session": self.meta.session_id, "kind": self.meta.kind, "label": self.meta.label}]
        parent = self.meta.parent_id
        while parent:
            p_path = self.root / f"{parent}.jsonl"
            if not p_path.exists():
                break
            p = Session(self.root, Session.read_meta_file(p_path))
            chain.append({"session": p.meta.session_id, "kind": p.meta.kind, "label": p.meta.label})
            parent = p.meta.parent_id
        return {"chain": chain}

    @staticmethod
    def open(root: str | Path, session_id: str) -> "Session":
        path = Path(root) / f"{session_id}.jsonl"
        meta = Session.read_meta_file(path)
        s = Session.__new__(Session)
        s.root = Path(root)
        s.meta = meta
        s.path = path
        s.log = EventLog(path)
        return s

    @staticmethod
    def read_meta_file(path: Path) -> SessionMeta:
        with path.open("r", encoding="utf-8") as f:
            first = json.loads(f.readline())
        return SessionMeta(**{k: v for k, v in first.items() if k != "record"})


class SessionStore:
    """Directory of sessions in one root; lookup by id."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def new_main(self, label: str = "") -> Session:
        meta = SessionMeta(session_id=uuid.uuid4().hex[:12], kind="main", label=label)
        return Session(self.root, meta)

    def list_sessions(self) -> list[SessionMeta]:
        out = []
        for p in sorted(self.root.glob("*.jsonl")):
            try:
                out.append(Session.read_meta_file(p))
            except Exception:
                continue  # skip corrupt/foreign files instead of crashing listing
        return out
