"""bus.events_bus — L4 事件总线：任务事件跨实体流转（collab-v2 T2 的 harness 侧）。

协议原文（collab-v2 T2）：A/B 收件箱 + C/D 事件文件 → harness 侧统一成
「主题发布/订阅 + JSONL append-only 持久化」：
- publish(topic, payload, sender)  → 追加一条事件到 events.jsonl
- subscribe(pattern)               → 立即可用的内存回调订阅（含通配符 `org.*`）
- replay(from_seq)                 → 按序重放全量/增量事件（DSH Trajectory 思想）
- 投递语义：发布即持久化；订阅者的回调失败不影响总线本身（回调错误被捕获计为
  undelivered，不崩总线）——扇出隔离。

零框架代码复制；JSONL 格式与 core.events/session 层同风格（append-only 单行 JSON）。
"""

from __future__ import annotations

import fnmatch
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional


@dataclass(frozen=True)
class BusEvent:
    """总线上的最小事件单元（任务事件跨实体流转的信封）。"""

    seq: int
    event_id: str
    topic: str                     # 例: workload.crew.task / org.proxy.lock
    sender: str                    # 发布者实体 id
    payload: dict[str, Any]
    ts: float = field(default_factory=time.time)

    def to_json(self) -> str:
        return json.dumps({
            "seq": self.seq, "event_id": self.event_id, "topic": self.topic,
            "sender": self.sender, "payload": self.payload, "ts": self.ts,
        }, ensure_ascii=False)

    @staticmethod
    def from_json(line: str) -> "BusEvent":
        d = json.loads(line)
        return BusEvent(seq=d["seq"], event_id=d["event_id"], topic=d["topic"],
                        sender=d["sender"], payload=d.get("payload", {}), ts=d.get("ts", 0.0))


Subscriber = Callable[[BusEvent], None]


class EventBus:
    """JSONL append-only 事件总线（跨实体任务事件流转）。

    用法::

        bus = EventBus(tmpdir / "events.jsonl")
        bus.subscribe("workload.*", lambda ev: ...)
        bus.publish("workload.crew.task", {"task": "..."}, sender="einstein")
        evs = bus.replay()          # 全量重放（重启恢复）
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._subs: dict[str, list[Subscriber]] = {}
        self._seq = self._last_seq()

    # ------------------------------------------------------------ state
    def _last_seq(self) -> int:
        if not self.path.exists():
            return -1
        last = -1
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        last = max(last, int(json.loads(line).get("seq", -1)))
                    except (json.JSONDecodeError, ValueError):
                        continue   # 坏行跳过，不崩重放
        return last

    # ------------------------------------------------------------ publish
    def publish(self, topic: str, payload: Optional[dict[str, Any]] = None,
                sender: str = "unknown") -> BusEvent:
        """持久化一条事件并扇出给匹配的订阅者（回调失败隔离，不崩总线）。"""
        self._seq += 1
        ev = BusEvent(seq=self._seq, event_id=uuid.uuid4().hex[:12],
                      topic=topic, sender=sender, payload=dict(payload or {}))
        with self.path.open("a", encoding="utf-8") as f:
            f.write(ev.to_json() + "\n")
        self._fanout(ev)
        return ev

    def _fanout(self, ev: BusEvent) -> None:
        for pattern, subs in list(self._subs.items()):
            if fnmatch.fnmatchcase(ev.topic, pattern):
                for fn in list(subs):
                    try:
                        fn(ev)
                    except Exception:  # noqa: BLE001 — 扇出隔离
                        continue

    # ------------------------------------------------------------ subscribe
    def subscribe(self, pattern: str, fn: Subscriber) -> str:
        """注册订阅（fnmatch 通配符，如 `workload.*` / `org.proxy.lock`）。"""
        self._subs.setdefault(pattern, []).append(fn)
        return f"{pattern}#{len(self._subs[pattern])}"

    def unsubscribe(self, pattern: str, fn: Subscriber) -> bool:
        subs = self._subs.get(pattern, [])
        if fn in subs:
            subs.remove(fn)
            return True
        return False

    # ------------------------------------------------------------ replay
    def replay(self, from_seq: int = -1) -> list[BusEvent]:
        """按序重放：from_seq 之后的事件（含 from_seq 本身用 from_seq-1）。

        进程重启后总线状态恢复 = 重放 JSONL（append-only 天然可重放）。
        """
        out: list[BusEvent] = []
        if not self.path.exists():
            return out
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = BusEvent.from_json(line)
                except (json.JSONDecodeError, KeyError):
                    continue
                if ev.seq >= from_seq:
                    out.append(ev)
        return out

    def tail(self, n: int = 20) -> list[BusEvent]:
        return self.replay()[-n:]

    def topics(self) -> list[str]:
        return sorted({ev.topic for ev in self.replay()})

    def events_by(self, sender: str) -> list[BusEvent]:
        return [ev for ev in self.replay() if ev.sender == sender]
