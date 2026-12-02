"""cockpit.remote — L5 指挥层：远程干预接口（老板手机插话场景）。

设计文档 v1.4 L5：手机远程干预 = steer / approve / deny / cancel 四动词。
对应 OpenClaw 老板日常「在飞书插一句话改变 Agent 行为」的 harness 侧等价物。

四个动词（全部落审计 JSONL，事后可查）：
  steer(task_id, text)   —— 运行中转向：指令注入任务档案，下个 gather 步生效
                            （core.loop.AgentLoop.steer 的远程封装）
  approve(task_id)       —— 审批放行：guard ASK 卡片 → 放行 → resume
  deny(task_id, reason)  —— 审批驳回：DENY 观察注入，agent 收到拒绝原因
  cancel(task_id, reason)—— 取消任务：状态置 cancelled，比 deny 更强
                            （deny 拒单个动作；cancel 杀整个任务）

任务档案 TaskBoard（dashboard.py）是 remote 与看板的共享事实源：
  remote.upsert 状态 → 看板下一帧立即反映 → 老板手机刷新即见。
v0 是进程内单机接口（同机 OpenClaw 网关可直接调用）；HTTP 薄壳属于后续 wire 层。
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from .dashboard import TaskBoard, TaskRecord

#: 干预动作审计记录签名（可注入自定义落盘器；默认 JSONL append）
Auditor = Callable[[dict[str, Any]], None]


class RemoteControlError(RuntimeError):
    pass


class _DefaultAuditor:
    """JSONL append-only 干预审计（Sentinel 审计轨迹同款）。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, rec: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


