"""orchestrate.resume — explicit subagent checkpoint-resume.

EH 0.4.2 refinement #2 (hardening series:):
  Industry pattern: a helper stopped by a
  restart, crash or usage limit can be continued in its own conversation,
  optionally automatically (delegation.auto_resume).

EH architecture already supports time-travel (CheckpointStore + run
resume_from / start_from). What was missing is the *explicit surface*:

  - ResumeStore     — crash ledger: which session crashed, where, why
  - ResumeService   — list / resume / auto-resume decisions
  - eh resume <id>  — CLI surface (wired in cli.py)

Design notes:
  - resume == replay: we never re-run completed supersteps; the event chain
    is the single source of truth (append-only, lossless)
  - auto-resume has a guard: attempts counter per session, max 3, so a
    poison graph cannot loop forever (operator intervenes on the 4th)
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from orchestrate.graph import CheckpointStore, Graph, GraphResult

LEDGER_DEFAULT = Path("var/resume-ledger.jsonl")
MAX_AUTO_ATTEMPTS = 3


@dataclass
class CrashRecord:
    session_id: str
    graph_id: str
    store_path: str
    reason: str                    # "crash" | "usage_limit" | "restart" | "error"
    detail: str = ""
    last_superstep: int = 0
    ts: float = field(default_factory=time.time)
    attempts: int = 0
    resolved: bool = False

    def to_json(self) -> str:
        return json.dumps({
            "session_id": self.session_id, "graph_id": self.graph_id,
            "store_path": str(self.store_path), "reason": self.reason,
            "detail": self.detail[:400], "last_superstep": self.last_superstep,
            "ts": self.ts, "attempts": self.attempts, "resolved": self.resolved,
        }, ensure_ascii=False)

    @staticmethod
    def from_json(line: str) -> "CrashRecord":
        d = json.loads(line)
        return CrashRecord(**{k: d[k] for k in
                              ("session_id", "graph_id", "store_path", "reason")
                              if k in d} |
                            {k: d[k] for k in
                             ("detail", "last_superstep", "ts", "attempts", "resolved")
                             if k in d})


class ResumeStore:
    """Append-only crash ledger (JSONL). One line per crash event."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else LEDGER_DEFAULT
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, rec: CrashRecord) -> CrashRecord:
        rec.ts = time.time()
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(rec.to_json() + "\n")
        return rec

    def load_all(self) -> list[CrashRecord]:
        if not self.path.exists():
            return []
        out: list[CrashRecord] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(CrashRecord.from_json(line))
                except Exception:
                    continue
        return out

    def latest_for(self, session_id: str) -> Optional[CrashRecord]:
        """Most recent unresolved crash record for a session."""
        recs = [r for r in self.load_all()
                if r.session_id == session_id and not r.resolved]
        return recs[-1] if recs else None

    def mark_resolved(self, session_id: str, at_superstep: int) -> None:
        recs = self.load_all()
        for r in reversed(recs):
            if r.session_id == session_id and not r.resolved:
                r.resolved = True
                r.last_superstep = at_superstep
        # rewrite resolved flags (ledger stays append-only for history,
        # but resolution state is rewritten — it is metadata, not evidence)
        with open(self.path, "w", encoding="utf-8") as f:
            for r in recs:
                f.write(r.to_json() + "\n")


class ResumeService:
    """Decide + execute resume from crash ledger + checkpoint store."""

    def __init__(self, store: ResumeStore | None = None,
                 auto_resume: bool = False) -> None:
        self.store = store or ResumeStore()
        self.auto_resume = auto_resume    # EH config: orchestrate.auto_resume

    # ── inspect ──
    def pending(self) -> list[CrashRecord]:
        seen: dict[str, CrashRecord] = {}
        for r in self.store.load_all():
            if not r.resolved:
                seen[r.session_id] = r     # latest wins
        return sorted(seen.values(), key=lambda r: -r.ts)

    # ── record a crash (call from run-loop exception path) ──
    def report_crash(self, session_id: str, graph_id: str,
                     store_path: str | Path, reason: str,
                     detail: str = "") -> CrashRecord:
        prev = self.store.latest_for(session_id)
        cp_store = CheckpointStore(store_path)
        cp = cp_store.latest()
        rec = CrashRecord(
            session_id=session_id, graph_id=graph_id,
            store_path=str(store_path), reason=reason, detail=detail,
            last_superstep=cp.superstep if cp else 0,
            attempts=(prev.attempts if prev else 0) + 1,
        )
        return self.store.record(rec)

    # ── resume ──
    def can_auto_resume(self, rec: CrashRecord) -> bool:
        return (self.auto_resume
                and rec.reason in ("crash", "restart", "error")
                and rec.attempts <= MAX_AUTO_ATTEMPTS)

    def resume(self, graph: Graph, session_id: str,
               ctx: Optional[dict] = None,
               max_supersteps: int = 32) -> Optional[GraphResult]:
        """Resume a crashed session by replaying from its latest checkpoint.

        Returns GraphResult on success, None if there was nothing to resume.
        Marks the ledger resolved on a clean finish.
        """
        rec = self.store.latest_for(session_id)
        if rec is None:
            return None
        cp_store = CheckpointStore(rec.store_path)
        result = graph.run({}, cp_store, ctx=ctx,
                           max_supersteps=max_supersteps,
                           start_from=rec.last_superstep)
        if result.stopped_reason == "":
            self.store.mark_resolved(session_id, result.supersteps)
        return result
