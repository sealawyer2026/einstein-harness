"""Schedule module tests: heartbeat/cron/trigger layers + gating + persistence."""
import json
import tempfile
import time
from pathlib import Path

import pytest

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from schedule.scheduler import (
    Scheduler, CronJob, TriggerRule, FireRecord,
    allow_all_gate, MISFIRES_POLICY_SKIP,
)
from core.loop import GateDecision, ALLOW, DENY, ASK


def _mk_sched(**kw):
    tmp = Path(tempfile.mkdtemp())
    return Scheduler(tmp, **kw), tmp


# ---------------------------------------------------------------- heartbeat
def test_heartbeat_fires_on_interval_and_configurable():
    sched, tmp = _mk_sched(heartbeat_every_seconds=1800)   # 默认 30 分钟
    hits: list[str] = []
    sched.register_action("patrol", lambda p: hits.append("beat"))
    job = sched.add_heartbeat("patrol", name="巡检")
    assert job.kind == "heartbeat" and job.every_seconds == 1800
    # 未到点不触发
    assert sched.tick() == []
    # 到点触发
    job.next_fire_at = 0.0
    fired = sched.tick()
    assert len(fired) == 1 and fired[0].layer == "heartbeat"
    assert fired[0].verdict == "allow" and hits == ["beat"]
    # 下一轮时间被重新对表
    assert job.next_fire_at > 0
    # 可配置：5 分钟
    sched2, _ = _mk_sched()
    sched2.register_action("patrol", lambda p: None)
    job2 = sched2.add_heartbeat("patrol", every_minutes=5)
    assert job2.every_seconds == 300


# ---------------------------------------------------------------- cron
def test_cron_interval_and_daily():
    sched, tmp = _mk_sched()
    hits: list[int] = []
    sched.register_action("report", lambda p: hits.append(p["n"]))
    job = sched.add_interval(10, "report", name="分钟报", payload={"n": 7})
    assert job.kind == "cron"
    job.next_fire_at = 0.0
    fired = sched.tick()
    assert fired and hits == [7]
    # daily 时刻校验
    sched.add_cron_daily("09:30", "report", name="晨报")
    with pytest.raises(ValueError):
        sched.add_cron_daily("25:00", "report")
    with pytest.raises(ValueError):
        sched.add_cron_daily("9:30x", "report")
    daily = [j for j in sched.jobs() if j.at_time == "09:30"][0]
    assert daily.next_fire_at > time.time() - 1


# ---------------------------------------------------------------- gating
def test_every_layer_action_passes_gate():
    calls: list[dict] = []

    def gate(ctx) -> GateDecision:
        calls.append(ctx)
        if ctx.get("layer") == "heartbeat":
            return GateDecision(verdict=DENY, reason="巡检动作被守门拒")
        if ctx.get("layer") == "trigger":
            return GateDecision(verdict=ASK, reason="触发动作需审批")
        return GateDecision(verdict=ALLOW, reason="cron 放行")

    sched, tmp = _mk_sched(gate=gate)
    sched.register_action("act", lambda p: "ran")
    hb = sched.add_heartbeat("act", name="hb")
    hb.next_fire_at = 0.0
    cron = sched.add_interval(5, "act", name="cron")
    cron.next_fire_at = 0.0
    rule = sched.add_trigger("workload.*", "act", name="trg")

    fired = sched.tick()
    verdicts = {r.layer: r.verdict for r in fired}
    assert verdicts["heartbeat"] == "deny"       # ★ heartbeat 层动作过守门
    assert verdicts["cron"] == "allow"           # ★ cron 层动作过守门
    assert sched.pending_list() == []            # tick 层无 ASK（触发器还没发生）

    # 触发器路径（bus handler 直接触发）
    class _Ev:
        topic = "workload.crew.node"
        payload = {"member": "wenxin"}

    sched.bus_handler()(_Ev())
    pend = sched.pending_list()
    assert len(pend) == 1 and pend[0]["layer"] == "trigger"   # ASK 挂起审批
    # 人类放行 → 真正执行
    pid = pend[0]["pending_id"]
    rec = sched.approve_pending(pid)
    assert rec is not None and rec.verdict == "allow" and rec.result == "ran"
    assert sched.pending_list() == []
    # deny 路径
    sched.bus_handler()(_Ev())
    pid2 = sched.pending_list()[0]["pending_id"]
    rec2 = sched.deny_pending(pid2, reason="老板拒了")
    assert rec2.verdict == "deny" and "老板拒了" in rec2.reason
    # 审计全记录
    hist = sched.fire_history(50)
    assert {r.verdict for r in hist} >= {"allow", "deny", "ask"}