class RemoteControl:
    """老板的遥控器：四个动词全部可从手机触发（经通道层转发到本接口）。"""

    VALID_VERBS = ("steer", "approve", "deny", "cancel")

    def __init__(
        self,
        tasks: TaskBoard,
        audit_path: str | Path = "cockpit/remote_audit.jsonl",
        #: task_id → 执行通道。loop 注入后 approve/deny 才真正驱动 core.loop；
        #: steer 注入 SteerSink；测试可注入哑通道。
        loops: Optional[dict[str, Any]] = None,
        auditor: Optional[Auditor] = None,
        #: 干预后通知回调（如飞书推送「已转向/已放行」）；默认静默
        notify: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.tasks = tasks
        self.audit = auditor or _DefaultAuditor(audit_path)
        self.loops: dict[str, Any] = loops or {}
        self.notify = notify

    # ------------------------------------------------------------ plumbing
    def bind_loop(self, task_id: str, loop: Any) -> None:
        """把一个 core.loop.AgentLoop（或 InterruptController 等执行通道）绑到任务上。"""
        self.loops[task_id] = loop

    def _record(self, verb: str, task_id: str, detail: dict[str, Any], ok: bool = True) -> None:
        self.audit({
            "remote_id": uuid.uuid4().hex[:10],
            "ts": time.time(),
            "verb": verb,
            "task_id": task_id,
            "ok": ok,
            **detail,
        })

    def _notify(self, verb: str, text: str) -> None:
        if self.notify is not None:
            try:
                self.notify(verb, text)
            except Exception:  # noqa: BLE001 — 通知失败不阻断干预本身
                pass

    def _require_task(self, task_id: str) -> TaskRecord:
        rec = self.tasks.latest_by_task().get(task_id)
        if rec is None:
            raise RemoteControlError(f"unknown task '{task_id}' — 看板上没有这个任务")
        return rec

    # ------------------------------------------------------------ ① steer
    def steer(self, task_id: str, text: str) -> TaskRecord:
        """运行中转向：把老板的插话注入任务，下个 gather 步生效（Pi 式 mid-run pivot）。"""
        rec = self._require_task(task_id)
        if rec.status not in ("running", "paused_ask", "interrupted"):
            raise RemoteControlError(f"task '{task_id}' is {rec.status}, cannot steer a dead task")
        loop = self.loops.get(task_id)
        if loop is not None and hasattr(loop, "steer"):
            loop.steer(text)                      # core.loop 真转向
        rec = TaskRecord(**{**rec.__dict__, "detail": f"老板插话: {text[:60]}", "status": "running"})
        self.tasks.upsert(rec)
        self._record("steer", task_id, {"text": text})
        self._notify("steer", f"✅ 任务 {task_id} 已转向: {text[:40]}")
        return rec

    # ------------------------------------------------------------ ② approve
    def approve(self, task_id: str, action_id: str = "") -> TaskRecord:
        """审批放行：paused_ask 任务 → 放行待批动作（决定）。

        v0.4.1 (audit 2026-12-02): 本方法原内嵌 ``loop.resume()``，而 README
        快速上手与冒烟 #16 的调用方在 approve 后又显式 resume —— 同一动作被
        执行两次（探针实测）。现改为 approve=决定、resume=续跑（单一显式步骤）。
        """
        rec = self._require_task(task_id)
        if rec.status != "paused_ask":
            raise RemoteControlError(f"task '{task_id}' is {rec.status}, nothing pending approval")
        aid = action_id or rec.pending_action_id
        if not aid:
            raise RemoteControlError(f"task '{task_id}' has no pending action id")
        loop = self.loops.get(task_id)
        if loop is not None and hasattr(loop, "approve"):
            loop.approve(aid)                     # decision only — caller resumes
        rec = TaskRecord(**{**rec.__dict__, "status": "running", "pending_action_id": "",
                            "pending_reason": "", "detail": f"老板已批准动作 {aid}（待 resume 续跑）"})
        self.tasks.upsert(rec)
        self._record("approve", task_id, {"action_id": aid})
        self._notify("approve", f"✅ 任务 {task_id} 动作 {aid} 已放行")
        return rec

    # ------------------------------------------------------------ ③ deny
    def deny(self, task_id: str, reason: str = "老板驳回") -> TaskRecord:
        """审批驳回：拒绝待批动作（决定，不内嵌 resume）。

        v0.4.1: 同 approve——deny 原内嵌 ``loop.resume()``，与调用方的 resume
        叠加导致拒绝观察注入两次。语义对齐：deny=决定，resume=续跑。
        """
        rec = self._require_task(task_id)
        if rec.status != "paused_ask":
            raise RemoteControlError(f"task '{task_id}' is {rec.status}, nothing pending approval")
        aid = rec.pending_action_id
        if not aid:
            raise RemoteControlError(f"task '{task_id}' has no pending action id")
        loop = self.loops.get(task_id)
        if loop is not None and hasattr(loop, "deny"):
            loop.deny(aid, reason=reason)         # decision only — caller resumes
        rec = TaskRecord(**{**rec.__dict__, "status": "denied", "pending_action_id": "",
                            "pending_reason": "", "detail": f"老板驳回: {reason[:60]}（待 resume 注入拒绝观察）"})
        self.tasks.upsert(rec)
        self._record("deny", task_id, {"action_id": aid, "reason": reason})
        self._notify("deny", f"⛔ 任务 {task_id} 动作 {aid} 已驳回")
        return rec

    # ------------------------------------------------------------ ④ cancel
    def cancel(self, task_id: str, reason: str = "老板叫停") -> TaskRecord:
        """取消任务：比 deny 强——deny 拒单个动作，cancel 杀整个任务。"""
        rec = self._require_task(task_id)
        if rec.status in ("done", "cancelled"):
            raise RemoteControlError(f"task '{task_id}' already {rec.status}")
        loop = self.loops.get(task_id)
        if loop is not None and hasattr(loop, "cancel"):
            loop.cancel(reason=reason)
        rec = TaskRecord(**{**rec.__dict__, "status": "cancelled", "pending_action_id": "",
                            "pending_reason": "", "detail": f"老板叫停: {reason[:60]}"})
        self.tasks.upsert(rec)
        self._record("cancel", task_id, {"reason": reason})
        self._notify("cancel", f"⚫ 任务 {task_id} 已取消")
        return rec

    # ------------------------------------------------------------ 便捷入口
    def dispatch(self, verb: str, task_id: str, *, text: str = "", reason: str = "",
                 action_id: str = "") -> TaskRecord:
        """手机侧统一入口：dispatch("approve", "t-001") —— 四动词一台路由。"""
        if verb not in self.VALID_VERBS:
            raise RemoteControlError(f"unknown verb '{verb}' — valid: {self.VALID_VERBS}")
        if verb == "steer":
            return self.steer(task_id, text or reason)
        if verb == "approve":
            return self.approve(task_id, action_id=action_id)
        if verb == "deny":
            return self.deny(task_id, reason=reason or "老板驳回")
        return self.cancel(task_id, reason=reason or "老板叫停")

    # ------------------------------------------------------------ 审计回看
    def audit_tail(self, n: int = 10) -> list[dict[str, Any]]:
        auditor = self.audit
        path = getattr(auditor, "path", None)
        if path is None or not Path(path).exists():
            return []
        lines = [ln for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [json.loads(ln) for ln in lines[-n:]]
