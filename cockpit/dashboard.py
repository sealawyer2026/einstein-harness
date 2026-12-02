"""cockpit.dashboard — L5 指挥层：任务看板（老板一屏总览）。

设计文档 v1.4 L5：目标下达 · 任务看板 · 手机远程干预 · 审批卡片。

看板聚合四类事实（全部只读投影，不侵入运行时）：
  1. 实体状态 —— org.registry.EntityRegistry（实体四形态分布 + 关键实体卡）
  2. 运行中任务 —— runs/ 目录下的任务档案（cockpit/remote.py 写入的状态文件）
  3. 守门审批队列 —— guard.gatekeeper.AuditTrail 中的 ASK + cockpit 决议缓存
  4. 今日事件流 —— bus.events_bus.EventBus 最近事件（组织脉搏）

产出：单一 markdown 看板（手机可读），render_board()。
数据缺失降级：看板永不因某一部分缺数据而崩——缺哪块标哪块「暂无数据」。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

# cockpit 依赖单向：只读 org / guard / bus 的公开接口，不被它们反向依赖


# --------------------------------------------------------------------------
# 任务档案：remote.py 写、dashboard.py 读（指挥层内部的单一体）
# --------------------------------------------------------------------------

@dataclass
class TaskRecord:
    """一个运行中/已完结任务的档案（remote 侧写入，看板侧渲染）。"""

    task_id: str
    title: str
    owner: str = "einstein"          # 法定代理人 / 责任实体
    status: str = "running"          # running | paused_ask | interrupted | done | denied | cancelled
    detail: str = ""
    entity: str = ""                 # 执行实体（B-sector id 可空）
    pending_action_id: str = ""      # guard ASK 待审批动作
    pending_reason: str = ""
    created_ts: float = field(default_factory=time.time)
    updated_ts: float = field(default_factory=time.time)

    STATUS_ICON = {
        "running": "🟢 运行中",
        "paused_ask": "🟡 待审批",
        "interrupted": "🟠 已暂停",
        "done": "✅ 完成",
        "denied": "⛔ 被拒",
        "cancelled": "⚫ 已取消",
    }

    def to_json(self) -> str:
        return json.dumps({
            "task_id": self.task_id, "title": self.title, "owner": self.owner,
            "status": self.status, "detail": self.detail, "entity": self.entity,
            "pending_action_id": self.pending_action_id, "pending_reason": self.pending_reason,
            "created_ts": self.created_ts, "updated_ts": self.updated_ts,
        }, ensure_ascii=False)

    @staticmethod
    def from_json(line: str) -> "TaskRecord":
        d = json.loads(line)
        return TaskRecord(**d)

    def render_line(self) -> str:
        icon = self.STATUS_ICON.get(self.status, self.status)
        line = f"- {icon} **{self.title}** `{self.task_id}`"
        if self.entity:
            line += f" · 执行: {self.entity}"
        if self.status == "paused_ask" and self.pending_action_id:
            line += f" · 待批动作 `{self.pending_action_id}`: {self.pending_reason[:60]}"
        if self.detail:
            line += f" — {self.detail[:80]}"
        return line


class TaskBoard:
    """runs/ 目录的 append-only 任务档案簿（JSONL；看板与 remote 的共享事实源）。

    状态迁移永远追加新记录（append-only 审计口径），``latest_by_task`` 取每任务
    最新一条作为当前状态投影。
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def upsert(self, rec: TaskRecord) -> TaskRecord:
        rec.updated_ts = time.time()
        with self.path.open("a", encoding="utf-8") as f:
            f.write(rec.to_json() + "\n")
        return rec

    def _all(self) -> list[TaskRecord]:
        if not self.path.exists():
            return []
        return [TaskRecord.from_json(ln) for ln in self.path.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def latest_by_task(self) -> dict[str, TaskRecord]:
        out: dict[str, TaskRecord] = {}
        for rec in self._all():
            out[rec.task_id] = rec   # 后写覆盖 = 最新状态
        return out

    def active(self) -> list[TaskRecord]:
        live = [r for r in self.latest_by_task().values()
                if r.status in ("running", "paused_ask", "interrupted")]
        return sorted(live, key=lambda r: (-{"paused_ask": 2, "interrupted": 1}.get(r.status, 0), -r.updated_ts))

    def finished(self, limit: int = 10) -> list[TaskRecord]:
        done = [r for r in self.latest_by_task().values() if r.status in ("done", "denied", "cancelled")]
        return sorted(done, key=lambda r: -r.updated_ts)[:limit]


# --------------------------------------------------------------------------
# 看板渲染器
# --------------------------------------------------------------------------

class CockpitDashboard:
    """聚合 registry + TaskBoard + 守门 audit + 总线事件 → markdown 看板。"""

    def __init__(
        self,
        tasks: TaskBoard,
        registry: Optional[Any] = None,        # org.registry.EntityRegistry
        guard_audit_path: Optional[str | Path] = None,
        bus: Optional[Any] = None,             # bus.events_bus.EventBus
        title: str = "🧭 Einstein-Harness 指挥看板",
    ) -> None:
        self.tasks = tasks
        self.registry = registry
        self.guard_audit_path = Path(guard_audit_path) if guard_audit_path else None
        self.bus = bus
        self.title = title

    # -- section: 实体状态 ---------------------------------------------------
    def _section_entities(self) -> list[str]:
        lines = ["## 实体状态", ""]
        if self.registry is None:
            lines.append("> 注册表未接入（暂无数据）")
            return lines
        try:
            summary = self.registry.forms_summary()
            total = self.registry.total_entries()
            lines.append(f"**注册实体 {total}**（collab-v2 四形态）")
            lines.append("")
            lines.append("| 形态 | 条目 | 说明 |")
            lines.append("|---|---|---|")
            for form, label in (("A-resident", "A 常驻"), ("B-sector", "B 事业部 Agent"),
                                ("C-acp", "C ACP 端点"), ("D-launchd", "D launchd 服务")):
                lines.append(f"| {form} | {summary.get(form, 0)} | {label} |")
            lines.append("")
            # 关键实体健康卡（只展示前 5 个 A/B 形态，避免看板爆炸）
            key = [e for e in self.registry.by_form("A-resident")][:5]
            if key:
                lines.append("<details><summary>关键实体</summary>")
                lines.append("")
                for e in key:
                    lines.append(f"- `{e.id}` {e.name}（{e.dept or '—'}）")
                lines.append("")
                lines.append("</details>")
        except Exception as exc:  # noqa: BLE001 — 看板降级原则
            lines.append(f"> 注册表读取失败（降级显示）: {exc}")
        return lines

    # -- section: 运行中任务 ---------------------------------------------------
    def _section_tasks(self) -> list[str]:
        lines = ["## 运行中任务", ""]
        active = self.tasks.active()
        done = self.tasks.finished(limit=5)
        if not active:
            lines.append("> 暂无运行中任务" + ("（全部完结 ✅）" if done else "（全部清空 ✅）"))
        else:
            for rec in active:
                lines.append(rec.render_line())
        if done:
            lines.append("")
            lines.append("<details><summary>近期完结</summary>")
            lines.append("")
            for rec in done:
                lines.append(rec.render_line())
            lines.append("")
            lines.append("</details>")
        return lines

    # -- section: 审批队列 ---------------------------------------------------
    def _section_approvals(self) -> list[str]:
        lines = ["## 守门审批队列", ""]
        # 任务侧的 paused_ask（remote 视角，带 task_id 可直接 approve/deny）
        asks = [r for r in self.tasks.latest_by_task().values() if r.status == "paused_ask"]
        if not asks and not (self.guard_audit_path and self.guard_audit_path.exists()):
            lines.append("> 队列清空，无需老板决策 ✅")
            return lines
        if asks:
            lines.append("**待审批任务卡**（手机上回复：`批准 <task_id>` / `驳回 <task_id>`）")
            lines.append("")
            for r in asks:
                lines.append(f"- 🟡 `{r.task_id}` {r.title} — {r.pending_reason[:70]}")
            lines.append("")
        if self.guard_audit_path and self.guard_audit_path.exists():
            try:
                from guard.gatekeeper import AuditTrail
                trail = AuditTrail(self.guard_audit_path)
                asks_audit = [rec for rec in trail.tail(50) if rec.verdict == "ask"]
                if asks_audit:
                    lines.append(f"<details><summary>守门 ASK 记录（近 50 条决策中 {len(asks_audit)} 条）</summary>")
                    lines.append("")
                    for rec in asks_audit[-5:]:
                        lines.append(f"- `{rec.action_id}` {rec.tool}: {rec.reason[:70]}")
                    lines.append("")
                    lines.append("</details>")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"> 审计读取失败（降级显示）: {exc}")
        return lines

    # -- section: 事件脉搏 ---------------------------------------------------
    def _section_pulse(self, limit: int = 8) -> list[str]:
        lines = ["## 组织脉搏（最近事件）", ""]
        if self.bus is None:
            lines.append("> 事件总线未接入")
            return lines
        try:
            events = self.bus.replay()
            if not events:
                lines.append("> 总线尚无事件")
                return lines
            for ev in events[-limit:]:
                ts = time.strftime("%H:%M:%S", time.localtime(ev.ts))
                lines.append(f"- `{ts}` **{ev.sender}** → {ev.topic}: `{json.dumps(ev.payload, ensure_ascii=False)[:80]}`")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"> 总线读取失败（降级显示）: {exc}")
        return lines

    # -- render -------------------------------------------------------------
    def render_board(self) -> str:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime())
        head = [
            f"# {self.title}",
            f"> 生成时间 {stamp} · L5 指挥层只读投影 · 数据缺失自动降级",
            "",
        ]
        body: list[str] = []
        for sec in (self._section_entities, self._section_tasks,
                    self._section_approvals, self._section_pulse):
            body.extend(sec())
            body.append("")
        return "\n".join(head + body).rstrip() + "\n"

    def write_board(self, out_path: str | Path) -> Path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(self.render_board(), encoding="utf-8")
        return p
