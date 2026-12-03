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
import os
import subprocess
import tempfile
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
    # cloud backup (0.4.0): git remote push，无 remote 时降级为 bundle 导出
    # ------------------------------------------------------------------
    def push_backup(
        self,
        remote: Optional[str] = None,
        *,
        branch: str = "memfs-backup",
        runner: Optional[Any] = None,
        message: str = "",
    ) -> dict[str, Any]:
        """MemFS 云备份：把 objects/refs/log 全部作为一个 git 仓库推到 remote。

        策略（诚实降级，零静默）：
          1. 显式传 ``remote`` 或环境变量 ``EH_MEMFS_REMOTE`` 存在 → git push；
          2. 无 remote → 降级为 **bundle 导出**（``git bundle create`` 到 backups/，
             bundle 是合法 git 传输物，可 ``git clone bundle`` 一键恢复）。
          3. git 不可用/失败 → 返回 ok=False 与真实原因，绝不伪报成功。

        runner 注入（测试不出网）：Callable[[list[str], Path], subprocess.CompletedProcess]。
        导出文件与推送历史都 append-only，不碰记忆本体（备份失败不影响 commit）。
        """
        run = runner or subprocess.run
        remote_url = remote or os.environ.get("EH_MEMFS_REMOTE", "")
        backups_dir = self.root / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        out: dict[str, Any] = {
            "mode": "" , "remote": remote_url, "branch": branch,
            "ok": False, "degraded": False, "error": "",
            "bundle_path": "", "files_committed": len(self.list_files()),
        }

        # ---- 准备临时 git 仓（worktree = root 的 objects/refs/log/backups 只读打包）
        with tempfile.TemporaryDirectory(prefix="eh_memfs_push_") as td:
            repo = Path(td) / "repo"
            repo.mkdir()

            def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
                return run(["git", *args], cwd=repo, capture_output=True, text=True, check=check)

            def copytree(src: Path, dst: Path) -> None:
                if not src.exists():
                    return
                dst.mkdir(parents=True, exist_ok=True)
                for item in src.rglob("*"):
                    rel = item.relative_to(src)
                    target = dst / rel
                    if item.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.write_bytes(item.read_bytes())

            try:
                rc = git("init", "-b", branch, check=False)
                if rc.returncode != 0:
                    out["error"] = f"git init failed: {rc.stderr[:200]}"
                    return out
                git("config", "user.email", "memfs@einstein-harness.local")
                git("config", "user.name", "MemFS Backup")
                for d in ("objects", "refs", "log"):
                    copytree(self.root / d, repo / d)
                git("add", "-A", check=False)
                commit_msg = message or f"memfs backup {stamp} ({out['files_committed']} files)"
                rc = git("commit", "-m", commit_msg, check=False)
                if rc.returncode != 0 and "nothing to commit" not in (rc.stdout + rc.stderr):
                    out["error"] = f"git commit failed: {rc.stderr[:200]}"
                    return out

                if remote_url:
                    # --- 主路径：真推 remote（凭据交给 git 凭据助手/ssh，不落明文）
                    rc = git("remote", "add", "origin", remote_url, check=False)
                    rc = git("push", "-u", "origin", f"{branch}:{branch}", check=False)
                    if rc.returncode == 0:
                        out.update(mode="git_push", ok=True)
                        return out
                    # 推送失败 → 如实降级 bundle（保留失败原因）
                    out["error"] = f"git push failed: {(rc.stderr or rc.stdout)[:200]}"

                # --- 降级路径：bundle 导出（本地无 remote 或 push 失败）
                bundle = backups_dir / f"memfs-{stamp}.bundle"
                rc = git("bundle", "create", str(bundle), branch, check=False)
                if rc.returncode == 0 and bundle.exists() and bundle.stat().st_size > 0:
                    out.update(mode="bundle_export", degraded=True, ok=True,
                               bundle_path=str(bundle),
                               degraded_reason=out["error"] or "no remote configured (EH_MEMFS_REMOTE)")
                else:
                    out["error"] = out["error"] or f"git bundle failed: {rc.stderr[:200]}"
                return out
            except FileNotFoundError:
                out["error"] = "git binary not found（本机无 git，无法云备份）"
                return out
            except subprocess.TimeoutExpired as exc:
                out["error"] = f"git timeout: {exc}"
                return out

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