# ---------------------------------------------------------------- persistence
def test_jsonl_persistence_and_restart_recovery():
    sched, tmp = _mk_sched()
    sched.register_action("beat", lambda p: "x")
    sched.add_heartbeat("beat", name="巡检", every_minutes=30)
    sched.add_interval(120, "beat", name="轮询")
    sched.add_cron_daily("08:30", "beat", name="晨报")
    sched.add_trigger("org.*", "beat", name="组织触发")
    n_jobs, n_rules = len(sched.jobs()), len(sched.rules())
    assert n_jobs == 3 and n_rules == 1

    # 重启恢复：新实例读同一 state_dir
    sched2 = Scheduler(tmp)
    info = sched2.restore()
    assert info["jobs"] == 3 and info["rules"] == 1
    assert len(sched2.jobs()) == 3
    kinds = {j.kind for j in sched2.jobs()}
    assert kinds == {"heartbeat", "cron"}
    assert {j.at_time for j in sched2.jobs() if j.at_time} == {"08:30"}
    # 未来任务恢复原 next_fire_at
    daily = [j for j in sched2.jobs() if j.at_time][0]
    old = [j for j in sched.jobs() if j.at_time][0]
    assert daily.next_fire_at == old.next_fire_at
    # 触发器规则也恢复
    assert sched2.rules()[0].topic_pattern == "org.*"

    # misfire：interval 错过 → run_latest 下一次 tick 立即补跑
    it = [j for j in sched2.jobs() if j.every_seconds == 120][0]
    it.next_fire_at = time.time() - 3600        # 错过 1 小时
    sched2.save()
    fired = sched2.tick()
    assert any(r.ref_id == it.job_id for r in fired), "misfire run_latest 必须补跑"

    # misfire：heartbeat 错过 → skip 重新对表不追赶
    hb = [j for j in sched2.jobs() if j.kind == "heartbeat"][0]
    hb.next_fire_at = time.time() - 7200
    sched2.save()
    assert sched2.tick() == [] or all(r.ref_id != hb.job_id for r in sched2.tick())
    assert hb.next_fire_at > time.time()        # 已重新对表


# ---------------------------------------------------------------- isolation
def test_action_failure_isolated_and_audited():
    sched, tmp = _mk_sched()

    def bad(p):
        raise RuntimeError("动作炸了")

    sched.register_action("bad", bad)
    job = sched.add_interval(5, "bad", name="坏动作")
    job.next_fire_at = 0.0
    fired = sched.tick()
    assert fired[0].verdict == "error" and "动作炸了" in fired[0].reason
    # 调度器还活着，后续 tick 正常
    assert isinstance(sched.tick(), list)


def test_fire_history_append_only():
    sched, tmp = _mk_sched()
    sched.register_action("a1", lambda p: 1)
    j = sched.add_interval(1, "a1", name="t")
    j.next_fire_at = 0.0
    sched.tick()
    j.next_fire_at = 0.0
    sched.tick()
    path = tmp / "fires.jsonl"
    lines = [ln for ln in path.read_text().splitlines() if ln.strip()]
    assert len(lines) == 2                       # append-only：两条都在
    recs = [FireRecord.from_json(ln) for ln in lines]
    assert all(r.verdict == "allow" for r in recs)
