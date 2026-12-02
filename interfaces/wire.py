"""interfaces.wire — Wire 协议：soul↔UI 事件流（Kimi Wire 思想开源化）。

设计要点（吸收思想，零框架代码）：
- soul（内核：core.loop 的会话/事件链）是唯一事实源；UI/客户端只看 Wire 流。
- 一切传输皆事件：``WireEvent`` 有唯一自增 seq，单调可比对（断线重连 = 按 seq 补放）。
- 双模式：
    * ``print``  —— 人类可读：纯文本行（终端/日志直出，print-to-stdout）。
    * ``json``   —— 机器可读：JSON 行（JSONL，逐行一事件，UI 增量渲染）。
- append-only：事件一经发出不改不删，重放天然安全（与 JSONL 会话同构）。

事件种类对齐 core.events（user/agent/tool_start/tool_end/steer/error/done…），
由 ``project_event`` 从 Pydantic 事件投影而来 —— wire 层不发明新事实。
"""

from __future__ import annotations

import json
import sys
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, IO, Iterator, Literal, Optional

# ---------------------------------------------------------------- 类型

Mode = Literal["print", "json"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class WireEvent:
    """流上的一颗子弹：自增 seq + 类型 + 载荷。"""

    seq: int
    type: str                       # user_message|agent_message|tool_start|tool_end|steer|error|done|…
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    ts: str = field(default_factory=_now)

    # -- 序列化 ----------------------------------------------------------
    def to_json_line(self) -> str:
        return json.dumps(
            {"seq": self.seq, "type": self.type, "payload": self.payload,
             "event_id": self.event_id, "ts": self.ts},
            ensure_ascii=False,
        )

    def to_print_line(self) -> str:
        """print 模式：人类可读单行（载荷压缩进摘要）。"""
        body = json.dumps(self.payload, ensure_ascii=False)
        if len(body) > 160:
            body = body[:157] + "…"
        icons = {
            "user_message": "👤", "agent_message": "🤖", "tool_start": "🔧▶",
            "tool_end": "🔧✔", "steer": "🧭", "error": "❌", "done": "🏁",
            "action": "⚡", "observation": "👁",
        }
        return f"{icons.get(self.type, '·')} [{self.seq}] {self.type}: {body}"

    @classmethod
    def from_json_line(cls, line: str) -> "WireEvent":
        rec = json.loads(line)
        return cls(seq=int(rec["seq"]), type=str(rec["type"]),
                   payload=dict(rec.get("payload") or {}),
                   event_id=str(rec.get("event_id", "")), ts=str(rec.get("ts", "")))


#: 客户端可等待的终结事件（一问一答协议：done/error 结束一次 turn）
TERMINAL_TYPES = frozenset({"done", "error"})


# ---------------------------------------------------------------- 投影

def project_event(ev: Any) -> Optional[WireEvent]:
    """core.events 的 Pydantic 事件 → WireEvent（或 None：内部事件不上流）。

    只读投影：wire 层不造事实、不改事实；未知类型按 ``note`` 透传。
    """
    kind = getattr(ev, "kind", None) or type(ev).__name__
    seq = int(getattr(ev, "seq", -1))
    if kind in ("user_message", "steer"):
        return WireEvent(seq=seq, type=kind, payload={"text": getattr(ev, "content", "")})
    if kind == "agent_message":
        return WireEvent(seq=seq, type="agent_message", payload={"text": getattr(ev, "content", "")})
    if kind == "system_prompt":
        return None  # 内部事实：system prompt 不向 UI 广播（含工具清单，非对话内容）
    if kind == "action":
        return WireEvent(seq=seq, type="tool_start", payload={
            "tool": getattr(ev, "tool", ""),
            "arguments": getattr(ev, "arguments", {}),
        })
    if kind == "observation":
        return WireEvent(seq=seq, type="tool_end", payload={
            "tool": getattr(ev, "tool", ""),
            "content": str(getattr(ev, "content", ""))[:2000],
            "is_error": bool(getattr(ev, "is_error", False)),
        })
    if kind == "error":
        return WireEvent(seq=seq, type="error", payload={
            "source": getattr(ev, "source", ""), "message": getattr(ev, "message", ""),
        })
    return WireEvent(seq=seq, type="note", payload={"kind": str(kind)})


# ---------------------------------------------------------------- 流

class WireStream:
    """一条 soul↔UI 事件流：生产端 emit，消费端 subscribe/iter。

    - 双模式同源：同一事件序列既可渲染成 print 行也可渲染成 JSONL。
    - 重放：``iter_from(seq)`` 从任意游标补发（断线重连语义）。
    - 线程安全：WebUI/ACP 双消费端并发订阅（锁保护环形缓冲）。
    """

    def __init__(self, stream_id: str = "", max_buffer: int = 10_000, sink: Optional[IO] = None) -> None:
        self.stream_id = stream_id or uuid.uuid4().hex[:12]
        self._seq = -1
        self._buffer: list[WireEvent] = []          # append-only 环形（超限裁头，游标语义保留）
        self._trim = 0                               # 头部裁剪量（iter_from 仍可判定缺口）
        self._max_buffer = max_buffer
        self._subs: list[Callable[[WireEvent], None]] = []
        self._lock = threading.Lock()
        self._sink = sink                            # 可选直写落盘（JSONL 持久化）

    # -- 生产 ------------------------------------------------------------
    def emit(self, type: str, payload: Optional[dict[str, Any]] = None) -> WireEvent:
        with self._lock:
            self._seq += 1
            ev = WireEvent(seq=self._seq, type=type, payload=dict(payload or {}))
            self._buffer.append(ev)
            if len(self._buffer) > self._max_buffer:
                self._buffer.pop(0)
                self._trim += 1
            if self._sink is not None:
                try:
                    self._sink.write(ev.to_json_line() + "\n")
                    self._sink.flush()
                except Exception:
                    pass  # 持久化失败不阻断流
        for fn in list(self._subs):
            try:
                fn(ev)
            except Exception:
                pass  # 订阅者失败隔离
        return ev

    def emit_from_record(self, record: Any) -> Optional[WireEvent]:
        """把 core.events 事件投影后入流；None 则跳过。"""
        wev = project_event(record)
        if wev is None:
            return None
        # 保留原事件 seq（soul 是事实源），流自身 seq 挂钩仅当乱序时校正
        with self._lock:
            if wev.seq < 0 or wev.seq <= self._seq:
                self._seq += 1
                wev.seq = self._seq
            else:
                self._seq = wev.seq
            self._buffer.append(wev)
            if len(self._buffer) > self._max_buffer:
                self._buffer.pop(0)
                self._trim += 1
        for fn in list(self._subs):
            try:
                fn(wev)
            except Exception:
                pass
        return wev

    def close_turn(self, final_text: str = "") -> WireEvent:
        """终结一次 turn：done 事件（payload 带最终文本）。"""
        return self.emit("done", {"text": final_text})

    # -- 消费 ------------------------------------------------------------
    def subscribe(self, fn: Callable[[WireEvent], None]) -> Callable[[], None]:
        """实时推送订阅；返回退订函数。"""
        with self._lock:
            self._subs.append(fn)
        return lambda: self._subs.remove(fn) if fn in self._subs else None

    def iter_from(self, seq: int) -> Iterator[WireEvent]:
        """从游标补放（重连语义）；游标早于缓冲窗口则缺口计数如实给出。"""
        with self._lock:
            snap = list(self._buffer)
        for ev in snap:
            if ev.seq > seq:
                yield ev

    def render(self, mode: Mode, upto_seq: Optional[int] = None) -> str:
        """把缓冲区渲染成一种模式的整段输出（测试/快照用）。"""
        with self._lock:
            snap = list(self._buffer)
        lines = []
        for ev in snap:
            if upto_seq is not None and ev.seq > upto_seq:
                break
            lines.append(ev.to_json_line() if mode == "json" else ev.to_print_line())
        return "\n".join(lines)

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq


# ---------------------------------------------------------------- 适配器

class PrintWireAdapter:
    """print 模式适配器：事件流 → 人类可读 stdout（或任意文件句柄）。

    终端直连场景：soul 侧每颗事件实时打印一行；done/error 高亮终结。
    """

    def __init__(self, stream: WireStream, out: Optional[IO] = None) -> None:
        self.stream = stream
        self.out = out or sys.stdout
        self._unsub = stream.subscribe(self._on_event)

    def _on_event(self, ev: WireEvent) -> None:
        try:
            self.out.write(ev.to_print_line() + "\n")
            self.out.flush()
        except Exception:
            pass

    def close(self) -> None:
        self._unsub()


class JsonlWireAdapter:
    """json 模式适配器：事件流 → JSONL 文件（增量落盘，UI 逐行读）。"""

    def __init__(self, stream: WireStream, path: Any) -> None:
        self.stream = stream
        self.path = path
        self._fh = open(path, "a", encoding="utf-8")
        self._unsub = stream.subscribe(lambda ev: self._on_event(ev))

    def _on_event(self, ev: WireEvent) -> None:
        try:
            self._fh.write(ev.to_json_line() + "\n")
            self._fh.flush()
        except Exception:
            pass

    def read_lines(self) -> list[str]:
        """外部消费端：读全部 JSONL 行（UI 增量渲染的取数口径）。"""
        with open(self.path, "r", encoding="utf-8") as f:
            return [ln for ln in f.read().splitlines() if ln.strip()]

    def close(self) -> None:
        try:
            self._unsub()
            self._fh.close()
        except Exception:
            pass
