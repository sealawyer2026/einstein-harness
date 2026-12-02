"""memory.memfs — git-style versioned markdown memory filesystem (亿忆 MemFS v0).

Design (from design doc v1.4 §1.3): Letta's hosted memory is opaque; MemFS is
a *transparent, local, git-like* memory store:
- every write is content-addressed (sha256) and diffed against the previous
  version → cheap version history without calling git binary
- read projects latest (or any pinned version) markdown
- revert restores a previous version as a NEW commit (never deletes history)
- double-write backup hook (双写备份) supported at commit time

Storage layout under root:
    objects/<sha256[:12]>        blob store (content-addressed)
    refs/<name>                  name → commit id (latest)
    log/<name>.jsonl             append-only commit history per file
"""

from __future__ import annotations

import hashlib
import json
import difflib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Commit:
    """One immutable version of one memory file."""

    commit_id: str          # short sha of (blob_sha + parent + ts)
    blob_sha: str
    name: str
    parent: Optional[str]
    ts: str
    message: str
    added_lines: int = 0
    removed_lines: int = 0


@dataclass
class MemFile:
    """Projected view: name → content + current commit."""

    name: str
    content: str
    commit: Optional[Commit] = None
    history_count: int = 0


class MemFS:
    """Versioned markdown memory filesystem — transparent & diffable."""

    def __init__(self, root: str | Path, backup_dir: Optional[str | Path] = None) -> None:
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.refs = self.root / "refs"
        self.logs = self.root / "log"
        for d in (self.objects, self.refs, self.logs):
            d.mkdir(parents=True, exist_ok=True)
        #: optional mirror directory; every commit also lands here verbatim (双写备份)
        self.backup_dir = Path(backup_dir) if backup_dir else None
        if self.backup_dir:
            self.backup_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # blob helpers
    # ------------------------------------------------------------------
    def _blob_sha(self, content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]

    def _put_blob(self, content: str) -> str:
        sha = self._blob_sha(content)
        p = self.objects / sha
        if not p.exists():
            p.write_text(content, encoding="utf-8")
        return sha

    def _get_blob(self, sha: str) -> str:
        return (self.objects / sha).read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # commit / read
    # ------------------------------------------------------------------
    def commit(self, name: str, content: str, message: str = "") -> Commit:
        """Write a new version. History is append-only; old blobs are shared."""
        if not name.endswith(".md"):
            name += ".md"
        parent = self._ref(name)
        blob_sha = self._put_blob(content)
        added = removed = 0
        if parent:
            old = self._get_blob(parent.blob_sha)
            diff = list(difflib.unified_diff(old.splitlines(), content.splitlines(), lineterm=""))
            added = sum(1 for ln in diff if ln.startswith("+") and not ln.startswith("+++"))
            removed = sum(1 for ln in diff if ln.startswith("-") and not ln.startswith("---"))
        commit_id = hashlib.sha256(f"{blob_sha}|{parent.commit_id if parent else ''}|{_now()}".encode()).hexdigest()[:12]
        c = Commit(
            commit_id=commit_id,
            blob_sha=blob_sha,
            name=name,
            parent=parent.commit_id if parent else None,
            ts=_now(),
            message=message or "update",
            added_lines=added,
            removed_lines=removed,
        )
        with (self.logs / f"{name}.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(c.__dict__, ensure_ascii=False) + "\n")
        (self.refs / name).write_text(commit_id, encoding="utf-8")
        if self.backup_dir:
            (self.backup_dir / name).write_text(content, encoding="utf-8")  # 双写
        return c

    def read(self, name: str, version: Optional[str] = None) -> str:
        """Read latest (or pinned) content of a memory file."""
        if not name.endswith(".md"):
            name += ".md"
        commit = self._resolve(name, version)
        if commit is None:
            raise KeyError(f"no such memory file: {name}")
        return self._get_blob(commit.blob_sha)

    def head(self, name: str) -> Optional[Commit]:
        return self._ref(name)

    # ------------------------------------------------------------------
    def history(self, name: str, limit: int = 20) -> list[Commit]:
        """Chronological commit list (oldest → newest)."""
        if not name.endswith(".md"):
            name += ".md"
        path = self.logs / f"{name}.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                out.append(Commit(**d))
        return out[-limit:]

    def diff(self, name: str, v1: Optional[str] = None, v2: Optional[str] = None) -> str:
        """Unified diff between two versions (default: parent → head)."""
        if not name.endswith(".md"):
            name += ".md"
        c2 = self._resolve(name, v2)
        c1 = self._resolve(name, v1, fallback_parent_of=c2)
        if c2 is None:
            raise KeyError(f"no such memory file: {name}")
        old = self._get_blob(c1.blob_sha) if c1 else ""
        new = self._get_blob(c2.blob_sha)
        return "\n".join(
            difflib.unified_diff(
                old.splitlines(), new.splitlines(),
                fromfile=f"{name}@{c1.commit_id if c1 else '∅'}",
                tofile=f"{name}@{c2.commit_id}", lineterm="",
            )
        )

    def revert(self, name: str, version: str, message: str = "") -> Commit:
        """Restore an old version as a NEW commit — history never rewritten."""
        content = self.read(name, version=version)
        return self.commit(name, content, message=message or f"revert to {version}")

    # ------------------------------------------------------------------
    def list_files(self) -> list[MemFile]:
        out = []
        for ref in sorted(self.refs.glob("*.md")):
            name = ref.name
            head = self._ref(name)
            if head:
                out.append(
                    MemFile(
                        name=name,
                        content=self._get_blob(head.blob_sha),
                        commit=head,
                        history_count=len(self.history(name)),
                    )
                )
        return out

    # -- internals --------------------------------------------------------
    def _ref(self, name: str) -> Optional[Commit]:
        p = self.refs / name
        if not p.exists():
            return None
        return self._find_commit(name, p.read_text(encoding="utf-8").strip())

    def _find_commit(self, name: str, commit_id: str) -> Optional[Commit]:
        for c in self.history(name, limit=100000):
            if c.commit_id == commit_id:
                return c
        return None

    def _resolve(self, name: str, version: Optional[str], fallback_parent_of: Optional[Commit] = None) -> Optional[Commit]:
        if version:
            return self._find_commit(name, version)
        # v1 default = parent of the head commit (diff head~1 → head)
        if fallback_parent_of is not None and fallback_parent_of.parent:
            return self._find_commit(name, fallback_parent_of.parent)
        return self._ref(name)
