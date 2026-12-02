"""schedule.scheduler — 三层触发体系：heartbeat 巡检 / cron 精确时刻 / 事件触发器。

设计文档 v1.4 §1.8「时间层与主动性」落地（思想来源：OpenClaw heartbeat+cron 双层、
扣子触发器定时+事件双轨、Manus Scheduled Tasks 2.0 定时带上下文；零代码复制）：

- **heartbeat 层**：固定周期巡检回调（默认 30 分钟，可配）。OpenClaw 生产验证的
  「批量低频检查」模型——巡检函数自己决定要不要升级成动作。
- **cron 层**：精确时刻（每日 HH:MM）或固定间隔（每 N 秒/分钟）任务。
  持久化到 JSONL，重启后重放恢复（next_fire_at 持久，错过的任务按 misfire 策略处理）。
- **触发器层**：事件条件触发，对接 bus.events_bus（fnmatch 通配符订阅）。
  总线上出现匹配事件 + 条件函数放行 → 触发动作。

三层的「动作」统一是一个 ``ActionSpec``：可以是纯回调，也可以是一个 LoopRunner
（把任务交给一个 agent loop 跑）。**每个动作过守门**：动作提议 → Gate 独立裁决 →
allow 才执行 / deny 记审计 / ask 挂起审批卡片（execute_pending 完成闭环）。
触发历史追加到 JSONL（append-only，审计/重放同风格）。
"""

from __future__ import annotations

import fnmatch
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

# 守门协议复用（guard 层是唯一放行权威——机制/策略分离）
from core.loop import GateDecision, ALLOW, DENY, ASK

ActionFn = Callable[[dict[str, Any]], Any]
#: Gate(action_ctx, layer) -> GateDecision —— 与 core.loop 的 Gate 协议同形，
#: 但调度器动作不是 Action 事件，走轻量 ctx dict（tool/args 编码在其中）。
Gate = Callable[[dict[str, Any]], GateDecision]

MISFIRES_POLICY_SKIP = "skip"          # 错过即跳过（低频巡检默认）
MISFIRES_POLICY_RUN_LATEST = "run_latest"  # 错过只补跑最近一次（cron 默认）


def allow_all_gate(ctx: dict[str, Any]) -> GateDecision:
    """无守门时的默认闸门（与 core.loop.allow_all_gate 同名同义）。"""
    return GateDecision(verdict=ALLOW, reason="allow_all (no guard configured)")


# ---------------------------------------------------------------------------
# 持久化记录（append-only JSONL，一行一条）
# ---------------------------------------------------------------------------

@dataclass
class CronJob:
    """一条 cron/heartbeat 任务档案（持久化形态）。"""

    job_id: str
    name: str
    kind: str                       # "cron" | "heartbeat"
    every_seconds: int = 0          # interval 模式：间隔秒数
    at_time: str = ""               # daily 模式："HH:MM"（本地时区）
    action_name: str = ""           # 动作描述（审计可读）
    enabled: bool = True
    next_fire_at: float = 0.0       # 下次触发的 epoch 秒（持久，重启恢复）
    last_fired_at: float = 0.0
    misfire_policy: str = MISFIRES_POLICY_RUN_LATEST
    payload: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)

    @staticmethod
    def from_json(line: str) -> "CronJob":
        d = json.loads(line)
        return CronJob(**d)


@dataclass
class TriggerRule:
    """一条事件触发器规则（bus 事件 → 条件 → 动作）。"""

    rule_id: str
    name: str
    topic_pattern: str              # fnmatch 通配符，如 "workload.crew.*"
    action_name: str
    enabled: bool = True
    payload: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)

    @staticmethod
    def from_json(line: str) -> "TriggerRule":
        return TriggerRule(**json.loads(line))


