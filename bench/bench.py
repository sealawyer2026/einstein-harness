"""bench.bench — Einstein-Harness 硬压测（四项，出数据报告）。

设计哲学（设计文档 v1.4 铁律 3）：框架不能当第二个黑盒——性能也要可测量。
四项压测对应四个关键主张：

  B1 并发会话  —— L2 运行时扛多任务：10 会话同时跑 loop（EchoBackend，
                   排除模型网络噪声，量的是 harness 本身的调度/事件链开销）
  B2 事件链吞吐 —— append-only JSONL 的写入代价：10 万事件顺序落盘耗时
                   + 读回重放耗时（全轨迹可审计必须可承受）
  B3 大图执行  —— L3 编排层扛复杂工作流：50 节点串行大图 + 每步 checkpoint，
                   量执行吞吐与 checkpoint 放大系数
  B4 无损压缩  —— 核心差异化主张的规模验证：1000 条消息压缩 → 快照 +
                   锚点索引，校验三点：锚点可恢复 / 字节守恒 / 抽样完整

每项输出 dict 指标；run_all() 汇总 + markdown 报告。
机器噪声提示：报告附机型与 Python 版本，数据为单机参考值。
"""

from __future__ import annotations

import json
import platform
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # einstein-harness root


def _py() -> str:
    return f"{platform.python_implementation()} {platform.python_version()} · {platform.machine()}"


# ==========================================================================
# B1: 并发 10 会话同时跑 loop
# ==========================================================================

def bench_concurrent_sessions(n_sessions: int = 10) -> dict[str, Any]:
    """10 个 AgentLoop 在线程池里同时跑完整 gather→act→verify 循环。"""
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog

    tmp = Path(tempfile.mkdtemp(prefix="bench_b1_"))
    work = tmp / "ws"
    work.mkdir()

    def one_session(i: int) -> dict[str, Any]:
        backend = EchoBackend([
            {"tool_calls": [{"name": "write_file",
                             "arguments": {"path": str(work / f"s{i}.txt"), "content": f"session-{i}"}}]},
            {"text": f"session {i} done"},
        ])
        agent = Agent(
            spec=AgentSpec(name=f"b1-agent-{i}", instructions="write then stop",
                           include_tools=("write_file",)),
            backend=backend, toolbox=default_toolbox(), workspace=str(work),
        )
        loop = AgentLoop(agent, EventLog(tmp / f"s{i}.jsonl"))
        t0 = time.perf_counter()
        r = loop.run(f"run session {i}")
        dt = time.perf_counter() - t0
        assert r.final_text == f"session {i} done", r
        assert (work / f"s{i}.txt").read_text() == f"session-{i}"
        return {"session": i, "steps": r.steps, "wall_s": dt,
                "events": len(EventLog(tmp / f"s{i}.jsonl").events())}

    t_all = time.perf_counter()
    with ThreadPoolExecutor(max_workers=n_sessions) as pool:
        per = list(pool.map(one_session, range(n_sessions)))
    wall_all = time.perf_counter() - t_all

    walls = [p["wall_s"] for p in per]
    return {
        "bench": "B1 并发会话",
        "n_sessions": n_sessions,
        "wall_total_s": round(wall_all, 4),
        "wall_mean_s": round(statistics.mean(walls), 4),
        "wall_max_s": round(max(walls), 4),
        "throughput_sessions_per_s": round(n_sessions / wall_all, 2),
        "all_correct": all(p["steps"] == 2 for p in per),
    }


# ==========================================================================
# B2: EventLog 写入 10 万事件耗时
# ==========================================================================

def bench_eventlog_100k(n_events: int = 100_000) -> dict[str, Any]:
    """append-only JSONL 写吞吐 + 读回重放吞吐（全轨迹审计的成本底价）。"""
    from core.events import AgentMessage, EventLog

    tmp = Path(tempfile.mkdtemp(prefix="bench_b2_"))
    log = EventLog(tmp / "100k.jsonl")

    t0 = time.perf_counter()
    for i in range(n_events):
        log.append(AgentMessage(content=f"msg-{i}: 压测消息，含中文与数字 {i}"))
    write_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    evs = log.events()
    replay_s = time.perf_counter() - t1
    assert len(evs) == n_events

    size_mb = log.path.stat().st_size / 1e6
    return {
        "bench": "B2 事件链吞吐",
        "n_events": n_events,
        "write_s": round(write_s, 3),
        "write_events_per_s": round(n_events / write_s),
        "replay_s": round(replay_s, 3),
        "replay_events_per_s": round(n_events / replay_s),
        "log_size_mb": round(size_mb, 2),
        "bytes_per_event": round(log.path.stat().st_size / n_events),
    }


