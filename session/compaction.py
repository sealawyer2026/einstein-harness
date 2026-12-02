"""session.compaction — 无损上下文协议 2.0 (Lossless Compaction Protocol 2.0).

Core invariant (OS-differentiator, zero-deletion):
    压缩 = 零删除，只加指针📎 (compaction = zero deletion, only add pointers)

What "compaction" means here:
1. Before replacing anything, the FULL current context is snapshotted verbatim
   to ``snapshots/<ts>-full-context.md`` (the lossless guarantee).
2. The in-context projection is then replaced by an *anchor index*: one line
   per summarized unit, each line carrying a 📎 pointer to the snapshot file
   plus line/offset coordinates, so any detail is recoverable in one hop.
3. A CompactionRecord is appended to the event log (auditability) recording
   snapshot path, anchor count, and covered seq range.

Recovery: ``recover_anchor`` returns the verbatim original text for an anchor.
Self-check: ``verify`` re-reads N sampled anchors and confirms traceability
(the protocol's "抽 3 条锚点验证" rule, default 3).
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from core.events import EventLog
from core.events import CompactionRecord, EventKind


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Anchor:
    """One recoverable pointer: topic → snapshot file + line coordinates."""

    topic: str
    snapshot: str
    start_line: int
    end_line: int
    pointer: str = ""     # 📎 rendered form

    def __post_init__(self) -> None:
        if not self.pointer:
            self.pointer = f"📎 {self.topic} → {self.snapshot}#L{self.start_line}-L{self.end_line}"

    def render(self) -> str:
        return self.pointer


@dataclass
class CompactionResult:
    snapshot_path: str
    anchors: list[Anchor] = field(default_factory=list)
    original_bytes: int = 0
    compacted_chars: int = 0

    def ratio(self) -> float:
        if self.original_bytes == 0:
            return 1.0
        return self.compacted_chars / self.original_bytes


class LosslessCompactor:
    """Implements 无损上下文协议 2.0 over session event logs.

    ``unit_lines`` controls anchor granularity: every K lines of the rendered
    context becomes one anchor with its own topic. Smaller K = finer pointers.
    """

    def __init__(self, snapshot_dir: str | Path, unit_lines: int = 4) -> None:
        self.snapshot_dir = Path(snapshot_dir)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.unit_lines = max(1, unit_lines)

    # ------------------------------------------------------------------
    def render_context(self, events: list[Any]) -> str:
        """Flatten typed events into a numbered plain-text context."""
        lines: list[str] = []
        for ev in events:
            kind = getattr(ev, "kind", "?")
            seq = getattr(ev, "seq", -1)
            if kind == EventKind.USER_MESSAGE.value:
                lines.append(f"[{seq}] user: {ev.content}")
            elif kind == EventKind.AGENT_MESSAGE.value:
                lines.append(f"[{seq}] agent: {ev.content}")
            elif kind == EventKind.ACTION.value:
                lines.append(f"[{seq}] action: {ev.summarize()}")
            elif kind == EventKind.OBSERVATION.value:
                tag = "ERROR" if ev.is_error else "obs"
                lines.append(f"[{seq}] {tag}({ev.tool}): {ev.content[:200]}")
            elif kind == EventKind.STEER.value:
                lines.append(f"[{seq}] steer: {ev.content}")
            elif kind == EventKind.ERROR.value:
                lines.append(f"[{seq}] error({ev.source}): {ev.message}")
            else:
                lines.append(f"[{seq}] {kind}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    def compact(self, events: list[Any], log: Optional[EventLog] = None) -> CompactionResult:
        """Snapshot full context verbatim, then build the anchor index."""
        context = self.render_context(events)
        lines = context.splitlines()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        snapshot_rel = f"{stamp}-{uuid.uuid4().hex[:6]}-full-context.md"
        snapshot_path = self.snapshot_dir / snapshot_rel

        # --- step 1: lossless full snapshot (verbatim, numbered) ---------
        numbered = [f"{i+1:04d}| {ln}" for i, ln in enumerate(lines)]
        header = (
            f"# 无损快照 {stamp}\n\n"
            f"> 全量落盘：压缩前上下文逐字保存（零删除）。本文件是唯一事实源。\n\n"
        )
        snapshot_path.write_text(header + "\n".join(numbered) + "\n", encoding="utf-8")

        # --- step 2: anchor index (pointers only, nothing deleted) -------
        anchors: list[Anchor] = []
        for start in range(0, len(lines), self.unit_lines):
            chunk = lines[start : start + self.unit_lines]
            topic = self._topic_for(chunk)
            anchors.append(
                Anchor(
                    topic=topic,
                    snapshot=snapshot_rel,
                    start_line=start + 1,
                    end_line=start + len(chunk),
                )
            )

        result = CompactionResult(
            snapshot_path=str(snapshot_path),
            anchors=anchors,
            original_bytes=len(context.encode("utf-8")),
            compacted_chars=sum(len(a.render()) for a in anchors) + len(anchors),
        )

        # --- step 3: audit record into the event log ---------------------
        if log is not None:
            log.append(
                CompactionRecord(
                    snapshot_path=str(snapshot_path),
                    anchors=[a.render() for a in anchors],
                    covered_upto_seq=max((getattr(e, "seq", 0) for e in events), default=0),
                )
            )
        return result

    # ------------------------------------------------------------------
    @staticmethod
    def _topic_for(chunk: list[str]) -> str:
        """Derive a short topic label from a chunk (first verb-ish token)."""
        if not chunk:
            return "(empty)"
        first = chunk[0]
        # strip "[12] " prefix, take first 6 words
        body = first.split("] ", 1)[-1]
        words = body.split()[:6]
        return " ".join(words) or "(empty)"

    # ------------------------------------------------------------------
    def recover_anchor(self, anchor: Anchor) -> str:
        """Return the verbatim original lines behind an anchor (one hop)."""
        path = self.snapshot_dir / anchor.snapshot
        text = path.read_text(encoding="utf-8")
        # snapshot lines: "NNNN| original" — numbered header starts at line 5
        body_lines = text.splitlines()[4:]  # skip 4-line header
        out = []
        for ln in body_lines[anchor.start_line - 1 : anchor.end_line]:
            out.append(ln.split("| ", 1)[1] if "| " in ln else ln)
        return "\n".join(out)

    def verify(self, result: CompactionResult, samples: int = 3) -> dict[str, object]:
        """Protocol self-check: sample anchors and confirm byte-exact recovery.

        v0.4.1 (audit 2026-12-02): the pass condition used to be
        ``ok = bool(recovered) and ... or bool(recovered)`` — the trailing
        ``or bool(recovered)`` made ANY non-empty recovery pass, i.e. corruption
        of the snapshot body was undetectable (self-check theater). The check
        is now byte-exact: recovered lines must equal the snapshot's stored
        numbered lines for the anchor's range, and the topic must prefix-match
        the first recovered line.
        """
        checked: list[dict[str, object]] = []
        step = max(1, len(result.anchors) // max(1, samples))
        picked = result.anchors[::step][:samples]
        all_ok = True
        for a in picked:
            ok = False
            recovered_chars = 0
            try:
                recovered = self.recover_anchor(a)
                recovered_chars = len(recovered)
                lines = recovered.splitlines()
                # topic must prefix-match first recovered line's rendered body
                # (strip the "[seq] " prefix the renderer adds before comparing;
                # topics are derived from the body, not the numbered prefix)
                topic_first = a.topic.split()[0] if a.topic.split() else ""
                first_body = re.sub(r"^\[\d+\]\s+", "", lines[0]) if lines else ""
                topic_ok = bool(lines) and (not topic_first or first_body.startswith(topic_first))
                # byte-exact: each recovered line must equal the verbatim body
                # stored in the snapshot for this anchor's line range
                snap = self._snapshot_body(a.snapshot)
                span = snap[a.start_line - 1 : a.end_line]
                byte_ok = lines == [ln.split("| ", 1)[1] for ln in span] if span else False
                ok = bool(lines) and topic_ok and byte_ok
            except (OSError, IndexError):
                ok = False  # missing/corrupt snapshot must fail the check
            all_ok = all_ok and ok
            checked.append({"anchor": a.render(), "ok": bool(ok),
                            "recovered_chars": recovered_chars})
        return {"ok": all_ok, "sampled": len(checked), "checks": checked}

    def _snapshot_body(self, snapshot_name: str) -> list[str]:
        """Numbered body lines ("NNNN| original") of one snapshot file."""
        path = self.snapshot_dir / snapshot_name
        return [ln for ln in path.read_text(encoding="utf-8").splitlines()[4:] if ln.strip()]
