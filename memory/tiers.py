"""memory.tiers — Letta-style four-tier memory ladder (亿忆引擎 v0).

Tier ladder (cold → hot):
    T3 archival  : immutable long-term records, JSONL append-only, searchable
    T2 files     : markdown files curated by MemFS (versioned via git-adjacent diffs)
    T1 rag       : embedded chunks for semantic recall (v0: lexical inverted index,
                   embedding hook left as an interface so a real vector store
                   can be swapped in without changing callers)
    T0 blocks    : always-in-context core memory blocks (persona / human / project),
                   Letta "self-editing memory" semantics: replace/insert/rethink

Promotion path: archival → files → blocks (hot path up), demotion writes back
down, so no record is ever lost when it leaves a hotter tier (零删除).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --------------------------------------------------------------------------
# T0 — core memory blocks (always in context, self-editable)
# --------------------------------------------------------------------------

@dataclass
class MemoryBlock:
    """One always-in-context block with Letta self-edit operations."""

    label: str                     # e.g. "persona", "human", "project"
    content: str
    limit_chars: int = 2000

    # -- self-edit operations (Letta memory_replace/insert/rethink) --------
    def replace(self, old: str, new: str) -> str:
        if old not in self.content:
            raise ValueError(f"pattern not found in block '{self.label}'")
        self.content = self.content.replace(old, new, 1)
        return self._clamp()

    def insert(self, anchor: str, text: str) -> str:
        """Insert *text* right after the first line containing *anchor*."""
        lines = self.content.splitlines()
        for i, ln in enumerate(lines):
            if anchor in ln:
                lines.insert(i + 1, text)
                self.content = "\n".join(lines)
                return self._clamp()
        self.content += ("\n" if self.content else "") + text
        return self._clamp()

    def rethink(self, new_content: str) -> str:
        """Full rewrite with explicit intent (Letta rethink_memory)."""
        self.content = new_content
        return self._clamp()

    def _clamp(self) -> str:
        if len(self.content) > self.limit_chars:
            self.content = self.content[: self.limit_chars]
        return self.content


# --------------------------------------------------------------------------
# Embedding abstraction (swappable; v0 ships a lexical implementation)
# --------------------------------------------------------------------------

class Embedder:
    """Duck-typed embedder interface: embed(texts) -> list[list[float]]."""

    def embed(self, texts: list[str]) -> list[list[float]]:  # pragma: no cover
        raise NotImplementedError


_TOKEN = re.compile(r"[\w]+", re.UNICODE)


class LexicalEmbedder:
    """Character-ngram bag vectorizer — real, offline, dependency-free.

    Uses hashed character 3-grams instead of whitespace tokens so CJK text
    (no spaces between words) still yields meaningful overlap. Swap with a
    real embedding model for production semantic recall (interface-compatible).
    """

    def __init__(self, dim: int = 512, ngram: int = 3) -> None:
        self.dim = dim
        self.ngram = ngram

    def _grams(self, text: str) -> list[str]:
        t = text.lower().strip()
        if len(t) < self.ngram:
            return [t]
        return [t[i : i + self.ngram] for i in range(len(t) - self.ngram + 1)]

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for t in texts:
            counts = Counter(self._grams(t))
            v = [0.0] * self.dim
            for g, c in counts.items():
                v[int(hashlib.md5(g.encode("utf-8")).hexdigest()[:8], 16) % self.dim] += float(c)  # stable across processes (PYTHONHASHSEED-proof)
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            vectors.append([x / norm for x in v])
        return vectors


# --------------------------------------------------------------------------
# Tier store
# --------------------------------------------------------------------------

@dataclass
class MemoryRecord:
    id: str
    tier: str                      # blocks | files | rag | archival
    content: str
    meta: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_now)


class TieredMemory:
    """The four-tier ladder with real storage + recall.

    Layout under ``root``:
        archival.jsonl            (T3 append-only)
        files/*.md                (T2 markdown, MemFS-projected)
        rag/chunks.json + index   (T1 lexical/semantic)
        blocks.json               (T0 persistent blocks)
    """

    def __init__(self, root: str | Path, embedder: Any | None = None) -> None:
        self.root = Path(root)
        self.files_dir = self.root / "files"
        self.rag_dir = self.root / "rag"
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.rag_dir.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder or LexicalEmbedder()
        self.blocks: dict[str, MemoryBlock] = {}
        self._rag_chunks: list[dict[str, Any]] = []
        self._rag_vectors: list[list[float]] = []
        self._load()

    # -- persistence ------------------------------------------------------
    def _load(self) -> None:
        blocks_path = self.root / "blocks.json"
        if blocks_path.exists():
            for label, c in json.loads(blocks_path.read_text(encoding="utf-8")).items():
                self.blocks[label] = MemoryBlock(label=label, content=c)
        chunks_path = self.rag_dir / "chunks.json"
        if chunks_path.exists():
            self._rag_chunks = json.loads(chunks_path.read_text(encoding="utf-8"))
            self._rag_vectors = self.embedder.embed([c["content"] for c in self._rag_chunks])

    def save(self) -> None:
        (self.root / "blocks.json").write_text(
            json.dumps({k: b.content for k, b in self.blocks.items()}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        (self.rag_dir / "chunks.json").write_text(
            json.dumps(self._rag_chunks, ensure_ascii=False, indent=1), encoding="utf-8"
        )

    # ------------------------------------------------------------------
    # T3 archival
    # ------------------------------------------------------------------
    def archive(self, content: str, meta: Optional[dict[str, Any]] = None) -> MemoryRecord:
        rec = MemoryRecord(id=uuid.uuid4().hex[:12], tier="archival", content=content, meta=meta or {})
        with (self.root / "archival.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec.__dict__, ensure_ascii=False) + "\n")
        return rec

    def search_archival(self, query: str, limit: int = 5) -> list[MemoryRecord]:
        """Substring + token-overlap ranked scan over archival JSONL."""
        tokens = [t.lower() for t in _TOKEN.findall(query)]
        scored: list[tuple[float, MemoryRecord]] = []
        path = self.root / "archival.jsonl"
        if not path.exists():
            return []
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            d = json.loads(line)
            content_l = d["content"].lower()
            score = sum(1.0 for t in tokens if t in content_l)
            if score > 0:
                scored.append((score, MemoryRecord(id=d["id"], tier="archival", content=d["content"], meta=d.get("meta", {}))))
        scored.sort(key=lambda p: -p[0])
        return [r for _, r in scored[:limit]]

    # ------------------------------------------------------------------
    # T2 files (markdown projection; MemFS owns versioning)
    # ------------------------------------------------------------------
    def write_file(self, name: str, content: str) -> Path:
        if not name.endswith(".md"):
            name += ".md"
        p = self.files_dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def read_file(self, name: str) -> str:
        if not name.endswith(".md"):
            name += ".md"
        return (self.files_dir / name).read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # T1 rag
    # ------------------------------------------------------------------
    def index(self, chunk_id: str, content: str, meta: Optional[dict[str, Any]] = None) -> None:
        self._rag_chunks.append({"id": chunk_id, "content": content, "meta": meta or {}})
        self._rag_vectors = self.embedder.embed([c["content"] for c in self._rag_chunks])

    def recall(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        if not self._rag_chunks:
            return []
        qv = self.embedder.embed([query])[0]
        scored = []
        for chunk, vec in zip(self._rag_chunks, self._rag_vectors):
            dot = sum(a * b for a, b in zip(qv, vec))
            scored.append((dot, chunk))
        scored.sort(key=lambda p: -p[0])
        return [{**c, "score": round(s, 4)} for s, c in scored[:top_k]]

    # ------------------------------------------------------------------
    # T0 blocks
    # ------------------------------------------------------------------
    def set_block(self, label: str, content: str, limit_chars: int = 2000) -> MemoryBlock:
        blk = MemoryBlock(label=label, content=content, limit_chars=limit_chars)
        self.blocks[label] = blk
        return blk

    def render_blocks(self) -> str:
        """The always-in-context projection of T0 (fed into system prompt)."""
        if not self.blocks:
            return "(no core memory blocks)"
        return "\n\n".join(f"<block {b.label}>\n{b.content}\n</block>" for b in self.blocks.values())

    # ------------------------------------------------------------------
    # Promotion / demotion between tiers (records never lost)
    # ------------------------------------------------------------------
    def promote_to_files(self, record_id: str, filename: str) -> Path:
        rec = self._find_archival(record_id)
        return self.write_file(filename, f"# promoted from archival {rec.id}\n\n{rec.content}\n")

    def promote_to_rag(self, record_id: str) -> str:
        rec = self._find_archival(record_id)
        self.index(chunk_id=rec.id, content=rec.content, meta={"from": "archival"})
        return rec.id

    def _find_archival(self, record_id: str) -> MemoryRecord:
        for r in self.search_archival(record_id, limit=1000):
            if r.id == record_id:
                return r
        path = self.root / "archival.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines():
            d = json.loads(line)
            if d["id"] == record_id:
                return MemoryRecord(id=d["id"], tier="archival", content=d["content"], meta=d.get("meta", {}))
        raise KeyError(f"archival record not found: {record_id}")
