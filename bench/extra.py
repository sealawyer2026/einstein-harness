"""bench.extra — B 路新增三模块压测（调度器吞吐/动态并行扩展/CodeMode 校验）。

与 bench.bench 四项（B1-B4）同风格：量级与比值是结论重点，绝对耗时是参考。
- B5 调度器：1000 个 cron job 的 tick 决策开销（不含动作体）——纯调度吞吐
- B6 动态并行：Send fan-out 32 worker（线程池并行 + 独立 EventLog）总吞吐
- B7 CodeMode：AST 白名单校验吞吐 + 受限执行吞吐（校验是每次执行的前置成本）
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # einstein-harness root


def bench_scheduler_tick(n_jobs: int = 1000) -> dict:
    """1000 个 job 的 Scheduler.tick()：纯调度决策吞吐（动作体为空操作）。"""
    from schedule.scheduler import Scheduler

    tmp = Path(tempfile.mkdtemp(prefix="bench_b5_"))
    sched = Scheduler(tmp, heartbeat_every_seconds=3600)
    fired_holder: list[int] = []

    def noop(payload=None):  # noqa: ANN001 — 压测动作体故意为空
        fired_holder.append(1)

    sched.register_action("noop", noop)
    for i in range(n_jobs):
        sched.add_interval(every_seconds=60, action=noop, name=f"job{i}")
    # 全部到点
    for job in sched.jobs():
        job.next_fire_at = 0.0

    t0 = time.time()
    fired = sched.tick()
    dt = time.time() - t0
    return {
        "bench": "B5-scheduler",
        "n_jobs": n_jobs,
        "fired": len(fired),
        "tick_seconds": round(dt, 4),
        "jobs_per_s": int(n_jobs / dt) if dt > 0 else -1,
        "audit_records": len(sched.fire_history(10**9)),
        "all_allow": all(r.verdict == "allow" for r in sched.fire_history(10**9)),
    }


def bench_parallel(n_workers: int = 32) -> dict:
    """Send fan-out N worker（函数型，线程池并行 + 独立 EventLog）。"""
    from orchestrate.parallel import SendParallel, Send

    tmp = Path(tempfile.mkdtemp(prefix="bench_b6_"))
    pool = SendParallel(tmp / "logs", max_workers=n_workers)

    def worker_fn(args, ctx):
        s = 0
        for i in range(1000):
            s += i
        return {"sum": s, "tag": args.get("tag")}

    pool.register_worker("cpu", worker_fn)

    def orchestrator(state, ctx):
        return [Send("cpu", {"tag": i}) for i in range(state["n"])]

    t0 = time.time()
    result = pool.run(orchestrator, {"n": n_workers}, shared_key="outputs")
    dt = time.time() - t0
    logs = list((tmp / "logs").glob("*.jsonl"))
    return {
        "bench": "B6-parallel",
        "n_workers": n_workers,
        "n_ok": result.n_ok,
        "n_failed": len(result.failed),
        "outputs_merged": len(result.shared["outputs"]),
        "seconds": round(dt, 4),
        "workers_per_s": int(n_workers / dt) if dt > 0 else -1,
        "independent_logs": len(logs),
        "logs_match_workers": len(logs) == n_workers,
    }


def bench_code_mode(n_iters: int = 300) -> dict:
    """CodeMode：AST 校验吞吐 + 受限执行吞吐（同一段 20 行代码）。"""
    from core.code_mode import CodeExecutor, validate_code

    code_ok = "\n".join([
        "def work(items):",
        "    total = 0",
        "    for it in items:",
        "        if it > 0:",
        "            total += scale(it)",
        "    return total",
        "",
        "vals = [1, 2, 3, 4, 5]",
        "print(work(vals))",
    ])

    def scale(x):
        return x * 10

    import tempfile
    tmp = Path(tempfile.mkdtemp(prefix="bench_b7_"))
    ex = CodeExecutor({"scale": scale}, audit_path=tmp / "audit.jsonl")

    t0 = time.time()
    for _ in range(n_iters):
        v = validate_code(code_ok, allowed_tools=frozenset({"scale"}))
        assert v == []
    t_validate = time.time() - t0

    t0 = time.time()
    for _ in range(n_iters):
        r = ex.execute(code_ok)
        assert r["ok"] and "150" in r["result"]
    t_exec = time.time() - t0

    t0 = time.time()
    for _ in range(n_iters):
        v = validate_code("import os\n" + code_ok)
        assert v
    t_deny = time.time() - t0

    return {
        "bench": "B7-codemode",
        "n_iters": n_iters,
        "validate_per_s": int(n_iters / t_validate) if t_validate > 0 else -1,
        "execute_per_s": int(n_iters / t_exec) if t_exec > 0 else -1,
        "deny_per_s": int(n_iters / t_deny) if t_deny > 0 else -1,
        "audit_lines": sum(1 for _ in (tmp / "audit.jsonl").open()),
    }


def run_extra() -> dict:
    return {
        "machine": f"{sys.platform}",
        "results": [
            bench_scheduler_tick(),
            bench_parallel(),
            bench_code_mode(),
        ],
    }


if __name__ == "__main__":
    import json
    report = run_extra()
    for r in report["results"]:
        print(json.dumps(r, ensure_ascii=False))