@dataclass
class FireRecord:
    """一次动作触发的审计记录（append-only）。"""

    ts: float
    layer: str                      # heartbeat | cron | trigger
    ref_id: str                     # job_id / rule_id
    name: str
    action_name: str
    verdict: str                    # allow | deny | ask | error
    reason: str = ""
    result: str = ""                # 动作返回值摘要（allow 时）

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)

    @staticmethod
    def from_json(line: str) -> "FireRecord":
        return FireRecord(**json.loads(line))


# ---------------------------------------------------------------------------
# 调度器
# ---------------------------------------------------------------------------

class Scheduler:
    """heartbeat + cron + 触发器三层调度（全部动作过守门 + append-only 审计）。

    用法::

        sched = Scheduler(state_dir, gate=my_gatekeeper)
        sched.add_heartbeat(every_minutes=30, action=patrol_fn, name="巡检")
        sched.add_cron_daily("09:00", action=report_fn, name="晨报")
        sched.add_trigger("workload.*", action=on_task, name="任务触发")
        sched.tick()                    # 手动驱动（或 run_forever 线程驱动）
        sched.approve_pending(pending_id)   # ASK 动作的人类闭环
    """

    def __init__(
        self,
        state_dir: str | Path,
        gate: Optional[Gate] = None,
        heartbeat_every_seconds: int = 1800,   # 默认 30 分钟（OpenClaw 同款，可配）
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.jobs_path = self.state_dir / "jobs.jsonl"
        self.rules_path = self.state_dir / "triggers.jsonl"
        self.fires_path = self.state_dir / "fires.jsonl"
        self.pending_path = self.state_dir / "pending.jsonl"
        self.gate = gate or allow_all_gate
        self.heartbeat_every_seconds = heartbeat_every_seconds
        self.clock = clock
        self._actions: dict[str, ActionFn] = {}
        self._jobs: dict[str, CronJob] = {}
        self._rules: dict[str, TriggerRule] = {}
        self._pending: dict[str, dict[str, Any]] = {}   # pending_id → 组装好的动作 ctx
        self._loaded = False

    # ------------------------------------------------------------ actions
    def register_action(self, name: str, fn: ActionFn) -> None:
        """登记动作实现（ActionSpec 只存名字，实现注入——策略与机制分离）。"""
        self._actions[name] = fn

    # ------------------------------------------------------------ persistence
    def _load(self) -> None:
        self._jobs = {}
        for job in self._read_jsonl(self.jobs_path, CronJob.from_json):
            self._jobs[job.job_id] = job
        self._rules = {}
        for rule in self._read_jsonl(self.rules_path, TriggerRule.from_json):
            self._rules[rule.rule_id] = rule
        self._loaded = True

    @staticmethod
    def _read_jsonl(path: Path, factory):
        out = []
        if not path.exists():
            return out
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(factory(line))
            except (json.JSONDecodeError, TypeError, KeyError):
                continue  # 坏行跳过不崩恢复
        return out

    def _append(self, path: Path, obj: Any) -> None:
        with path.open("a", encoding="utf-8") as f:
            f.write(obj.to_json() + "\n")

    def save(self) -> None:
        """全量重写任务/规则档案（只有这两类会被编辑；fires/pending 永远追加）。"""
        with self.jobs_path.open("w", encoding="utf-8") as f:
            for job in self._jobs.values():
                f.write(job.to_json() + "\n")
        with self.rules_path.open("w", encoding="utf-8") as f:
            for rule in self._rules.values():
                f.write(rule.to_json() + "\n")

    def restore(self) -> dict[str, int]:
        """重启恢复：重放 JSONL（时间档案还在，next_fire_at 原样恢复）。

        动作实现不持久化（代码不在档案里）——调用方恢复后自行 register_action；
        未登记的动作触发时按 error 记审计（动作失败隔离），不会静默消失。
        """
        self._load()
        now = self.clock()
        recovered = 0
        for job in self._jobs.values():
            if not job.enabled or job.next_fire_at <= 0:
                continue
            if job.next_fire_at > now:
                recovered += 1          # 未来任务原样恢复
                continue
            # 错过的任务按 misfire 策略处理（Manus Scheduled Tasks 2.0 思想）
            if job.misfire_policy == MISFIRES_POLICY_SKIP:
                job.next_fire_at = self._compute_next(job, now)
                recovered += 1
            else:  # run_latest：保留 next_fire_at，下一次 tick 立即补跑最近一次
                recovered += 1
        self.save()
        return {"jobs": len(self._jobs), "rules": len(self._rules), "recovered": recovered}

    # ------------------------------------------------------------ registration
    def add_heartbeat(self, action: ActionFn, name: str = "heartbeat",
                      every_minutes: Optional[float] = None,
                      payload: Optional[dict] = None) -> CronJob:
        """heartbeat 层：固定周期巡检（默认 30 分钟可配）。"""
        seconds = int(every_minutes * 60) if every_minutes else self.heartbeat_every_seconds
        return self._add_job(kind="heartbeat", name=name, action=action,
                             every_seconds=max(1, seconds), payload=payload,
                             misfire_policy=MISFIRES_POLICY_SKIP)

    def add_interval(self, every_seconds: int, action: ActionFn, name: str = "interval",
                     payload: Optional[dict] = None) -> CronJob:
        """cron 层·间隔模式：每 N 秒触发（测试友好；生产可用 every_minutes）。"""
        return self._add_job(kind="cron", name=name, action=action,
                             every_seconds=max(1, int(every_seconds)), payload=payload)

    def add_cron_daily(self, at_time: str, action: ActionFn, name: str = "daily",
                       payload: Optional[dict] = None) -> CronJob:
        """cron 层·精确时刻模式：每日 HH:MM（本地时区）。"""
        self._validate_hhmm(at_time)
        return self._add_job(kind="cron", name=name, action=action,
                             at_time=at_time, payload=payload)

    def add_trigger(self, topic_pattern: str, action: ActionFn | str, name: str = "trigger",
                    payload: Optional[dict] = None) -> TriggerRule:
        """触发器层：bus 事件匹配 topic_pattern + 条件放行 → 动作。

        action 同样可传实现函数（自动登记）或已登记的动作名（字符串）。
        """
        if not self._loaded:
            self._load()
        if isinstance(action, str):
            action_name = action
            if action_name not in self._actions:
                raise ValueError(f"action '{action_name}' not registered")
        else:
            action_name = getattr(action, "__name__", name) or name
            self._actions[action_name] = action
        rule = TriggerRule(
            rule_id=uuid.uuid4().hex[:10], name=name,
            topic_pattern=topic_pattern, action_name=action_name,
            payload=dict(payload or {}),
        )
        self._rules[rule.rule_id] = rule
        self.save()
        return rule

    def _add_job(self, kind: str, name: str, action: ActionFn | str, *,
                 every_seconds: int = 0, at_time: str = "",
                 payload: Optional[dict] = None, misfire_policy: str = MISFIRES_POLICY_RUN_LATEST) -> CronJob:
        """action 可传实现函数（自动登记）或已登记的动作名（字符串）。"""
        if not self._loaded:
            self._load()
        now = self.clock()
        if isinstance(action, str):
            action_name = action
            if action_name not in self._actions:
                raise ValueError(f"action '{action_name}' not registered")
        else:
            action_name = getattr(action, "__name__", name) or name
            self._actions[action_name] = action
        job = CronJob(
            job_id=uuid.uuid4().hex[:10], name=name, kind=kind,
            every_seconds=every_seconds, at_time=at_time,
            action_name=action_name,
            next_fire_at=self._compute_next_from(now, every_seconds, at_time),
            misfire_policy=misfire_policy, payload=dict(payload or {}),
        )
        self._jobs[job.job_id] = job
        self.save()
        return job

    # ------------------------------------------------------------ time math
    @staticmethod
    def _validate_hhmm(at_time: str) -> None:
        parts = at_time.split(":")
        if len(parts) != 2:
            raise ValueError(f"at_time must be HH:MM, got {at_time!r}")
        h, m = int(parts[0]), int(parts[1])
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError(f"at_time out of range: {at_time!r}")

    def _compute_next_from(self, now: float, every_seconds: int, at_time: str) -> float:
        if every_seconds > 0:
            return now + every_seconds
        if at_time:
            import datetime as _dt
            h, m = (int(x) for x in at_time.split(":"))
            base = _dt.datetime.fromtimestamp(now)
            candidate = base.replace(hour=h, minute=m, second=0, microsecond=0)
            if candidate.timestamp() <= now:
                candidate += _dt.timedelta(days=1)   # 已过今天时刻 → 明天
            return candidate.timestamp()
        raise ValueError("job needs every_seconds or at_time")

    def _compute_next(self, job: CronJob, now: float) -> float:
        if job.kind == "heartbeat":
            # heartbeat 错过即重新对表（skip 策略），不追赶
            return now + job.every_seconds
        if job.every_seconds > 0:
            # interval：一次性补齐到未来（不追历史每一次）
            n = int((now - job.next_fire_at) // job.every_seconds) + 1
            return job.next_fire_at + n * job.every_seconds
        return self._compute_next_from(now, 0, job.at_time)

    # ------------------------------------------------------------ gating
    def _action_ctx(self, layer: str, ref_id: str, name: str, action_name: str,
                    payload: dict[str, Any]) -> dict[str, Any]:
        """把一次动作提议编码成守门 ctx（与 Action 事件同信息密度）。"""
        return {
            "layer": layer, "ref_id": ref_id, "name": name,
            "tool": "schedule_action", "action_name": action_name,
            "arguments": dict(payload or {}),
        }

    def _gate_verdict(self, ctx: dict[str, Any]) -> GateDecision:
        return self.gate(ctx)

    def _fire_record(self, layer: str, ref_id: str, name: str, action_name: str,
                     verdict: str, reason: str = "", result: str = "") -> FireRecord:
        rec = FireRecord(ts=self.clock(), layer=layer, ref_id=ref_id, name=name,
                         action_name=action_name, verdict=verdict, reason=reason,
                         result=result[:400])
        self._append(self.fires_path, rec)
        return rec

    # ------------------------------------------------------------ tick（主循环心跳）
    def tick(self) -> list[FireRecord]:
        """驱动一次：到点的 heartbeat/cron 任务触发 + 返回本次触发记录。

        run_forever() 与测试都走这里——单时钟单入口，可重放可测试。
        """
        if not self._loaded:
            self._load()
        now = self.clock()
        fired: list[FireRecord] = []
        for job in sorted(self._jobs.values(), key=lambda j: j.next_fire_at):
            if not job.enabled or job.next_fire_at > now:
                continue
            fired.append(self._execute_job(job, now))
        self.save()
        return fired

    def _execute_job(self, job: CronJob, now: float) -> FireRecord:
        job.last_fired_at = now
        job.next_fire_at = self._compute_next(job, now)
        ctx = self._action_ctx(job.kind, job.job_id, job.name, job.action_name, job.payload)
        decision = self._gate_verdict(ctx)          # ★ 每层动作过守门（提议≠放行）
        if decision.verdict == ALLOW:
            rec = self._run_action(job.kind, job.job_id, job.name, job.action_name, job.payload)
        elif decision.verdict == ASK:
            rec = self._park_pending(job.kind, job.job_id, job.name, job.action_name,
                                     job.payload, decision)
        else:
            rec = self._fire_record(job.kind, job.job_id, job.name, job.action_name,
                                    DENY, reason=decision.reason)
        return rec

    def _run_action(self, layer: str, ref_id: str, name: str, action_name: str,
                    payload: dict[str, Any]) -> FireRecord:
        fn = self._actions.get(action_name)
        if fn is None:
            return self._fire_record(layer, ref_id, name, action_name, "error",
                                     reason=f"action '{action_name}' not registered")
        try:
            out = fn(payload)
            return self._fire_record(layer, ref_id, name, action_name, ALLOW,
                                     result=str(out))
        except Exception as exc:  # noqa: BLE001 — 动作失败隔离，不崩调度器
            return self._fire_record(layer, ref_id, name, action_name, "error",
                                     reason=f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------ ASK 闭环
    def _park_pending(self, layer: str, ref_id: str, name: str, action_name: str,
                      payload: dict[str, Any], decision: GateDecision) -> FireRecord:
        pending_id = decision.pending_action_id or uuid.uuid4().hex[:10]
        record = {"pending_id": pending_id, "layer": layer, "ref_id": ref_id,
                  "name": name, "action_name": action_name,
                  "payload": dict(payload or {}), "reason": decision.reason,
                  "ts": self.clock()}
        self._pending[pending_id] = record
        with self.pending_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        return self._fire_record(layer, ref_id, name, action_name, ASK, reason=decision.reason)

    def approve_pending(self, pending_id: str) -> Optional[FireRecord]:
        """人放行一个 ASK 动作 → 真正执行（审批单次有效）。"""
        record = self._pending.pop(pending_id, None)
        if record is None:
            return None
        return self._run_action(record["layer"], record["ref_id"], record["name"],
                                record["action_name"], record["payload"])

    def deny_pending(self, pending_id: str, reason: str = "human denied") -> Optional[FireRecord]:
        record = self._pending.pop(pending_id, None)
        if record is None:
            return None
        return self._fire_record(record["layer"], record["ref_id"], record["name"],
                                 record["action_name"], DENY, reason=reason)

    def pending_list(self) -> list[dict[str, Any]]:
        return list(self._pending.values())

    # ------------------------------------------------------------ 触发器（bus 对接）
    def bus_handler(self):
        """挂到 EventBus 的订阅回调：bus.subscribe(pattern, sched.bus_handler())。

        自己做 fnmatch 过滤（所有规则共用一个订阅位，规则增删不用重订阅），
        匹配 + 条件放行 → 过守门 → 执行，语义与 cron 层完全一致。
        """
        def _handler(event: Any) -> None:
            if not self._loaded:
                self._load()
            for rule in self._rules.values():
                if not rule.enabled:
                    continue
                if not fnmatch.fnmatchcase(event.topic, rule.topic_pattern):
                    continue
                ctx = self._action_ctx("trigger", rule.rule_id, rule.name,
                                       rule.action_name,
                                       {"event_topic": event.topic,
                                        "event_payload": dict(event.payload or {}),
                                        **(rule.payload or {})})
                decision = self._gate_verdict(ctx)   # ★ 触发器动作同样过守门
                if decision.verdict == ALLOW:
                    self._run_action("trigger", rule.rule_id, rule.name,
                                     rule.action_name, ctx["arguments"])
                elif decision.verdict == ASK:
                    self._park_pending("trigger", rule.rule_id, rule.name,
                                       rule.action_name, ctx["arguments"], decision)
                else:
                    self._fire_record("trigger", rule.rule_id, rule.name,
                                      rule.action_name, DENY, reason=decision.reason)
        return _handler

    # ------------------------------------------------------------ 视图
    def jobs(self) -> list[CronJob]:
        if not self._loaded:
            self._load()
        return sorted(self._jobs.values(), key=lambda j: j.next_fire_at)

    def rules(self) -> list[TriggerRule]:
        if not self._loaded:
            self._load()
        return list(self._rules.values())

    def fire_history(self, n: int = 20) -> list[FireRecord]:
        return self._read_jsonl(self.fires_path, FireRecord.from_json)[-n:]

    def run_forever(self, poll_seconds: float = 1.0, stop: Optional[Callable[[], bool]] = None) -> None:
        """阻塞驱动（简单部署用；测试与嵌入场景用 tick()）。"""
        import time as _t
        while stop is None or not stop():
            self.tick()
            _t.sleep(poll_seconds)
