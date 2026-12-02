"""cockpit.briefing — L5 指挥层：定时战报生成器。

设计文档 v1.4 L5 + OpenClaw 双时间层思想：cron（精确时刻）触发 →
本生成器聚合上一周期内的全部事实 → 一份 markdown 战报（老板手机可读）。

战报四要素（对齐老板「完成的动作 + 关键数字 + 踩过的坑」三要素记忆铁律）：
  1. 昨期指令执行情况 —— TaskBoard 中周期内完结任务（done/denied/cancelled）
  2. 关键数字 —— 事件总线计数 / 守门决策计数 / 实体注册规模
  3. 踩过的坑 —— 守门 DENY 记录 + 错误观察（error topic）
  4. 待办与请示 —— 仍在审批队列的任务（需要老板下一周期决策）

增量口径：用 EventBus 的 seq 游标（``since_seq``）做增量，不重复上报。
v0 纯同步生成；接入 OpenClaw cron 后即成定时战报（每日/每 N 小时）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .dashboard import TaskBoard


@dataclass
class BriefingState:
    """战报游标（上次报到哪了）——增量战报的记忆，JSON 持久化。"""

    last_seq: int = -1                # EventBus 游标
    last_brief_ts: float = 0.0
    brief_count: int = 0

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "last_seq": self.last_seq, "last_brief_ts": self.last_brief_ts,
            "brief_count": self.brief_count,
        }, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def load(path: str | Path) -> "BriefingState":
        p = Path(path)
        if not p.exists():
            return BriefingState()
        d = json.loads(p.read_text(encoding="utf-8"))
        return BriefingState(last_seq=d.get("last_seq", -1),
                             last_brief_ts=d.get("last_brief_ts", 0.0),
                             brief_count=d.get("brief_count", 0))


@dataclass
class Briefing:
    """一份战报（结构化 + 可渲染）。"""

    period_label: str
    generated_ts: float = field(default_factory=time.time)
    tasks_done: list[str] = field(default_factory=list)
    tasks_pending_approval: list[str] = field(default_factory=list)
    key_numbers: dict[str, Any] = field(default_factory=dict)
    pitfalls: list[str] = field(default_factory=list)
    highlights: list[str] = field(default_factory=list)

    def render(self) -> str:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.generated_ts))
        lines = [
            f"# 📊 战报 · {self.period_label}",
            f"> 生成于 {stamp} · cockpit.briefing 增量口径（seq ≥ {self.key_numbers.get('since_seq', 0)}）",
            "",
            "## 一、完成的动作",
            "",
        ]
        if self.tasks_done:
            for t in self.tasks_done:
                lines.append(f"- ✅ {t}")
        else:
            lines.append("- （本周期无完结任务）")
        lines += ["", "## 二、关键数字", ""]
        for k, v in self.key_numbers.items():
            if k != "since_seq":
                lines.append(f"- {k}: **{v}**")
        lines += ["", "## 三、踩过的坑", ""]
        if self.pitfalls:
            for p in self.pitfalls:
                lines.append(f"- ⚠️ {p}")
        else:
            lines.append("- （无坑，平安周期）")
        lines += ["", "## 四、待办与请示", ""]
        if self.tasks_pending_approval:
            for t in self.tasks_pending_approval:
                lines.append(f"- 🟡 {t}")
        else:
            lines.append("- （队列清空，无需请示 ✅）")
        lines += ["", "## 五、亮点", ""]
        for h in self.highlights:
            lines.append(f"- 💡 {h}")
        return "\n".join(lines) + "\n"


class BriefingGenerator:
    """定时战报生成器（读 dashboard/remote/bus/guard 的既有事实，零侵入）。"""

    def __init__(
        self,
        tasks: TaskBoard,
        state_path: str | Path,
        bus: Optional[Any] = None,              # bus.events_bus.EventBus
        guard_audit_path: Optional[str | Path] = None,
        registry: Optional[Any] = None,
        title_prefix: str = "Einstein-Harness",
    ) -> None:
        self.tasks = tasks
        self.state_path = Path(state_path)
        self.bus = bus
        self.guard_audit_path = Path(guard_audit_path) if guard_audit_path else None
        self.registry = registry
        self.title_prefix = title_prefix

    # ---------------------------------------------------------- data pulls
    def _bus_slice(self, since_seq: int) -> tuple[list[Any], int]:
        """增量取总线事件；返回 (新事件, 最新 seq)。"""
        if self.bus is None:
            return [], since_seq
        try:
            events = self.bus.replay()
        except Exception:  # noqa: BLE001 — 总线挂了战报也要出
            return [], since_seq
        fresh = [e for e in events if e.seq > since_seq]
        newest = events[-1].seq if events else since_seq
        return fresh, newest

    def _guard_stats(self) -> dict[str, int]:
        stats = {"守门决策": 0, "守门放行": 0, "守门驳回": 0, "守门请示": 0}
        if not (self.guard_audit_path and self.guard_audit_path.exists()):
            return stats
        try:
            from guard.gatekeeper import AuditTrail
            for rec in AuditTrail(self.guard_audit_path).tail(500):
                stats["守门决策"] += 1
                if rec.verdict == "allow":
                    stats["守门放行"] += 1
                elif rec.verdict == "deny":
                    stats["守门驳回"] += 1
                elif rec.verdict == "ask":
                    stats["守门请示"] += 1
        except Exception:  # noqa: BLE001
            pass
        return stats

    # ---------------------------------------------------------- generate
    def generate(self, period_label: str = "", window_minutes: float = 24 * 60) -> Briefing:
        state = BriefingState.load(self.state_path)
        cutoff = time.time() - window_minutes * 60
        latest = self.tasks.latest_by_task()

        b = Briefing(period_label=period_label or f"{self.title_prefix} 定时战报 #{state.brief_count + 1}")

        # 一、完成的动作（周期内完结）
        for rec in latest.values():
            if rec.status == "done" and rec.updated_ts >= cutoff:
                b.tasks_done.append(f"{rec.title}（{rec.task_id}）— {rec.detail[:60]}" if rec.detail
                                    else f"{rec.title}（{rec.task_id}）")
        # 四、待办与请示
        for rec in latest.values():
            if rec.status == "paused_ask":
                b.tasks_pending_approval.append(
                    f"{rec.title}（{rec.task_id}）待批: {rec.pending_reason[:60]}")
            elif rec.status in ("denied", "cancelled"):
                b.pitfalls.append(f"任务 {rec.title}（{rec.task_id}）终态 {rec.status}: {rec.detail[:60]}")

        # 二、关键数字（增量总线 + 守门 + 组织规模）
        fresh, newest_seq = self._bus_slice(state.last_seq)
        topic_count: dict[str, int] = {}
        for ev in fresh:
            topic_count[ev.topic] = topic_count.get(ev.topic, 0) + 1
            # 坑：error 类 topic 直接进「踩过的坑」
            if ".error" in ev.topic or ev.topic.endswith("error"):
                b.pitfalls.append(f"总线错误事件 {ev.topic}: {json.dumps(ev.payload, ensure_ascii=False)[:70]}")
        b.key_numbers = {
            "since_seq": state.last_seq + 1,
            "总线新事件": len(fresh),
            "活跃 topic 数": len(topic_count),
            **{f"事件·{t}": c for t, c in sorted(topic_count.items(), key=lambda kv: -kv[1])[:5]},
            **self._guard_stats(),
        }
        if self.registry is not None:
            try:
                b.key_numbers["注册实体"] = self.registry.total_entries()
            except Exception:  # noqa: BLE001
                pass
        b.key_numbers["任务总量"] = len(latest)
        b.key_numbers["运行中"] = sum(1 for r in latest.values() if r.status == "running")

        # 五、亮点（有完结任务或有守门零驳回即亮点）
        if b.tasks_done:
            b.highlights.append(f"本周期完结 {len(b.tasks_done)} 个任务")
        if b.key_numbers.get("守门驳回", 0) == 0 and b.key_numbers.get("守门决策", 0) > 0:
            b.highlights.append("守门决策全部放行/请示，零驳回")
        if not b.highlights:
            b.highlights.append("系统平稳运行")

        # 游标推进 + 落盘
        state.last_seq = newest_seq
        state.last_brief_ts = b.generated_ts
        state.brief_count += 1
        state.save(self.state_path)
        return b

    def generate_and_write(self, out_path: str | Path, period_label: str = "",
                           window_minutes: float = 24 * 60) -> Path:
        b = self.generate(period_label=period_label, window_minutes=window_minutes)
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(b.render(), encoding="utf-8")
        return p