# ==========================================================================
# B3: graph 50 节点大图执行 + checkpoint
# ==========================================================================

def bench_graph_50(n_nodes: int = 50, reps: int = 5) -> dict[str, Any]:
    """50 节点串行大图：每 super-step 落 checkpoint（LangGraph 式持久化的代价）。"""
    from orchestrate.graph import CheckpointStore, StateGraph

    tmp = Path(tempfile.mkdtemp(prefix="bench_b3_"))
    results: list[float] = []
    n_checkpoints = 0

    for rep in range(reps):
        store = CheckpointStore(tmp / f"cp-{rep}.jsonl")
        g = StateGraph()
        for i in range(n_nodes):
            g.add_node(f"n{i}", (lambda s, c, _i=i: {"v": s.get("v", 0) + 1, "last": _i}))
        g.set_entry("n0")
        for i in range(n_nodes - 1):
            g.add_edge(f"n{i}", f"n{i+1}")
        g.add_edge(f"n{n_nodes-1}", None)

        t0 = time.perf_counter()
        r = g.run({"v": 0}, store, max_supersteps=n_nodes + 10)
        dt = time.perf_counter() - t0
        assert r.stopped_reason == "" and r.final_state["v"] == n_nodes, r
        results.append(dt)
        n_checkpoints = len(store.load_all())

    wall = statistics.mean(results)
    return {
        "bench": "B3 大图执行",
        "n_nodes": n_nodes,
        "reps": reps,
        "wall_mean_s": round(wall, 4),
        "wall_min_s": round(min(results), 4),
        "supersteps_per_s": round(n_nodes / wall, 1),
        "checkpoints_written": n_checkpoints,
        "checkpoint_amplification": round(n_checkpoints / n_nodes, 2),
        "ms_per_superstep": round(wall * 1000 / n_nodes, 3),
    }


# ==========================================================================
# B4: 无损压缩 1000 条消息（快照 + 锚点完整性）
# ==========================================================================

