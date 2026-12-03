"""bench.round2 — 第二轮压测（0.4.0）：万级会话 / 10 万 checkpoint / 万消息无损压缩三关。

与 bench.bench（B1-B4 标准档）与 bench.extra（B5-B7 B路档）同风格：
量级与比值是结论重点，绝对耗时是单机参考值。

- R1 万级会话并发：10000 个轻量会话创建+心跳（SessionStore + JSONL append），
    量 L2 运行时「会话即路由坐标」主张的规模底价；
- R2 10 万 checkpoint 写入：CheckpointStore append-only JSONL 批量落盘 + 读回 time-travel
    索引，量 L3 编排层持久化的成本底价；
- R3 无损压缩 10000 消息：无损上下文协议规模翻 10 倍验证（快照 + 锚点索引 +
    完整性三查：锚点可恢复 / 字节守恒 / verify 自检）。

诚实红线：吞吐数字与正确性断言都来自真实落盘，不出假数据；报告附机型与环境。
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
# R1: 万级会话并发（10000 轻量会话创建 + 心跳）
# ==========================================================================

def bench_sessions_10k(n_sessions: int = 10_000, heartbeat_every: int = 5,
                       max_workers: int = 8) -> dict[str, Any]:
    """10000 轻量会话：SessionStore 建 session + N 条心跳消息（JSONL 真落盘）。

    「轻量会话」口径：不跑模型 loop（排除网络噪声），量的是 harness 的
    会话登记 / 事件链 append / 元数据投影——L2 运行时自身的调度底价。
    心跳：每会话追加 heartbeat_every 条 AgentMessage（模拟 OpenClaw heartbeat 巡检写链）。
    """
    from session.jsonl_session import SessionStore
    from core.events import AgentMessage

    tmp = Path(tempfile.mkdtemp(prefix="bench_r1_"))
    store = SessionStore(tmp / "sessions")

    def one_session(i: int) -> dict[str, Any]:
        s = store.new_main(label=f"load-{i}")
        for hb in range(heartbeat_every):
            s.append(AgentMessage(content=f"session-{i} heartbeat-{hb}"))
        # 读回校验（真实性断言：心跳必须真的在链上）
        n = len(s.events())
        assert n == heartbeat_every, (i, n)
        return n

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        counts = list(pool.map(one_session, range(n_sessions)))
    wall = time.perf_counter() - t0

    listed = store.list_sessions()
    total_events = sum(counts)
    size_mb = sum(p.stat().st_size for p in store.root.glob("*.jsonl")) / 1e6
    return {
        "bench": "R1 万级会话并发",
        "n_sessions": n_sessions,
        "heartbeat_per_session": heartbeat_every,
        "workers": max_workers,
        "wall_s": round(wall, 3),
        "sessions_per_s": round(n_sessions / wall, 1),
        "events_total": total_events,
        "events_per_s": round(total_events / wall),
        "sessions_listed": len(listed),
        "data_size_mb": round(size_mb, 2),
        "all_verified": all(c == heartbeat_every for c in counts),
    }


# ==========================================================================
# R2: 10 万 checkpoint 写入 + time-travel 读回
# ==========================================================================

def bench_checkpoints_100k(n_checkpoints: int = 100_000) -> dict[str, Any]:
    """CheckpointStore 批量写入 + latest/at_superstep 读回（编排层持久化成本底价）。

    checkpoint 体量按「真实小图」口径：state 含 2 个通道值 + pending_nodes +
    history 一条执行记录——不是空壳数字。
    """
    from orchestrate.graph import Checkpoint, CheckpointStore

    tmp = Path(tempfile.mkdtemp(prefix="bench_r2_"))
    store = CheckpointStore(tmp / "cp.jsonl")

    def mk_cp(i: int) -> Checkpoint:
        return Checkpoint(
            graph_id="bench-graph",
            superstep=i,
            state={"v": i, "last": f"node-{i % 16}"},
            pending_nodes=[],
            history=[{"node": f"n{i % 16}", "ok": True}],
        )

    t0 = time.perf_counter()
    for i in range(n_checkpoints):
        store.save(mk_cp(i))
    write_s = time.perf_counter() - t0

    t1 = time.perf_counter()
    latest = store.latest()
    assert latest is not None and latest.superstep == n_checkpoints - 1
    at = store.at_superstep(n_checkpoints // 2)
    assert at is not None and at.superstep == n_checkpoints // 2
    index_s = time.perf_counter() - t1

    # time-travel 语义真验证：读回中间点 state 值
    assert at.state["v"] == n_checkpoints // 2

    size_mb = store.path.stat().st_size / 1e6
    return {
        "bench": "R2 checkpoint 10万写入",
        "n_checkpoints": n_checkpoints,
        "write_s": round(write_s, 3),
        "write_per_s": round(n_checkpoints / write_s),
        "time_travel_index_s": round(index_s, 3),
        "latest_superstep_ok": latest.superstep == n_checkpoints - 1,
        "midpoint_state_ok": at.state["v"] == n_checkpoints // 2,
        "store_size_mb": round(size_mb, 2),
        "bytes_per_checkpoint": round(store.path.stat().st_size / n_checkpoints),
    }


# ==========================================================================
# R3: 无损压缩 10000 消息（协议规模 ×10 验证）
# ==========================================================================

def bench_compaction_10k(n_messages: int = 10_000, sample: int = 20) -> dict[str, Any]:
    """无损上下文协议万消息规模验证：快照 + 锚点 + 完整性三查（协议红线）。

    完整性主张（协议原文）：
      ① 锚点可恢复：抽样锚点一跳取回原文，与渲染上下文逐字一致
      ② 字节守恒：快照文件包含全部渲染行（零删除）
      ③ verify 自检通过：协议「抽锚点验证」规则的机器执行
    """
    from session.compaction import LosslessCompactor
    from core.events import AgentMessage, EventLog

    tmp = Path(tempfile.mkdtemp(prefix="bench_r3_"))
    log = EventLog(tmp / "s.jsonl")
    for i in range(n_messages):
        log.append(AgentMessage(content=f"消息{i}：无损上下文协议万级压测，正文 {'y' * (i % 80 + 30)}"))

    comp = LosslessCompactor(snapshot_dir=tmp / "snapshots", unit_lines=4)
    events = log.events()

    t0 = time.perf_counter()
    result = comp.compact(events)
    compact_s = time.perf_counter() - t0

    context = comp.render_context(events)
    ctx_lines = context.splitlines()
    t1 = time.perf_counter()
    checked = mismatches = 0
    anchors = result.anchors
    step = max(1, len(anchors) // sample)
    for a in anchors[::step][:sample]:
        recovered = comp.recover_anchor(a).splitlines()
        expect = ctx_lines[a.start_line - 1: a.end_line]
        checked += 1
        if recovered != expect:
            mismatches += 1
    recover_s = time.perf_counter() - t1

    snap_text = Path(result.snapshot_path).read_text(encoding="utf-8")
    snap_body = [ln for ln in snap_text.splitlines()[4:] if ln.strip()]
    byte_conserved = len(snap_body) == len(ctx_lines) and all(
        ln.split("| ", 1)[1] == e for ln, e in zip(snap_body, ctx_lines))
    verdict = comp.verify(result, samples=3)

    return {
        "bench": "R3 无损压缩万消息",
        "n_messages": n_messages,
        "anchors": len(anchors),
        "compact_s": round(compact_s, 3),
        "compact_msgs_per_s": round(n_messages / compact_s),
        "snapshot_mb": round(Path(result.snapshot_path).stat().st_size / 1e6, 3),
        "anchor_index_ratio": round(result.ratio(), 4),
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

def run_round2(out_path: str | Path | None = None, quick: bool = False) -> dict[str, Any]:
    """跑第二轮三项压测并出 markdown 报告。quick=True 小参数（冒烟 <20s）。"""
    if quick:
        suite: list[tuple[str, Callable[[], dict[str, Any]]]] = [
            ("R1", lambda: bench_sessions_10k(n_sessions=300, heartbeat_every=2)),
            ("R2", lambda: bench_checkpoints_100k(n_checkpoints=2_000)),
            ("R3", lambda: bench_compaction_10k(n_messages=500)),
        ]
    else:
        suite = [
            ("R1", bench_sessions_10k),
            ("R2", bench_checkpoints_100k),
            ("R3", bench_compaction_10k),
        ]

    out: dict[str, Any] = {"meta": {"python": _py(), "quick": quick, "round": 2,
                                    "ts": time.strftime("%Y-%m-%d %H:%M:%S")}, "results": []}
    for name, fn in suite:
        t0 = time.perf_counter()
        r = fn()
        r["bench_wall_s"] = round(time.perf_counter() - t0, 3)
        out["results"].append(r)
        print(f"[bench-r2] {r['bench']}: {r['bench_wall_s']}s", file=sys.stderr)

    if out_path is not None:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(render_markdown(out), encoding="utf-8")
    return out


def render_markdown(report: dict[str, Any]) -> str:
    """第二轮压测报告 → markdown。"""
    lines = [
        "# Einstein-Harness 第二轮压测报告（0.4.0）",
        "",
        f"> 环境: {report['meta']['python']} · {'快速档' if report['meta']['quick'] else '标准档'} · "
        f"{report['meta']['ts']}",
        "> 单机参考值（macOS arm64 / APFS），量级与比值是结论重点。",
        "",
    ]
    ok_flags = []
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
        for key in ("all_verified", "lossless", "latest_superstep_ok"):
            if key in r:
                ok_flags.append(bool(r[key]))
    verdict = "PASS" if all(ok_flags) else "FAIL"
    lines.insert(2, f"> 总裁决: **{verdict}**（正确性断言全过 = PASS）\n")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Einstein-Harness 第二轮压测")
    ap.add_argument("--quick", action="store_true", help="快速档（冒烟用）")
    ap.add_argument("--out", default="", help="markdown 报告输出路径")
    ap.add_argument("--json", action="store_true", help="额外打印 JSON 指标")
    args = ap.parse_args()
    out_path = args.out or None
    report = run_round2(out_path=out_path, quick=args.quick)
    print(render_markdown(report))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
