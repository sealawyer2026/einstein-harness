"""smoke 36 — observe.replay_html 轨迹页 + memfs 云备份 + round2 压测快速档（0.4.0）。"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def t_observe_memfs_bench() -> None:
    from core.events import (EventLog, UserMessage, AgentMessage, Action, Observation,
                             ErrorObservation, SteerRecord, CompactionRecord)
    from observe.replay_html import TrajectoryPageBuilder
    from observe.tracing import Tracer
    from orchestrate.graph import Checkpoint, CheckpointStore
    from memory.memfs import MemFS

    tmp = Path(tempfile.mkdtemp())

    # --- 36a. 轨迹页：全 kind 事件 + span 树 + checkpoint 三源合一
    log = EventLog(tmp / "run.jsonl")
    log.append(UserMessage(content="分析报告 sk-probe1234567890 应打码"))
    act = log.append(Action(tool="read_file", arguments={"path": "q3.xlsx"}))
    log.append(Observation(action_id=act.id, tool="read_file", content="Q3 +34%", metrics={}))
    log.append(ErrorObservation(source="loop", message="budget exceeded"))
    log.append(SteerRecord(content="改走摘要"))
    log.append(AgentMessage(content="完成"))
    snap = tmp / "snaps" / "full.md"
    snap.parent.mkdir(parents=True)
    snap.write_text("# snapshot", encoding="utf-8")
    log.append(CompactionRecord(snapshot_path=str(snap), anchors=["📎 a"], covered_upto_seq=5))

    tracer = Tracer(tmp / "trace.jsonl")
    t0 = tracer.start_trace("wf", "root")
    s1 = tracer.start_span(t0, "turn", "run")
    s2 = tracer.start_span(t0, "tool", "tool", parent=s1)
    tracer.end_span(s2, status="error", error="boom")
    tracer.end_span(s1, status="ok")
    tracer.end_trace(t0)

    store = CheckpointStore(tmp / "cp.jsonl")
    for i in range(3):
        store.save(Checkpoint(graph_id="g", superstep=i, state={"v": i}, pending_nodes=[], history=[]))

    b = TrajectoryPageBuilder(title="smoke36")
    data = json.loads(b.build_json(str(log.path), str(tmp / "trace.jsonl"), str(tmp / "cp.jsonl")))
    assert data["summary"]["total"] == 7
    assert data["summary"]["spans"] == 2 and data["summary"]["checkpoints"] == 3
    assert "sk-probe" not in json.dumps(data), "secrets must be masked"
    spans = data["spans"]
    assert spans[1]["parent_id"] == spans[0]["id"] and spans[1]["status"] == "error"
    assert all(s["duration_ms"] is not None for s in spans)
    html = b.build_html(str(log.path), str(tmp / "trace.jsonl"), str(tmp / "cp.jsonl"),
                        out_path=tmp / "replay.html")
    embedded = json.loads(html.split("const DATA = ", 1)[1].split(";\n", 1)[0])
    assert embedded["summary"] == data["summary"]
    # 页面 JS 语法合法（node 可用即验；不可用跳过——诚实跳过不算失败）
    import shutil
    if shutil.which("node"):
        rc = subprocess.run(["node", "-e",
                             f"const h=require('fs').readFileSync({str(tmp / 'replay.html')!r},'utf8');"
                             "const m=h.match(/<script>([\\s\\S]*)<\\/script>/);"
                             "new Function(m[1]);"],
                            capture_output=True, text=True)
        assert rc.returncode == 0, rc.stderr[:200]

    # --- 36b. MemFS 云备份：bundle 降级（无 remote）+ 真推（本地 bare remote）+ 恢复验证
    fs = MemFS(tmp / "mem")
    fs.commit("notes.md", "# v1", message="init")
    fs.commit("notes.md", "# v2", message="update")
    r = fs.push_backup()                                # 无 remote → bundle
    assert r["mode"] == "bundle_export" and r["ok"] and r["degraded"]
    bundle = Path(r["bundle_path"])
    assert bundle.exists() and bundle.stat().st_size > 0
    clone = tmp / "restored-bundle"
    rc = subprocess.run(["git", "clone", "-b", r["branch"], str(bundle), str(clone)],
                        capture_output=True, text=True)
    assert rc.returncode == 0, rc.stderr[:200]
    assert (clone / "refs" / "notes.md").read_text() == fs.head("notes.md").commit_id

    bare = tmp / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "memfs-backup", str(bare)], capture_output=True)
    r2 = fs.push_backup(remote=str(bare))
    assert r2["mode"] == "git_push" and r2["ok"] and not r2["degraded"]
    rc2 = subprocess.run(["git", "--git-dir", str(bare), "log", "--oneline"],
                         capture_output=True, text=True)
    assert "memfs backup" in rc2.stdout
    r3 = fs.push_backup(remote=str(tmp / "no-such-dir" / "x.git"))   # 坏 remote → bundle 降级
    assert r3["mode"] == "bundle_export" and r3["ok"] and r3["degraded"]
    assert "push failed" in r3["degraded_reason"]

    # --- 36c. round2 压测快速档：三项全过 + 正确性断言（万级/10万口径在标准档跑）
    from bench.round2 import run_round2
    report = run_round2(quick=True)
    assert len(report["results"]) == 3
    r1 = report["results"][0]
    assert r1["all_verified"] and r1["sessions_listed"] == r1["n_sessions"]
    r2b = report["results"][1]
    assert r2b["latest_superstep_ok"] and r2b["midpoint_state_ok"]
    r3b = report["results"][2]
    assert r3b["lossless"] and r3b["byte_conserved"] and r3b["verify_ok"]


if __name__ == "__main__":
    t_observe_memfs_bench()
    print("smoke36 observe/memfs/bench: OK")