def bench_compaction_1000(n_messages: int = 1000, sample: int = 5) -> dict[str, Any]:
    """无损上下文协议规模验证：1000 消息 → 全量快照 + 锚点索引 → 完整性三查。

    完整性主张（协议原文）：
      ① 锚点可恢复：抽样锚点一跳取回原文，与渲染上下文逐字一致
      ② 字节守恒：快照文件包含全部渲染行（零删除）
      ③ verify 自检通过：协议「抽 3 条锚点验证」规则的机器执行
    """
    from session.compaction import LosslessCompactor
    from core.events import AgentMessage, EventLog

    tmp = Path(tempfile.mkdtemp(prefix="bench_b4_"))
    log = EventLog(tmp / "s.jsonl")
    for i in range(n_messages):
        log.append(AgentMessage(content=f"消息{i}：无损失上下文协议压测，正文长度填充 {'x' * (i % 50 + 20)}"))

    comp = LosslessCompactor(snapshot_dir=tmp / "snapshots", unit_lines=4)
    events = log.events()

    t0 = time.perf_counter()
    result = comp.compact(events)
    compact_s = time.perf_counter() - t0

    # ① 锚点可恢复（随机抽样，与原文逐字比对）
    anchors = result.anchors
    context = comp.render_context(events)
    ctx_lines = context.splitlines()
    t1 = time.perf_counter()
    checked = 0
    mismatches = 0
    step = max(1, len(anchors) // sample)
    for a in anchors[::step][:sample]:
        recovered = comp.recover_anchor(a).splitlines()
        expect = ctx_lines[a.start_line - 1: a.end_line]
        checked += 1
        if recovered != expect:
            mismatches += 1
    recover_s = time.perf_counter() - t1

    # ② 字节守恒：快照中原始行数量 == 渲染行数量
    snap_text = Path(result.snapshot_path).read_text(encoding="utf-8")
    snap_body = [ln for ln in snap_text.splitlines()[4:] if ln.strip()]
    byte_conserved = len(snap_body) == len(ctx_lines) and all(
        ln.split("| ", 1)[1] == e for ln, e in zip(snap_body, ctx_lines))

    # ③ verify 自检
    verdict = comp.verify(result, samples=3)

    ratio = result.ratio()
    return {
        "bench": "B4 无损压缩",
        "n_messages": n_messages,
        "anchors": len(anchors),
        "compact_s": round(compact_s, 4),
        "compact_msgs_per_s": round(n_messages / compact_s),
        "snapshot_mb": round(Path(result.snapshot_path).stat().st_size / 1e6, 3),
        "anchor_index_ratio": round(ratio, 4),
        "anchors_sampled": checked,
        "recover_mismatches": mismatches,
        "recover_mean_ms": round(recover_s * 1000 / max(1, checked), 3),
        "byte_conserved": bool(byte_conserved),
        "verify_ok": bool(verdict["ok"]),
        "lossless": bool(byte_conserved and mismatches == 0 and verdict["ok"]),
    }


# ==========================================================================
# 汇总报告
# ==========================================================================

def run_all(out_path: str | Path | None = None, quick: bool = False) -> dict[str, Any]:
    """跑四项压测并出 markdown 报告。quick=True 用小参数（冒烟用 <15s）。"""
    if quick:
        suite: list[tuple[str, Callable[[], dict[str, Any]]]] = [
            ("B1", lambda: bench_concurrent_sessions(n_sessions=4)),
            ("B2", lambda: bench_eventlog_100k(n_events=5_000)),
            ("B3", lambda: bench_graph_50(n_nodes=20, reps=2)),
            ("B4", lambda: bench_compaction_1000(n_messages=300)),
        ]
    else:
        suite = [
            ("B1", bench_concurrent_sessions),
            ("B2", bench_eventlog_100k),
            ("B3", bench_graph_50),
            ("B4", bench_compaction_1000),
        ]

    out: dict[str, Any] = {"meta": {"python": _py(), "quick": quick,
                                    "ts": time.strftime("%Y-%m-%d %H:%M:%S")}, "results": []}
    for name, fn in suite:
        t0 = time.perf_counter()
        r = fn()
        r["bench_wall_s"] = round(time.perf_counter() - t0, 3)
        out["results"].append(r)
        print(f"[bench] {r['bench']}: {r['bench_wall_s']}s", file=sys.stderr)

    if out_path is not None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(render_markdown(out), encoding="utf-8")
    return out


def render_markdown(report: dict[str, Any]) -> str:
    """压测报告 → markdown（喂给 README / 战报）。"""
    lines = [
        "# Einstein-Harness 压测报告",
        "",
        f"> 环境: {report['meta']['python']} · {'快速档' if report['meta']['quick'] else '标准档'} · "
        f"{report['meta']['ts']}",
        "> 单机参考值（macOS arm64 / APFS），不同机器数值会有浮动，量级与比值是结论重点。",
        "",
    ]
    for r in report["results"]:
        lines.append(f"## {r['bench']}")
        lines.append("")
        lines.append("| 指标 | 值 |")
        lines.append("|---|---|")
        for k, v in r.items():
            if k in ("bench", "bench_wall_s"):
                continue
            lines.append(f"| {k} | {v} |")
        lines.append(f"| 本项压测耗时 | {r['bench_wall_s']}s |")
        lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Einstein-Harness 硬压测")
    ap.add_argument("--quick", action="store_true", help="快速档（冒烟用）")
    ap.add_argument("--out", default="", help="markdown 报告输出路径")
    ap.add_argument("--json", action="store_true", help="额外打印 JSON 指标")
    args = ap.parse_args()
    out_path = args.out or None
    report = run_all(out_path=out_path, quick=args.quick)
    print(render_markdown(report))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
