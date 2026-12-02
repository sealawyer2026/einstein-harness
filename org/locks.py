"""org.locks — L4 组织层：写锁互斥（collab-v2 T1 的 Python 侧对接）。

协议原文（collab-v2 T1）：任何写共享资源的动作，写前查锁、写时上锁、写完释放。
- 锁文件放 var/locks/<name>.lock（与 bash tools.sh 共享同一目录）
- 锁内容：owner | epoch | duration_min | reason
- 死锁清理：超过 duration 的锁自动视为失效（tools.sh 是 30 分钟默认，这里按锁内声明）
- 与 tools.sh 的文件格式兼容：同样一行文本、grep 时间戳可解析

本模块是独立实现（不调 bash），但读写同一目录同一格式，两边可互相接手对方的锁。
零框架代码复制、不改既有 collab 文件。
"""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DEFAULT_DURATION_MIN = 5          # collab tools.sh 默认 5 分钟
STALE_SWEEP_MIN = 30              # 协议死锁红线：>30 分钟自动失效

_TS_RE = re.compile(r"\d{10,}")


def _now() -> float:
    return time.time()


@dataclass
class LockInfo:
    name: str
    owner: str
    acquired_at: float               # epoch seconds
    duration_min: float
    reason: str

    @property
    def expired(self) -> bool:
        return (_now() - self.acquired_at) > self.duration_min * 60

    @property
    def stale_beyond_protocol(self) -> bool:
        """超过协议 30 分钟死锁红线（即使 duration 声明更长）。"""
        return (_now() - self.acquired_at) > STALE_SWEEP_MIN * 60

    def to_line(self) -> str:
        """与 collab/tools.sh 兼容的单行格式（grep 时间戳可解析）。"""
        return f"{self.owner} | {int(self.acquired_at)} | {int(self.duration_min)}min | {self.reason}"

    @staticmethod
    def from_line(name: str, line: str) -> "LockInfo":
        parts = [p.strip() for p in line.split("|")]
        owner = parts[0] if parts and parts[0] else "unknown"
        ts_m = _TS_RE.search(line)
        ts = int(ts_m.group(0)) if ts_m else 0
        mins_m = re.search(r"(\d+)\s*min", line)
        mins = float(mins_m.group(1)) if mins_m else DEFAULT_DURATION_MIN
        reason = parts[-1] if len(parts) > 3 else (parts[3] if len(parts) > 3 else "manual")
        return LockInfo(name=name, owner=owner, acquired_at=float(ts), duration_min=mins, reason=reason)


class LockConflict(RuntimeError):
    """持锁者冲突：资源被别的活实体持有。"""

    def __init__(self, info: LockInfo) -> None:
        super().__init__(
            f"lock '{info.name}' held by {info.owner} "
            f"(expires in {max(0, int(info.duration_min * 60 - (_now() - info.acquired_at)))}s): {info.reason}"
        )
        self.info = info


class LockManager:
    """collab/locks/ 目录上的写锁互斥（进程内 + 跨进程生效：文件即状态）。

    用法::

        lm = LockManager()                     # 真实 collab 目录
        lm = LockManager(path=tmpdir)          # 冒烟夹具
        with lm.acquire("example-resource", owner="einstein"):
            ...写共享资源...
    """

    def __init__(self, path: str | Path = os.path.join(os.path.dirname(__file__), "..", "var", "locks")) -> None:
        self.dir = Path(path)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._held: dict[str, LockInfo] = {}   # 本进程持有的锁（release 校验用）

    # ------------------------------------------------------------ internal
    def _lock_path(self, name: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
        return self.dir / f"{safe}.lock"

    def _read(self, name: str) -> Optional[LockInfo]:
        p = self._lock_path(name)
        if not p.exists():
            return None
        line = p.read_text(encoding="utf-8").strip().splitlines()[0] if p.read_text(encoding="utf-8").strip() else ""
        return LockInfo.from_line(name, line) if line else None

    def _write(self, info: LockInfo) -> None:
        self._lock_path(info.name).write_text(info.to_line() + "\n", encoding="utf-8")

    # ------------------------------------------------------------ public
    def check(self, name: str) -> Optional[LockInfo]:
        """查锁：返回当前持锁信息；过期死锁就地清理并返回 None（协议 T1 死锁清理）。"""
        info = self._read(name)
        if info is None:
            return None
        if info.expired:
            # 死锁：声明时长已过 → 自动失效（与 tools.sh check_lock 行为一致）
            self._lock_path(name).unlink(missing_ok=True)
            self._held.pop(name, None)
            return None
        return info

    def acquire(
        self,
        name: str,
        owner: str,
        duration_min: float = DEFAULT_DURATION_MIN,
        reason: str = "harness op",
        wait_seconds: float = 0.0,
        poll_interval: float = 0.2,
    ) -> LockInfo:
        """写前上锁。冲突时抛 LockConflict，或（wait_seconds>0）自旋等待至超时。"""
        deadline = _now() + wait_seconds
        while True:
            cur = self.check(name)   # 先清死锁再判冲突
            if cur is None:
                info = LockInfo(name=name, owner=owner, acquired_at=_now(),
                                duration_min=duration_min, reason=reason)
                # O_EXCL 语义：目录共享时防两进程同时抢——写后回读校验 owner
                self._write(info)
                back = self._read(name)
                if back and back.owner == owner and abs(back.acquired_at - info.acquired_at) < 2:
                    self._held[name] = info
                    return info
                cur = back  # 被别人抢先了 → 按冲突处理
            if _now() >= deadline:
                raise LockConflict(cur)
            time.sleep(poll_interval)

    def release(self, name: str, owner: str) -> bool:
        """写完释放。只允许持锁者本人解锁（防误删他人活锁）。"""
        info = self._read(name)
        if info is None:
            self._held.pop(name, None)
            return False
        if info.owner != owner:
            raise LockConflict(info)
        if info.expired:
            self._held.pop(name, None)
            self._lock_path(name).unlink(missing_ok=True)
            return False
        self._held.pop(name, None)
        self._lock_path(name).unlink(missing_ok=True)
        return True

    @contextmanager
    def held(self, name: str, owner: str, **kw):
        """with 用法：with lm.held("db", "einstein"): ...（异常也保证释放）。"""
        self.acquire(name, owner, **kw)
        try:
            yield self._held[name]
        finally:
            try:
                self.release(name, owner)
            except LockConflict:
                pass  # 锁已被死锁清理/他人接手时不再覆盖现场

    def sweep_stale(self) -> list[str]:
        """全目录死锁清扫：返回被清理的锁名（协议 30 分钟红线）。"""
        cleared = []
        for p in sorted(self.dir.glob("*.lock")):
            info = LockInfo.from_line(p.stem, p.read_text(encoding="utf-8").strip().splitlines()[0]
                                      if p.read_text(encoding="utf-8").strip() else "")
            if info.expired or info.stale_beyond_protocol:
                p.unlink(missing_ok=True)
                self._held.pop(info.name, None)
                cleared.append(info.name)
        return cleared

    def journal(self, path: Optional[str | Path] = None, entries: Optional[list[dict]] = None) -> list[dict]:
        """锁操作审计（JSONL，append-only）：谁在何时锁/放了哪个资源。"""
        path = Path(path) if path else self.dir / "locks-audit.jsonl"
        if entries is not None:
            with path.open("a", encoding="utf-8") as f:
                for e in entries:
                    f.write(json.dumps(e, ensure_ascii=False) + "\n")
        if not path.exists():
            return []
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
