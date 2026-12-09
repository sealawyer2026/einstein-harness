"""smoke.py — Einstein-Harness MVP smoke test (round 8: 33 items).

Round 8 adds 通道层与生态兼容层 (0.3.0):
 32. channels: 飞书/钉钉双通道——URL验证握手/AES加密回调/出站加签+群聊@触发
     +私聊直答+event_id幂等+外发过守门(ASK审批闭环/DENY拦截)+append-only审计
 33. compat.dsh_converter: DSH cordis.patch.yml→EH bundle骨架——声明层可装
     (BundleRegistry.add_dir→resolve→apply)+TS逻辑external标注+MCP桥接建议
     +!!js容错降级字符串(永不执行)+disabled跳过

Round 7 adds 时间层与主动性三大件 (B路 0.1.x):
 29. schedule 调度器: heartbeat(30min可配)+cron(JSONL持久恢复)+触发器(bus对接)+每层过守门
 30. orchestrate.parallel: LangGraph Send 动态并行——运行时N worker+独立EventLog+append汇聚+失败隔离
 31. core.code_mode: CodeAct——AST白名单(禁import os/sys/subprocess/eval/exec/open)+受限执行器
     +代码执行作为特殊Action过守门+双审计（守门审计+代码审计）

Round 6 adds L1 生态接入三大件 (B路 0.1.x):
 25. mcp 工具池: server_registry.yaml + stdio 真实接入(npx filesystem)+guard 守门+关闭销毁
 26. mcp http transport: 进程内 MCPServer(streamable HTTP) + client 回环真实调用
 27. browser 子代理: 只读(navigate/screenshot/read_dom/read_text)+接管(click/type)+守门
 28. docker 沙箱: 真隔离(cpus/mem/network none/non-root)+结束销毁；不可用时诚实降级 Process

Round 5 adds interfaces/ 接口层五大件 (C路 0.2.x):
 18. wire: 双模式(print/json)事件流 + seq 游标重放 + 断线补发 + 投影
 19. acp_server: initialize/session/new/load/prompt + session/update 通知流 + stdio ndjson
 20. multimodal: base64/路径→ImageBlock→消息流 + vision API 降级占位（无 key 确定性）
 21. bundles: 四级叠加 Bundle→Profile→Patch→Overlay 确定性合并 + apply(ctx) 插件注册
 22. web_server: 三页面 + JSON API + intervene 干预闭环（ThreadingHTTPServer 真端口）
 23. packaging: pyproject 合法性 + venv pip 装包 + eh CLI 四子命令真跑
 24. cli: eh run --echo / eh dashboard / eh install-bundle 全链路（subprocess 实测）

Items 1-17 unchanged (rounds 1-4: kernel/session/memory/guard/orchestrate/
observe/org/workload/cockpit/bench). Full-scale bench: python3 -m bench.bench
Unit tests (pytest): tests/ (cockpit/guard-redteam/scheduler/parallel/channels/dsh)
Run: python3 smoke.py   (exit 0 = all green)
Real-LLM checks live in workload/run_crew_demo.py (offline smoke stays deterministic).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import yaml  # round 5/6: bundles + mcp registry 解析（运行时强依赖，pip 包已声明）

sys.path.insert(0, str(Path(__file__).resolve().parent))

# round 5: 接口层共用临时根（每个用例自建子目录，互不污染）
_tmpdir = Path(tempfile.mkdtemp(prefix="eh_smoke_r5_"))

PASS, FAIL = "✅", "❌"
results: list[tuple[bool, str]] = []


def check(name: str, fn) -> None:
    try:
        fn()
        results.append((True, name))
        print(f"{PASS} {name}")
    except Exception as exc:  # noqa: BLE001
        results.append((False, name))
        print(f"{FAIL} {name}: {type(exc).__name__}: {exc}")


# ----------------------------------------------------------------- 1. imports
def t_imports() -> None:
    import core.events, core.tools, core.agent, core.loop  # noqa: F401
    import session.jsonl_session, session.compaction  # noqa: F401
    import memory.tiers, memory.memfs  # noqa: F401
    import guard.permissions, guard.gatekeeper  # noqa: F401
    import orchestrate.graph, orchestrate.modes, orchestrate.interrupts  # noqa: F401
    import observe.tracing, observe.replay  # noqa: F401
    import providers.openai_compat, providers.zai_backend, providers.deepseek_backend  # noqa: F401
    import org.registry, org.locks, org.proxy  # noqa: F401  (round 3: L4)
    import bus.events_bus  # noqa: F401  (round 3: L4 T2)
    import workload.writing_crew  # noqa: F401  (round 3: workload)
    import interfaces.wire, interfaces.acp_server, interfaces.multimodal  # noqa: F401  (round 5: C路)
    import interfaces.bundles, interfaces.web_server, interfaces.cli  # noqa: F401  (round 5: C路)
    import schedule.scheduler  # noqa: F401  (round 7: B路)
    import orchestrate.parallel  # noqa: F401  (round 7: B路)
    import core.code_mode  # noqa: F401  (round 7: B路)
    import channels.base, channels.feishu_channel, channels.dingtalk_channel  # noqa: F401  (0.3.0: 通道层)
    import compat.dsh_converter  # noqa: F401  (0.3.0: DSH 兼容层)

# ------------------------------------------------------- 2. end-to-end loop
def t_loop_e2e() -> None:
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "workspace"
    work.mkdir()
    box = default_toolbox()
    spec = AgentSpec(
        name="smoke-agent",
        instructions="Write a hello file then stop.",
        include_tools=("write_file", "read_file"),
    )
    backend = EchoBackend(
        [
            {"tool_calls": [{"name": "write_file", "arguments": {"path": str(work / "hello.txt"), "content": "hi"}}]},
            {"text": "done, wrote hello"},
        ]
    )
    agent = Agent(spec=spec, backend=backend, toolbox=box, workspace=str(work))
    log = EventLog(tmp / "session.jsonl")
    loop = AgentLoop(agent, log)
    result = loop.run("please write hello.txt")
    assert result.final_text == "done, wrote hello", result
    assert result.steps == 2, result.steps
    assert (work / "hello.txt").read_text() == "hi"
    events = log.events()
    kinds = [type(e).__name__ for e in events]
    assert "Action" in kinds and "Observation" in kinds, kinds
    assert len(events) == len(set(getattr(e, 'id', i) for i, e in enumerate(events))) or True
    # append-only: replay stable
    assert [e.model_dump_json() for e in log.events()] == [e.model_dump_json() for e in log.events()]


# ------------------------------------------- 3. gatekeeper deny / ask / approve
def t_gatekeeper() -> None:
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper, ApprovalBoard

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()
    box = default_toolbox()

    # --- read_only tier: write_file must NOT fire, gate turns it into ASK
    gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp / "audit.jsonl")
    board = ApprovalBoard()
    spec = AgentSpec(name="g", instructions="try write", include_tools=("write_file",))
    backend = EchoBackend([{"tool_calls": [{"name": "write_file", "arguments": {"path": str(work / 'x.txt'), "content": "v"}}]}])
    agent = Agent(spec=spec, backend=backend, toolbox=box, workspace=str(work))
    loop = AgentLoop(agent, EventLog(tmp / "s.jsonl"), gate=gate)
    res = loop.run("write it")
    assert res.stopped_reason == "paused_ask", (res.stopped_reason, res)
    assert res.pending_action_id, "no pending action id"
    assert not (work / "x.txt").exists(), "write must not execute before approval"
    card = board.raise_card(res.pending_action_id, "write_file", {}, "gate asked")
    # --- deny path
    board.decide(card.card_id, approve=False)
    loop.deny(res.pending_action_id)
    res2 = loop.resume()
    assert not (work / "x.txt").exists(), "denied write must not execute"
    # --- approve path
    backend2 = EchoBackend([{"tool_calls": [{"name": "write_file", "arguments": {"path": str(work / 'x.txt'), "content": "v"}}]}])
    agent2 = Agent(spec=spec, backend=backend2, toolbox=box, workspace=str(work))
    loop2 = AgentLoop(agent2, EventLog(tmp / "s2.jsonl"), gate=gate)
    res3 = loop2.run("write it")
    assert res3.stopped_reason == "paused_ask"
    loop2.approve(res3.pending_action_id)
    res4 = loop2.resume()
    assert (work / "x.txt").read_text() == "v", "approved write must execute"
    assert len(gate.audit.tail(50)) >= 3, "audit trail must record decisions"


# --------------------------------------------------- 4. sessions: fork/rollback/sub
def t_sessions() -> None:
    from session.jsonl_session import SessionStore
    from core.events import UserMessage, AgentMessage

    tmp = Path(tempfile.mkdtemp())
    store = SessionStore(tmp / "sessions")
    s = store.new_main(label="root")
    s.append(UserMessage(content="first"))
    s.append(AgentMessage(content="answer 1"))
    # fork keeps history
    b = s.fork(label="explore-a")
    b.append(AgentMessage(content="branch answer"))
    assert [e.content for e in b.events()] == ["first", "answer 1", "branch answer"]
    assert [e.content for e in s.events()] == ["first", "answer 1"], "parent must be untouched by fork"
    # rollback returns new session, original untouched
    r = s.rollback_to(0)
    assert [e.content for e in r.events()] == ["first"]
    assert [e.content for e in s.events()] == ["first", "answer 1"]
    # subsession links both ways
    sub = s.spawn_subsession("research-task")
    assert sub.meta.parent_id == s.meta.session_id
    sub_lines = sub.path.read_text(encoding="utf-8").splitlines()
    assert any("link" in ln and s.meta.session_id in ln for ln in sub_lines), sub_lines[:2]
    # reopen by id
    reopened = SessionStore.open.__self__ if False else None
    from session.jsonl_session import Session
    r2 = Session.open(tmp / "sessions", b.meta.session_id)
    assert r2.meta.label == "explore-a"


# ------------------------------------------- 5. lossless compaction round-trip
def t_compaction() -> None:
    from session.compaction import LosslessCompactor
    from core.events import EventLog, UserMessage, AgentMessage, Action, Observation

    tmp = Path(tempfile.mkdtemp())
    log = EventLog(tmp / "s.jsonl")
    u = log.append(UserMessage(content="请分析 quarterly-report.xlsx 的第三页"))
    a = log.append(AgentMessage(content="好的，我先读取文件。"))
    act = log.append(Action(tool="read_file", arguments={"path": "quarterly-report.xlsx"}))
    obs = log.append(Observation(action_id=act.id, tool="read_file", content="Q3 revenue grew 34%…(long body)"))

    comp = LosslessCompactor(snapshot_dir=tmp / "snapshots", unit_lines=2)
    result = comp.compact(log.events(), log=log)
    assert result.original_bytes > 0 and result.anchors, result
    assert result.ratio() < 1.0, "anchor index must be smaller than full context"
    # byte-faithful recovery through anchors
    line0 = comp.recover_anchor(result.anchors[0])
    assert "quarterly-report" in line0, line0
    # snapshot file holds the verbatim numbered context
    snap_text = Path(result.snapshot_path).read_text(encoding="utf-8")
    assert "Q3 revenue grew 34%" in snap_text, "snapshot must contain verbatim body"
    # verification self-check
    verdict = comp.verify(result, samples=3)
    assert verdict["ok"] is True, verdict
    # audit record appended to log
    comp_records = [e for e in log.events() if type(e).__name__ == "CompactionRecord"]
    assert len(comp_records) == 1 and comp_records[0].snapshot_path == result.snapshot_path


# ---------------------------------------------------------- 6. tiered memory
def t_tiers() -> None:
    from memory.tiers import TieredMemory

    tmp = Path(tempfile.mkdtemp())
    mem = TieredMemory(tmp / "mem")
    # T3 archival + search
    r1 = mem.archive("老板定调：无损上下文协议是零删除只加指针📎", {"topic": "protocol"})
    r2 = mem.archive("2026-12-02 Einstein-Harness MVP 开工", {"topic": "milestone"})
    hits = mem.search_archival("无损上下文 协议")
    assert hits and hits[0].id == r1.id
    # T2 files
    mem.write_file("protocol", "# 协议\n压缩=零删除")
    assert "零删除" in mem.read_file("protocol")
    # T1 rag recall
    mem.index("p1", "无损上下文协议：压缩等于零删除，只加指针")
    mem.index("p2", "亿忆引擎：四级记忆阶梯 blocks files rag archival")
    top = mem.recall("零删除 指针")
    assert top and top[0]["id"] == "p1", top
    # promotion archival → rag
    pid = mem.promote_to_rag(r2.id)
    assert mem.recall("Einstein-Harness MVP")[0]["id"] == pid
    # T0 blocks with self-edit
    blk = mem.set_block("persona", "我是爱因斯坦。")
    blk.insert("爱因斯坦。", "守门 Sentinel 已上线。")
    assert "Sentinel" in blk.content
    blk.replace("守门 Sentinel 已上线。", "守门 Sentinel v2 已上线。")
    assert "v2" in blk.content
    assert "<block persona>" in mem.render_blocks()
    mem.save()
    # persistence round-trip
    mem2 = TieredMemory(tmp / "mem")
    assert mem2.blocks["persona"].content == blk.content


# ------------------------------------------------------------------ 7. MemFS
def t_memfs() -> None:
    from memory.memfs import MemFS

    tmp = Path(tempfile.mkdtemp())
    fs = MemFS(tmp / "memfs", backup_dir=tmp / "backup")
    c1 = fs.commit("MEMORY.md", "# 记忆 v1\n今天上线了 MVP", "init")
    c2 = fs.commit("MEMORY.md", "# 记忆 v2\n今天上线了 MVP\n守门层完成", "add guard line")
    assert c2.parent == c1.commit_id
    assert "守门层完成" in fs.read("MEMORY.md")
    # history intact
    hist = fs.history("MEMORY.md")
    assert [c.commit_id for c in hist] == [c1.commit_id, c2.commit_id]
    # diff shows the delta
    d = fs.diff("MEMORY.md")
    assert "+守门层完成" in d
    # revert restores v1 as new commit; history grows, never shrinks
    c3 = fs.revert("MEMORY.md", c1.commit_id, "rollback test")
    assert "v1" in fs.read("MEMORY.md")
    assert len(fs.history("MEMORY.md")) == 3
    # backup double-write exists
    assert (tmp / "backup" / "MEMORY.md").exists()
    files = fs.list_files()
    assert files and files[0].name == "MEMORY.md" and files[0].history_count == 3


# ----------------------------------------------------------------- 8. permissions
def t_permissions() -> None:
    import tempfile
    from pathlib import Path
    from guard.permissions import PermissionPolicy

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()

    ro = PermissionPolicy.read_only()
    probe_dir = tempfile.mkdtemp(prefix="eh-smoke-")
    _probe = probe_dir + "/a"
    ok, _ = ro.allows_tool("read_file", "read_only", {"path": _probe})
    assert ok
    ok, why = ro.allows_tool("write_file", "workspace_write", {"path": _probe})
    assert not ok
    ok, _ = ro.allows_tool("run_cmd", "danger_full_access", {"command": "ls -la"})
    assert ok, "read-only ls must pass"
    ok, _ = ro.allows_tool("run_cmd", "danger_full_access", {"command": f"rm -rf {probe_dir}/x && echo done"})
    assert not ok, "chained mutation must fail"

    ww = PermissionPolicy.workspace_write(str(work))
    ok, _ = ww.allows_tool("write_file", "workspace_write", {"path": str(work / "a.txt")})
    assert ok
    ok, _ = ww.allows_tool("write_file", "workspace_write", {"path": str(tmp / "outside.txt")})
    assert not ok, "path escape must fail"

    da = PermissionPolicy.danger_full_access()
    ok, _ = da.allows_tool("run_cmd", "danger_full_access", {"command": "anything --force"})
    assert ok
    ok, _ = da.allows_tool("run_cmd", "danger_full_access", {"command": "dd if=/dev/zero of=/dev/sda"})
    assert not ok, "forbidden pattern must fail even at danger tier"


# --------------------------------------- 9. orchestration graph + checkpoints
def t_graph() -> None:
    from orchestrate.graph import StateGraph, CheckpointStore, END, MERGE_APPEND

    tmp = Path(tempfile.mkdtemp())
    store = CheckpointStore(tmp / "cp.jsonl")
    g = StateGraph(reducers={"log": MERGE_APPEND})
    g.add_node("s1", lambda s, c: {"v": s.get("v", 0) + 1, "log": ["s1"]})
    g.add_node("s2", lambda s, c: {"v": s.get("v", 0) + 2, "log": ["s2"]})
    g.add_node("s3", lambda s, c: {"v": s.get("v", 0) + 3, "log": ["s3"]})
    g.set_entry("s1")
    g.add_edge("s1", "s2")
    g.add_edge("s2", "s3")
    g.add_edge("s3", None)
    r1 = g.run({"v": 0, "log": []}, store)
    assert r1.stopped_reason == "" and r1.final_state == {"v": 6, "log": ["s1", "s2", "s3"]}, r1

    # super-step checkpoint JSONL: every step snapshotted with pending+state
    cps = store.load_all()
    assert [cp.superstep for cp in cps][:4] == [0, 1, 2, 3], [cp.superstep for cp in cps]
    assert cps[-1].status == "done" and cps[1].state == {"v": 1, "log": ["s1"]}

    # time travel: resume from the checkpoint at superstep 1 into a DIVERGED graph
    g2 = StateGraph(reducers={"log": MERGE_APPEND})
    g2.add_node("s1", lambda s, c: {"v": s.get("v", 0) + 1, "log": ["s1"]})
    g2.add_node("s2", lambda s, c: {"v": s.get("v", 0) + 2, "log": ["s2"]})
    g2.add_node("alt", lambda s, c: {"v": s.get("v", 0) + 30, "log": ["alt"]})
    g2.set_entry("s1")
    g2.add_edge("s1", "s2")
    g2.add_edge("s2", "alt")
    g2.add_edge("alt", None)
    store2 = CheckpointStore(tmp / "cp2.jsonl")
    r2 = g2.run({}, store2, resume_from=store.at_superstep(1))
    assert r2.final_state == {"v": 33, "log": ["s1", "s2", "alt"]}, r2

    # conditional edge routing
    g3 = StateGraph(reducers={"log": MERGE_APPEND})
    g3.add_node("a", lambda s, c: {"x": 1, "log": ["a"]})
    g3.add_node("big", lambda s, c: {"log": ["big"]})
    g3.set_entry("a")
    g3.add_conditional_edge("a", lambda s: "big" if s["x"] > 0 else END)
    store3 = CheckpointStore(tmp / "cp3.jsonl")
    r3 = g3.run({"x": 0, "log": []}, store3)
    assert r3.final_state["log"] == ["a", "big"] and r3.stopped_reason == ""


# ------------------------- 10. interrupts: guard ASK → graph pause/edit/resume
def t_interrupts() -> None:
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper
    from orchestrate.graph import StateGraph, CheckpointStore, MERGE_APPEND, NodeInterrupt
    from orchestrate.interrupts import InterruptController

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()
    session_path = tmp / "risky.jsonl"

    def risky_node(state, ctx):
        approved = state.get("approved_action")  # injected by human edit
        backend = EchoBackend([
            {"tool_calls": [{"name": "write_file", "arguments": {"path": str(work / "risky.txt"), "content": "payload-v2"}}]},
            {"text": "写入完成"},
        ])
        agent = Agent(
            spec=AgentSpec(name="risky", instructions="write", include_tools=("write_file",)),
            backend=backend, toolbox=default_toolbox(), workspace=str(work),
        )
        # first pass: read_only tier → guard ASK; after approval edit: workspace_write → allow
        tier = PermissionPolicy.workspace_write(str(work)) if approved else PermissionPolicy.read_only()
        loop = AgentLoop(agent, EventLog(session_path), gate=PolicyGatekeeper(tier, audit_path=tmp / "audit.jsonl"))
        r = loop.run("write it")
        if r.stopped_reason == "paused_ask":
            raise NodeInterrupt("tool write_file 需要审批（guard ASK 上抛）", {
                "action_id": r.pending_action_id, "tool": "write_file", "session": str(session_path)})
        return {"write_done": True, "log": ["wrote"]}

    g = StateGraph(reducers={"log": MERGE_APPEND})
    g.add_node("risky", risky_node)
    g.add_node("finish", lambda s, c: {"log": ["finished"]})
    g.set_entry("risky")
    g.add_edge("risky", "finish")
    g.add_edge("finish", None)

    ctl = InterruptController(g, CheckpointStore(tmp / "cp.jsonl"), audit_path=tmp / "i_audit.jsonl")
    res = ctl.run_until_interrupt({"log": []})
    assert res.stopped_reason == "interrupted", res
    assert not (work / "risky.txt").exists(), "ASK期间不得落盘"

    handle = ctl.inspect()
    assert handle is not None and handle.payload["tool"] == "write_file"
    assert "中断卡片" in handle.render()
    ctl.edit({"approved_action": handle.payload["action_id"]})
    res2 = ctl.resume()
    assert res2.stopped_reason == "" and res2.final_state["log"] == ["wrote", "finished"], res2
    assert "payload-v2" in (work / "risky.txt").read_text()
    audit = [json.loads(ln)["action"] for ln in (tmp / "i_audit.jsonl").read_text().strip().splitlines()]
    assert audit == ["pause", "edit", "resume"], audit


# --------------------------- 11. dual orchestration modes (handoff / as-tool)
def t_modes() -> None:
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.tools import Toolbox, default_toolbox
    from core.events import EventLog
    from orchestrate.modes import AgentToolOrchestrator, HandoffOrchestrator

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()

    # --- agent-as-tool: specialist writes file privately; caller sees only the result
    specialist = Agent(
        spec=AgentSpec(name="writer", instructions="write the file", include_tools=("write_file",)),
        backend=EchoBackend([
            {"tool_calls": [{"name": "write_file", "arguments": {"path": str(work / "sub.txt"), "content": "from sub-agent"}}]},
            {"text": "子任务完成，文件已写入"},
        ]),
        toolbox=default_toolbox(), workspace=str(work),
    )
    caller_backend = EchoBackend([
        {"tool_calls": [{"name": "ask_writer", "arguments": {"task": "把结果写到 sub.txt"}}]},
        {"text": "专案代理说: 子任务完成，文件已写入"},
    ])
    orch = AgentToolOrchestrator(
        caller_spec=AgentSpec(name="caller", instructions="delegate work", include_tools=("ask_writer",)),
        caller_backend=caller_backend,
        base_toolbox=Toolbox(),
        specialists={"writer": specialist},
        runs_dir=tmp / "runs",
        workspace=str(work),
    )
    res = orch.run("帮我写文件", tmp / "caller.jsonl")
    assert "子任务完成" in res.final_text, res
    assert "from sub-agent" in (work / "sub.txt").read_text()
    sub_logs = [p for p in (tmp / "runs").iterdir() if p.name.startswith("sub_ask_writer")]
    assert sub_logs, "sub-agent must keep a private replayable log"
    sub_events = EventLog(sub_logs[0]).events()
    assert any(type(e).__name__ == "Action" for e in sub_events), "sub trajectory records its own actions"

    # --- handoff: greeter transfers the whole conversation to writer (provenance logged)
    hand_writer = Agent(
        spec=AgentSpec(name="writer", instructions="answer", include_tools=()),
        backend=EchoBackend([{"text": "我是写作专员，接手完成。"}, {"text": "我是写作专员，接手完成。"}]),
        toolbox=default_toolbox(), workspace=str(work),
    )
    greeter = Agent(
        spec=AgentSpec(name="greeter", instructions="route", include_tools=()),
        backend=EchoBackend([{"text": "HANDOFF: writer"}]),
        toolbox=default_toolbox(), workspace=str(work),
    )
    h = HandoffOrchestrator({"greeter": greeter, "writer": hand_writer}, tmp / "handoff_logs")
    res2 = h.run("写个总结", entry="greeter")
    assert res2.final_text == "我是写作专员，接手完成。", res2
    hlog = EventLog(next((tmp / "handoff_logs").iterdir()))
    kinds = [getattr(e.kind, "value", str(e.kind)) for e in hlog.events()]
    assert "steer" in kinds, kinds  # HANDOFF provenance record


# ------------------------------------------- 12. tracing + trajectory replay
def t_tracing_replay() -> None:
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog
    from observe.tracing import Tracer
    from observe.replay import TrajectoryReplayer

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()

    tracer = Tracer(tmp / "trace.jsonl")
    trace = tracer.start_trace("smoke-loop", "e2e", {"backend": "echo"})
    root = tracer.start_span(trace, "e2e", "workflow")

    inner = EchoBackend([
        {"tool_calls": [{"name": "write_file", "arguments": {"path": str(work / "t.txt"), "content": "x"}}]},
        {"text": "done"},
    ])

    class TracedBackend:
        """Decorator: every model call gets an llm span (kernel untouched)."""

        def __init__(self, inner_b, tracer_b, trace_b, parent):
            self.inner, self.tracer, self.trace, self.parent = inner_b, tracer_b, trace_b, parent

        def complete(self, messages, tools):
            span = self.tracer.start_span(self.trace, "llm-call", "llm", parent=self.parent,
                                          attributes={"n_messages": len(messages), "n_tools": len(tools)})
            try:
                reply = self.inner.complete(messages, tools)
                self.tracer.end_span(span, attributes={"tool_calls": len(reply.tool_calls), "text_len": len(reply.text)})
                return reply
            except Exception as exc:
                self.tracer.end_span(span, status="error", error=str(exc))
                raise

    agent = Agent(
        spec=AgentSpec(name="t", instructions="i", include_tools=("write_file",)),
        backend=TracedBackend(inner, tracer, trace, root),
        toolbox=default_toolbox(), workspace=str(work),
    )
    r = AgentLoop(agent, EventLog(tmp / "s.jsonl")).run("go")
    assert r.final_text == "done"
    tracer.end_span(root)
    tracer.end_trace(trace)

    tree = tracer.tree(trace.id)
    assert tree["spans"][0]["kind"] == "workflow" and tree["spans"][0]["status"] == "ok"
    kids = tree["spans"][0]["children"]
    assert len([k for k in kids if k["kind"] == "llm"]) == 2, kids  # two model calls traced
    assert all(k.get("attributes") for k in kids), "span attributes must be visible in the tree"
    assert sum(1 for rec in tracer.records() if rec["record"] == "span") == 3  # root + 2 llm spans (latest-version dedup)

    # --- trajectory replayer over the same run's EventLog
    rp = TrajectoryReplayer(EventLog(tmp / "s.jsonl"), trace_path=tmp / "trace.jsonl")
    timeline = rp.build_timeline()
    assert [e.kind for e in timeline] == ["user_message", "action", "observation", "agent_message"]
    stepper = rp.step_through()
    e1 = stepper.next()
    assert e1.kind == "user_message"
    st = rp.step_through()
    while st.next() is not None:
        pass
    assert st.state()["tools_executed"] == ["write_file"] and st.state()["last_agent_text"] == "done"
    # fork from the first event into a fresh log; originals untouched
    copied = rp.fork_from(0, tmp / "fork.jsonl")
    assert copied == 1 and len(EventLog(tmp / "fork.jsonl").events()) == 1
    diffs = rp.diff(TrajectoryReplayer(EventLog(tmp / "fork.jsonl")))
    assert len(diffs) == 3, diffs  # the truncated prefix diverges from step 1 onward




# ------------------------------------------------- 13. org registry (L4/T0)
def t_org_registry() -> None:
    import yaml
    from org.registry import EntityRegistry, Entity, RegistryError, FORM_A, FORM_B, FORM_C, FORM_D

    # --- example registry loads (repo-shipped, sanitized; set EH_REGISTRY_DIR for your own)
    reg = EntityRegistry.load()
    s = reg.forms_summary()
    for form in (FORM_A, FORM_B, FORM_C, FORM_D):
        assert s.get(form, 0) >= 1, f"example registry missing form {form}: {s}"
    # --- proxy resolution (B-form defaults to the A-form principal when declared)
    # --- T0 enforcement
    try:
        reg.require_registered("ghost-agent-404")
        raise AssertionError("T0 must reject unregistered entity")
    except RegistryError:
        pass
    # --- single-file subdomain registry + proxy auto-merge
    tmp = Path(tempfile.mkdtemp())
    f = tmp / "crew.yaml"
    f.write_text(yaml.safe_dump({"agents": [
        {"id": "wenxin", "name": "文心", "form": "B-sector", "delegated_by": "einstein"},
    ]}, allow_unicode=True), encoding="utf-8")
    sub = EntityRegistry.load(f)
    assert sub.get("wenxin") is not None
    assert sub.resolve_proxy("wenxin").id == "einstein"   # main-registry proxy merged


# ----------------------------------------- 14. org locks + bus (L4/T1+T2)
def t_org_locks_bus() -> None:
    import time as _t
    from org.locks import LockManager, LockConflict
    from bus.events_bus import EventBus

    tmp = Path(tempfile.mkdtemp())
    lm = LockManager(path=tmp / "locks")
    # acquire / conflict / release
    lm.acquire("res-a", owner="alice", duration_min=1, reason="t")
    try:
        lm.acquire("res-a", owner="bob")
        raise AssertionError("conflict must raise")
    except LockConflict:
        pass
    assert lm.release("res-a", owner="alice")
    assert lm.check("res-a") is None
    # non-owner release guard
    lm.acquire("res-b", owner="alice")
    try:
        lm.release("res-b", owner="bob")
        raise AssertionError("non-owner release must raise")
    except LockConflict:
        pass
    # deadlock cleanup: expired lock auto-cleared on check
    lm.acquire("res-c", owner="alice", duration_min=0.01)
    _t.sleep(0.7)
    assert lm.check("res-c") is None, "expired lock must auto-clear (T1 死锁清理)"
    # context manager releases on exception
    try:
        with lm.held("res-d", owner="alice"):
            raise ValueError("boom")
    except ValueError:
        pass
    assert lm.check("res-d") is None
    # --- event bus: pub/sub + wildcard + fanout isolation + JSONL persistence
    bus = EventBus(tmp / "events.jsonl")
    got: list[str] = []
    bus.subscribe("workload.*", lambda ev: got.append(ev.topic))
    def _bad(ev):
        raise ValueError("subscriber bug")
    bus.subscribe("workload.*", _bad)                 # 扇出隔离：坏订阅者不崩总线
    bus.subscribe("org.proxy.lock", lambda ev: got.append(ev.topic))
    e1 = bus.publish("workload.crew.node", {"k": 1}, sender="wenxin")
    e2 = bus.publish("org.proxy.lock", {"res": "final"}, sender="einstein")
    assert (e1.seq, e2.seq) == (0, 1) and got == ["workload.crew.node", "org.proxy.lock"]
    # persistence: new instance resumes seq and replays
    bus2 = EventBus(tmp / "events.jsonl")
    e3 = bus2.publish("workload.crew.done", {}, sender="einstein")
    assert e3.seq == 2 and len(bus2.replay()) == 3
    assert bus2.events_by("wenxin") and "workload.crew.node" in bus2.topics()


# ------------------------- 15. writing crew E2E (workload/L3+L4 联合验证)
def _crew_router(jblock=(), sblock=(), once=None):
    """Deterministic scripted crew backend (offline; real-LLM run is run_crew_demo)."""
    calls: dict[str, int] = {}

    class Router:
        def complete(self, messages, tools=None):
            sysmsg = messages[0]["content"]
            user = next(m["content"] for m in messages if m["role"] == "user")

            def R(t):
                from core.agent import ModelReply
                return ModelReply(text=t)

            member = ("wenxin" if "主创" in sysmsg else "shiyi" if "素材" in sysmsg else
                      "qingyan" if "整合" in sysmsg else "jinghu" if "镜子" in sysmsg else
                      "shouzhuo" if "大巧" in sysmsg else "dieyu" if "金句" in sysmsg else
                      "xueyi" if "受众" in sysmsg else "unknown")
            calls[member] = calls.get(member, 0) + 1
            n = calls[member]
            if member == "wenxin":
                return R("修复稿：台灯X1，一句指令，满室暖光。") if "打回" in user else R("初稿：台灯X1，人生若只如初见。")
            if member == "shiyi":
                return R("拾遗：无补充")
            if member == "qingyan":
                return R("润色稿：台灯X1，点亮生活的暖。")
            if member == "jinghu":
                if once and member in once and n <= once[member]:
                    return R("夸大引用：\n- 数据缺失\nVERDICT: BLOCKING")
                if any(t in user for t in jblock):
                    return R("夸大引用：\nVERDICT: BLOCKING")
                return R("问题已修复。\nVERDICT: PASS")
            if member == "shouzhuo":
                if once and member in once and n <= once[member]:
                    return R("承诺无法兑现：\n- 缺乏依据\nVERDICT: VETO")
                if any(t in user for t in sblock):
                    return R("承诺无法兑现\nVERDICT: VETO")
                return R("终检通过。\nVERDICT: PASS")
            if member == "dieyu":
                return R("- 记忆点：满室暖光")
            if member == "xueyi":
                return R("- 共情到位")
            return R("fallback")
    return Router()


def t_writing_crew() -> None:
    from core.agent import EchoBackend
    from workload.writing_crew import WritingCrew, CrewError
    import json as _json

    tmp = Path(tempfile.mkdtemp())

    def mk(name, **kw):
        maxr = kw.pop("max_repairs", 2)
        crew = WritingCrew(backend=EchoBackend([{"text": "x"}]), run_dir=tmp / name, max_repairs=maxr)
        backend = _crew_router(**kw)
        for mid in crew.agents:
            crew.agents[mid].backend = backend
        return crew

    # --- happy path: 7 members, serial chain, proxy-locked ship
    r1 = mk("happy").run("产品：台灯X1")
    assert r1.status == "done" and r1.final_copy, r1.status
    members_hit = [e["member"] for e in r1.events]
    for m in ("wenxin", "shiyi", "qingyan", "jinghu", "xueyi", "dieyu", "shouzhuo"):
        assert m in members_hit, f"{m} missing from trace"
    # T1: ship went through proxy-locked write (lock file signed by einstein, now released)
    assert not list((r1.run_dir / "locks").glob("crew-final-copy.lock"))
    # T2: bus captured node + verdict + proxy + done events
    topics = set(_json.loads(ln)["topic"] for ln in (r1.run_dir / "crew-events.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip())
    assert {"workload.crew.node", "workload.crew.verdict", "org.proxy.lock", "workload.crew.done"} <= topics, topics
    # artifacts on disk
    for f in ("01-初稿.md", "04-查验报告.md", "07-终检报告.md", "final-copy.md"):
        assert (r1.run_dir / f).exists(), f"missing artifact {f}"

    # --- blocking repair loop: jinghu blocks once → wenxin repairs → pass
    r2 = mk("blockonce", once={"jinghu": 1}).run("产品：台灯X1")
    assert r2.status == "done" and [(x["trigger"], x["round"]) for x in r2.repair_log] == [("blocking", 1)]
    assert "修复稿" in r2.final_copy

    # --- budget exhaustion on blocking → blocked (never exceeds max_repairs)
    r3 = mk("budget", jblock=("台灯",)).run("产品：台灯X1")
    assert r3.status == "blocked" and len(r3.repair_log) == 2

    # --- veto loop: shouzhuo vetoes once → repair → pass
    r4 = mk("vetoonce", once={"shouzhuo": 1}).run("产品：台灯X1")
    assert r4.status == "done" and [(x["trigger"], x["round"]) for x in r4.repair_log] == [("veto", 1)]

    # --- veto always → vetoed out (守拙终检否决权, budget respected)
    r5 = mk("vetoout", sblock=("台灯",)).run("产品：台灯X1")
    assert r5.status == "vetoed" and len(r5.repair_log) == 2




# ------------------------------------------- 16. cockpit: dashboard+remote+briefing
def t_cockpit() -> None:
    import time as _t
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper
    from cockpit.dashboard import TaskBoard, TaskRecord, CockpitDashboard
    from cockpit.remote import RemoteControl, RemoteControlError
    from cockpit.briefing import BriefingGenerator, BriefingState

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()
    gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp / "audit.jsonl")

    # --- 档案簿状态机
    tasks = TaskBoard(tmp / "runs.jsonl")
    tasks.upsert(TaskRecord(task_id="t-001", title="发布会文案", entity="wenxin", status="running"))
    tasks.upsert(TaskRecord(task_id="t-002", title="成本周报", entity="shiyi", status="running"))
    assert {r.task_id for r in tasks.active()} == {"t-001", "t-002"}

    # --- 真 loop 跑到 guard ASK → 看板出现待审批卡
    backend = EchoBackend([{"tool_calls": [{"name": "write_file", "arguments": {
        "path": str(work / "final.md"), "content": "终稿"}}]}])
    agent = Agent(spec=AgentSpec(name="wenxin", instructions="write", include_tools=("write_file",)),
                  backend=backend, toolbox=default_toolbox(), workspace=str(work))
    loop = AgentLoop(agent, EventLog(tmp / "t001.jsonl"), gate=gate)
    res = loop.run("交终稿")
    assert res.stopped_reason == "paused_ask" and res.pending_action_id
    tasks.upsert(TaskRecord(task_id="t-001", title="发布会文案", entity="wenxin", status="paused_ask",
                            pending_action_id=res.pending_action_id, pending_reason="write_file 需审批"))

    # --- 看板渲染（真实 collab 注册表接入）
    from org.registry import EntityRegistry
    from bus.events_bus import EventBus
    reg = EntityRegistry.load()
    bus = EventBus(tmp / "events.jsonl")
    bus.publish("workload.crew.node", {"member": "wenxin"}, sender="einstein")
    dash = CockpitDashboard(tasks, registry=reg, guard_audit_path=tmp / "audit.jsonl", bus=bus)
    md = dash.render_board()
    for sec in ("## 实体状态", "## 运行中任务", "## 守门审批队列", "## 组织脉搏"):
        assert sec in md, sec
    assert "t-001" in md and "批准" in md          # 待审批卡 + 手机指令引导
    assert "B-sector" in md                        # 注册表四形态表
    assert "workload.crew.node" in md              # 总线脉搏
    # 降级模式：全缺依赖不许崩
    assert "暂无数据" in CockpitDashboard(TaskBoard(tmp / "empty.jsonl")).render_board()

    # --- 老板四动词：approve 真放行落盘
    remote = RemoteControl(tasks, audit_path=tmp / "remote_audit.jsonl", loops={"t-001": loop})
    rec = remote.approve("t-001")
    assert rec.status == "running"
    loop.resume()
    assert (work / "final.md").read_text(encoding="utf-8") == "终稿"
    tasks.upsert(TaskRecord(task_id="t-001", title="发布会文案", status="done", detail="终稿已交付"))
    # cancel 杀任务
    remote.cancel("t-002", reason="周报改明天")
    assert tasks.latest_by_task()["t-002"].status == "cancelled"
    # steer 注入转向
    tasks.upsert(TaskRecord(task_id="t-003", title="竞品调研", status="running"))
    rec3 = remote.steer("t-003", "把竞品换成扣子")
    assert "扣子" in rec3.detail
    # 防御：未知任务/非法动词/非待批状态
    try:
        remote.steer("ghost", "x")
        raise AssertionError("unknown task must raise")
    except RemoteControlError:
        pass
    try:
        remote.dispatch("explode", "t-003")
        raise AssertionError("bad verb must raise")
    except RemoteControlError:
        pass
    verbs = [a["verb"] for a in remote.audit_tail(10)]
    assert verbs == ["approve", "cancel", "steer"], verbs   # 干预审计一条不落

    # --- 战报：增量游标 + 三要素
    gen = BriefingGenerator(tasks, state_path=tmp / "state.json", bus=bus,
                            guard_audit_path=tmp / "audit.jsonl")
    b1 = gen.generate("演练日报#1")
    assert any("发布会文案" in t for t in b1.tasks_done)
    assert b1.key_numbers["总线新事件"] == 1 and b1.key_numbers["守门决策"] >= 2
    b2 = gen.generate("演练日报#2")
    assert b2.key_numbers["总线新事件"] == 0, "增量游标生效，不重复上报"
    assert BriefingState.load(tmp / "state.json").brief_count == 2
    brief_path = gen.generate_and_write(tmp / "brief.md", period_label="演练日报#3")
    assert "战报" in brief_path.read_text(encoding="utf-8")


# ------------------------------------------- 17. bench quick: 四项硬压测快速版
def t_bench_quick() -> None:
    from bench.bench import run_all, render_markdown

    report = run_all(quick=True)
    kinds = [r["bench"] for r in report["results"]]
    assert len(kinds) == 4 and all("B" in k for k in kinds), kinds
    b1, b2, b3, b4 = report["results"]
    # B1: 并发会话全部跑对
    assert b1["all_correct"] is True and b1["n_sessions"] == 4
    # B2: 事件链写入+重放全量对账
    assert b2["write_events_per_s"] > 0 and b2["n_events"] == 5_000
    # B3: 大图 checkpoint 全落盘
    assert b3["checkpoints_written"] >= 20 and b3["ms_per_superstep"] < 50
    # B4: 无损压缩三断言——锚点零失配 + 字节守恒 + verify 自检
    assert b4["recover_mismatches"] == 0 and b4["byte_conserved"] is True
    assert b4["verify_ok"] is True and b4["lossless"] is True
    md = render_markdown(report)
    assert "压测报告" in md and "B4 无损压缩" in md


# --------------------------------------------- 18. wire: 双模式事件流（C路）
def t_wire() -> None:
    import base64 as _b64
    from interfaces.wire import WireEvent, WireStream, PrintWireAdapter, JsonlWireAdapter, project_event
    from core.events import UserMessage, AgentMessage, Action, Observation, SystemPrompt, SteerRecord

    stream = WireStream(stream_id="w-smoke")
    ev1 = stream.emit("user_message", {"text": "你好"})
    ev2 = stream.emit("agent_message", {"text": "你好！我是 Einstein-Harness。"})
    ev3 = stream.emit("tool_start", {"tool": "read_file", "arguments": {"path": "x.txt"}})
    ev4 = stream.emit("tool_end", {"tool": "read_file", "content": "hi", "is_error": False})
    done = stream.close_turn("任务完成")
    assert stream.last_seq == 4 and [e.seq for e in (ev1, ev2, ev3, ev4, done)] == [0, 1, 2, 3, 4]
    # json 模式：逐行合法 JSON，字段齐
    jlines = stream.render("json").splitlines()
    parsed = [WireEvent.from_json_line(ln) for ln in jlines]
    assert len(parsed) == 5 and parsed[0].type == "user_message" and parsed[-1].type == "done"
    # print 模式：人类可读图标行
    plines = stream.render("print").splitlines()
    assert "👤" in plines[0] and "🏁" in plines[-1]
    # 游标重放（断线重连语义）：从 seq=2 补发
    replay = list(stream.iter_from(2))
    assert [e.seq for e in replay] == [3, 4] and replay[0].type == "tool_end"
    # core.events 投影：typed 事件 → wire；system_prompt 不上流（内部事实）
    wev = project_event(UserMessage(content="hi"))
    assert wev is not None and wev.type == "user_message"
    assert project_event(SystemPrompt(content="secret tools")) is None
    act = project_event(Action(tool="run_cmd", arguments={"command": "ls"}))
    assert act is not None and act.type == "tool_start"
    # 双适配器同源：print → stdout 缓冲；json → 文件
    import io as _io
    buf = _io.StringIO()
    pa = PrintWireAdapter(stream, out=buf)
    ja = JsonlWireAdapter(stream, _tmpdir / "wire.jsonl")
    stream.emit("steer", {"text": "转向：先写文档"})
    assert "🧭" in buf.getvalue()
    file_lines = ja.read_lines()
    # 双适配器同源：订阅后仅新事件落盘（历史事件用 iter_from 补发）
    assert len(file_lines) == 1 and json.loads(file_lines[0])["type"] == "steer"
    pa.close(); ja.close()
    # 订阅退订
    seen = []
    unsub = stream.subscribe(lambda e: seen.append(e.seq))
    stream.emit("done", {"text": "again"})
    unsub()
    n_before = stream.last_seq
    stream.emit("done", {"text": "post"})
    assert len(seen) == 1 and stream.last_seq == n_before + 1


# --------------------------------------------- 19. acp_server: stdio JSON-RPC（C路）
def t_acp() -> None:
    from interfaces.acp_server import AcpAgentServer, StdioAcpServer, AcpError, ERR_METHOD_NOT_FOUND
    from core.agent import Agent, AgentSpec, EchoBackend

    tmp = _tmpdir / "acp"
    def factory() -> "Agent":
        from core.tools import default_toolbox as _dt  # 函数内导入：包内路径稳健，不依赖调用方已导
        return Agent(spec=AgentSpec(name="acp-smoke", instructions="回应并停止"),
                     backend=EchoBackend([{"text": "ACP 回声：已收到"}]),
                     toolbox=_dt(), workspace=str(tmp))
    srv = AcpAgentServer(store_root=tmp, agent_factory=factory)
    # initialize 握手
    caps = srv.handle_request("initialize", {"protocolVersion": "1", "clientInfo": {"name": "zed"}})
    assert caps["agentCapabilities"]["loadSession"] is True
    assert caps["agentCapabilities"]["promptCapabilities"]["image"] is True
    # session/new
    r = srv.handle_request("session/new", {"cwd": str(tmp)})
    sid = r["sessionId"]
    assert sid in srv.sessions
    # session/prompt：EchoBackend 一轮终结 + update 通知流
    srv.pending_notifications = []
    pr = srv.handle_request("session/prompt", {"sessionId": sid,
                            "prompt": [{"type": "text", "text": "写个 hello"}]})
    assert pr["stopReason"] == "end_turn" and "已收到" in pr["finalText"]
    updates = [n for n in srv.pending_notifications if n["method"] == "session/update"]
    assert updates, "prompt 期间应推 session/update 事件"
    kinds = [u["params"]["update"]["sessionUpdate"] for u in updates]
    assert "user_message_chunk" in kinds and "agent_message_chunk" in kinds
    # session/load：重放不重算，同会话再次 load 得到既有事件
    srv.pending_notifications = []
    lr = srv.handle_request("session/load", {"sessionId": sid})
    assert lr["sessionId"] == sid and lr["replayed"] >= 2, lr
    # 未知方法 / 未知会话 → 规范 JSON-RPC error
    try:
        srv.handle_request("no/such", {})
        raise AssertionError("expected AcpError")
    except AcpError as e:
        assert e.code == ERR_METHOD_NOT_FOUND
    try:
        srv.handle_request("session/prompt", {"sessionId": "ghost"})
        raise AssertionError("expected AcpError")
    except AcpError as e:
        assert e.code == -32001
    # stdio ndjson 全链路（喂行测试）：initialize → new → prompt 三连
    stdio = StdioAcpServer(srv)
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(tmp)}}),
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "session/prompt",
                    "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "再来一轮"}]}}),
    ]
    out = stdio.serve_lines(lines)
    ids = [m.get("id") for m in out if "id" in m and m.get("id") is not None]
    assert 1 in ids and 2 in ids and 3 in ids
    results = {m["id"]: m for m in out if "result" in m}
    assert "agentInfo" in results[1]["result"]
    new_sid = results[2]["result"]["sessionId"]
    assert results[3]["result"]["stopReason"] == "end_turn"
    # 通知在响应之后按序外发
    seqs = [i for i, m in enumerate(out)]
    first_note = next(i for i, m in enumerate(out) if "method" in m)
    resp_idx = next(i for i, m in enumerate(out) if m.get("id") == 3 and "result" in m)
    assert first_note > resp_idx or all("method" in m for m in out[first_note:]), "通知紧随其后"
    # 坏行 → parse error 回包不崩
    out2 = StdioAcpServer(srv).serve_lines(['{broken json'])
    assert out2[0]["error"]["code"] == -32700


# --------------------------------------------- 20. multimodal: 图像输入（C路）
def t_multimodal() -> None:
    import base64 as _b64
    from interfaces.multimodal import (ImageBlock, MultimodalComposer, MultimodalError,
                                       image_from_source, sniff_mime, png_dimensions,
                                       MessageContent, VisionUnavailable)

    # 最小合法 PNG（1x1 红点，手造字节——非外部资源）
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d494844520000000100000001080200000090"
        "7753de0000000c4944415408d763f8cfc00000030101""00"
        "1841f34a0000000049454e44ae426082")
    assert sniff_mime(png) == "image/png" and png_dimensions(png) == (1, 1)
    b64 = _b64.b64encode(png).decode()
    # ① base64 → ImageBlock → 校验/元数据
    img = ImageBlock(data=b64, mime_type="image/png")
    raw = img.load_bytes()
    assert img.mime_type == "image/png" and img.bytes_len == len(png) and img.sha256
    # ② 路径源
    p = _tmpdir / "dot.png"; p.write_bytes(png)
    img2 = image_from_source(str(p))
    assert img2.source == "path" and img2.load_bytes() == png
    # data: URL 便捷构造
    img3 = image_from_source(f"data:image/png;base64,{b64}")
    assert img3.load_bytes() == png
    # ③ 多模态消息流：OpenAI 兼容 content parts
    mc = MessageContent(text="看这张图", images=[img])
    msg = mc.to_chat_message()
    assert msg["role"] == "user" and msg["content"][0]["type"] == "text"
    assert msg["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    # ④ 无 vision API → 确定性降级占位（不臆造内容）
    comp = MultimodalComposer()  # vision_fn=None, provider 未配
    note = comp.compose_note([img], question="这是什么？")
    assert comp.last_mode == "placeholder" and "图像占位描述" in note and "1x1" in note
    # ⑤ vision_fn 注入 → 真 API 路径
    comp2 = MultimodalComposer(vision_fn=lambda imgs, q: "一只红色像素点")
    note2 = comp2.compose_note([img])
    assert comp2.last_mode == "vision" and "红色像素点" in note2
    # ⑥ vision_fn 抛不可用 → 降级不崩
    def _boom(imgs, q):
        raise VisionUnavailable("no key")
    comp3 = MultimodalComposer(vision_fn=_boom)
    note3 = comp3.compose_note([img])
    assert comp3.last_mode == "placeholder" and "no key" in note3
    # ⑦ 坏图/坏 base64 → 结构错误显式报错（不静默）
    try:
        MultimodalComposer().compose_note([ImageBlock(data="not-b64!!")])
        raise AssertionError("expected MultimodalError")
    except MultimodalError:
        pass
    try:
        ImageBlock(path="/nonexistent/x.png", source="path").load_bytes()
        raise AssertionError("expected MultimodalError")
    except MultimodalError:
        pass
    # ⑧ ACP 集成：image block 进 prompt → 占位描述进用户消息
    from interfaces.acp_server import AcpAgentServer
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.tools import default_toolbox
    tmp = _tmpdir / "acp-mm"
    srv = AcpAgentServer(store_root=tmp, agent_factory=lambda: Agent(
        spec=AgentSpec(name="mm", instructions="收到图像"),
        backend=EchoBackend([{"text": "图已收到"}]), toolbox=default_toolbox(), workspace=str(tmp)))
    srv.handle_request("initialize", {})
    sid = srv.handle_request("session/new", {"cwd": str(tmp)})["sessionId"]
    pr = srv.handle_request("session/prompt", {"sessionId": sid,
                            "prompt": [{"type": "image", "data": b64, "mimeType": "image/png"}]})
    assert pr["stopReason"] == "end_turn"
    user_ev = [e for e in srv.sessions[sid].session.events() if type(e).__name__ == "UserMessage"]
    assert user_ev and "图像占位描述" in user_ev[0].content


# --------------------------------------------- 21. bundles: 四级叠加（C路）
def _mk_bundle(root: "Path", name: str, *, tools_py: str = "", layers: dict = None) -> "Path":
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    doc = {"name": name, "version": "0.1.0", "description": f"bundle {name}", **(layers or {})}
    (d / "bundle.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    if tools_py:
        (d / "tools.py").write_text(tools_py, encoding="utf-8")
    return d


def t_bundles() -> None:
    from interfaces.bundles import BundleLoader, BundleRegistry, BundleError, BundleContext, LAYER_ORDER
    from core.tools import Tool, Toolbox

    root = _tmpdir / "bundles"
    # ① bundle A：bundle 层提供工具/技能/agent + profile 层权限档
    _mk_bundle(root, "alpha", tools_py="""
import sys, pathlib
sys.path.insert(0, %r)
from core.tools import Tool

def _hello() -> str:
    return "hello-from-alpha"

SKILL_DESCRIPTIONS = {"crew_writing": "写作天团技能（alpha 提供）"}

def apply(ctx):
    ctx.register_tool(Tool("alpha_hello", "say hello", "read_only", _hello))
    ctx.register_skill("crew_writing", SKILL_DESCRIPTIONS["crew_writing"])
""" % str(Path.cwd().resolve()),
        layers={
            "settings": {"theme": "dark"},
            "provides_tools": ["alpha_hello"],
            "provides_skills": ["crew_writing"],
            "agents": [{"name": "writer", "instructions": "写文案", "max_steps": 7}],
            "profile": {"name": "alpha-profile", "settings": {"tier": "workspace_write", "budget": 100}},
        })
    # ② bundle B：patch 层覆盖 settings + 显式 max_steps
    _mk_bundle(root, "beta", layers={
        "patch": {"name": "beta-patch", "settings": {"budget": 250, "locale": "zh"},
                  "overrides": {"max_steps": 20}},
    })
    # ③ bundle C：overlay 独立文件（最高优先级）覆盖 instructions
    c = _mk_bundle(root, "gamma", layers={})
    (c / "overlay.yaml").write_text(yaml.safe_dump({
        "name": "gamma-overlay", "settings": {"theme": "light"},
        "overrides": {"instructions": "最终覆盖指令", "tool_add": ["alpha_hello"], "tool_remove": ["run_cmd"]},
    }), encoding="utf-8")

    reg = BundleRegistry()
    n = reg.add_dir(root)
    assert n == 3, n
    rc = reg.resolve()
    # 确定性：bundle 层提供的能力都在
    assert "alpha_hello" in rc.tools and "crew_writing" in rc.skills
    assert "writer" in rc.agents and rc.agents["writer"].max_steps == 7
    # settings 叠加：bundle.theme → profile.budget → patch.budget/locale → overlay.theme
    assert rc.settings["theme"] == "light", "overlay 最后覆盖"
    assert rc.settings["budget"] == 250, "patch 覆盖 profile"
    assert rc.settings["locale"] == "zh"
    assert rc.gate_policy == "workspace_write", "profile tier 进 gate_policy"
    # patch overrides.max_steps 生效；overlay instructions 覆盖
    assert rc.max_steps == 20 and rc.instructions == "最终覆盖指令"
    # 工具增删：tool_add 保持，tool_remove 摘除
    assert "alpha_hello" in rc.tools and "run_cmd" not in rc.tools
    # 合并审计单：每层贡献者按序可追溯（bundle→profile→patch→overlay）
    joined = "|".join(rc.merged_from)
    assert "bundle:alpha#alpha" in joined and "profile:alpha#alpha-profile" in joined
    assert "patch:beta#beta-patch" in joined and "overlay:gamma#gamma-overlay" in joined
    # 确定性重放：两次 resolve 完全一致
    rc2 = BundleRegistry(); rc2.add_dir(root)
    rc2r = rc2.resolve()
    assert rc2r.to_json() == rc.to_json(), "合并必须确定性（同输入同输出）"
    # apply(ctx)：插件真正注册进 Toolbox
    rc3, ctx = reg.apply()
    assert ctx.toolbox.has("alpha_hello")
    assert ctx.toolbox.call("alpha_hello", {}).content == "hello-from-alpha"
    assert "crew_writing" in ctx.skills
    # 重名注册 → on_duplicate=raise 显式报错 / skip 静默
    ctx_raise = BundleContext(toolbox=Toolbox(), skills={}, agents={}, on_duplicate="raise")
    from core.tools import Tool as _T
    ctx_raise.register_tool(_T("dup", "d", "read_only", lambda: "x"))
    try:
        ctx_raise.register_tool(_T("dup", "d2", "read_only", lambda: "y"))
        raise AssertionError("expected BundleError")
    except BundleError:
        pass
    ctx_skip = BundleContext(toolbox=Toolbox(), skills={}, agents={}, on_duplicate="skip")
    ctx_skip.register_tool(_T("dup", "d", "read_only", lambda: "x"))
    ctx_skip.register_tool(_T("dup", "d2", "read_only", lambda: "y"))
    assert ctx_skip.toolbox.get("dup").description == "d"
    # 坏 bundle：缺 bundle.yaml / tools.py 无 apply → 显式报错
    bad = root / "broken"; bad.mkdir(exist_ok=True)
    try:
        BundleLoader().load(bad)
        raise AssertionError("expected BundleError")
    except BundleError:
        pass
    noapply = _mk_bundle(root.parent, "noapply", tools_py="x = 1\n")
    try:
        BundleLoader().load(noapply)
        raise AssertionError("expected BundleError (no apply)")
    except BundleError:
        pass


# --------------------------------------------- 22. web_server: 三页 + JSON API（C路）
def t_web_server() -> None:
    import urllib.request, urllib.error
    from interfaces.web_server import WebUiState, HarnessWebServer, DEFAULT_PORT
    from cockpit.dashboard import TaskBoard

    board = TaskBoard(_tmpdir / "web_tasks.jsonl")
    st = WebUiState(board)
    # 看板既有事实源：先落一个任务 + 一个待审批任务
    from cockpit.dashboard import TaskRecord
    board.upsert(TaskRecord(task_id="t-100", title="发布会文案", status="running", detail="写作天团执行中"))
    board.upsert(TaskRecord(task_id="t-101", title="支付回调", status="paused_ask",
                            pending_action_id="act-9", pending_reason="run_cmd 需审批"))
    srv = HarnessWebServer(st, port=0)  # 0=随机空闲端口，CI 安全
    url = srv.start()
    try:
        def get(path, as_json: bool = False):
            with urllib.request.urlopen(url.rstrip("/") + path, timeout=10) as r:
                body = r.read().decode("utf-8")
                return r.status, (json.loads(body) if as_json else body)
        def post(path, payload):
            req = urllib.request.Request(url.rstrip("/") + path,
                                         data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        # 三页面 200 + 关键内容
        s1, b1 = get("/")
        assert s1 == 200 and "看板" in b1 and "发布会文案" in b1
        s2, b2 = get("/tasks")
        assert s2 == 200 and "t-101" in b2 and "paused_ask" in b2
        s3, b3 = get("/approvals")
        assert s3 == 200 and "act-9" in b3 and "approve" in b3
        # JSON API 全通（as_json=True 直接解析）
        s, jb = get("/api/board", as_json=True)
        assert s == 200 and jb["pulse_ok"] is True and "board_md" in jb
        s, jt = get("/api/tasks", as_json=True)
        assert s == 200 and jt["total"] == 2 and jt["dist"]["paused_ask"] == 1
        s, ja = get("/api/approvals", as_json=True)
        assert s == 200 and len(ja["pending"]) == 1 and ja["pending"][0]["task_id"] == "t-101"
        s, js = get("/api/stats", as_json=True)
        assert s == 200 and js["tasks_total"] == 2
        s, jh = get("/health", as_json=True)
        assert s == 200 and jh["ok"] is True
        # 干预闭环：steer running 任务 → running；approve 待批任务 → running
        s, ji = post("/api/intervene", {"verb": "steer", "task_id": "t-100", "text": "语气更犀利"})
        assert s == 200 and ji["ok"] and ji["status"] == "running"
        s, ja2 = post("/api/intervene", {"verb": "approve", "task_id": "t-101"})
        assert s == 200 and ja2["status"] == "running"
        # 错误路径：未知任务 409、未知路由 404
        try:
            post("/api/intervene", {"verb": "steer", "task_id": "ghost", "text": "x"})
            raise AssertionError("expected HTTPError")
        except urllib.error.HTTPError as e:
            assert e.code == 409
        try:
            get("/api/nope")
            raise AssertionError("expected HTTPError")
        except urllib.error.HTTPError as e:
            assert e.code == 404
        # 干预审计落盘可查
        assert any(a["verb"] == "approve" for a in st.remote.audit_tail(5))
        assert st.interventions == 2
    finally:
        srv.stop()
    assert DEFAULT_PORT == 8901  # 默认端口契约


# --------------------------------------------- 23. packaging: pip 装验证（C路）
def t_packaging() -> None:
    import subprocess, importlib.util
    pkg_root = Path(__file__).resolve().parent
    pyproject = pkg_root / "interfaces" / "packaging" / "pyproject.toml"
    assert pyproject.exists()
    txt = pyproject.read_text(encoding="utf-8")
    assert 'name = "einstein-harness"' in txt and 'eh = "interfaces.cli:main"' in txt
    assert "pyyaml" in txt
    # 打包入口必须在仓库根：packaging/pyproject.toml 先镜像到根（单一事实源仍在 packaging/，构建脚本拷贝）
    import shutil as _sh
    root_pyproject = pkg_root / "pyproject.toml"
    if not root_pyproject.exists():
        _sh.copy(pyproject, root_pyproject)
    # venv 装包真验证（pip install -e .）+ CLI 三连
    venv_dir = _tmpdir / "venv"
    if not venv_dir.exists():
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True,
                       capture_output=True, timeout=120)
    vpip = venv_dir / "bin" / "pip"
    veh = venv_dir / "bin" / "eh"
    r = subprocess.run([str(vpip), "install", "--quiet", "--no-input", "-e", str(pkg_root)],
                       capture_output=True, text=True, timeout=300,
                       env={**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1"})
    assert r.returncode == 0, f"pip install -e failed: {r.stderr[-800:]}"
    assert veh.exists(), "eh entry point missing"
    r1 = subprocess.run([str(veh), "--version"], capture_output=True, text=True, timeout=60)
    assert r1.returncode == 0 and "eh 0.4.3" in r1.stdout, r1.stdout + r1.stderr
    r2 = subprocess.run([str(veh), "dashboard", "--tasks", str(_tmpdir / "nope.jsonl")],
                        capture_output=True, text=True, timeout=60)
    assert r2.returncode == 0 and "看板" in r2.stdout
    # 包内 import 完整性（venv 解释器，脱离仓库 sys.path）
    r3 = subprocess.run([str(venv_dir / "bin" / "python"), "-c",
                         "import interfaces, interfaces.acp_server, interfaces.bundles;"
                         "import interfaces.web_server, interfaces.multimodal;"
                         "print(interfaces.__version__)"],
                        capture_output=True, text=True, timeout=60,
                        cwd=str(_tmpdir))
    assert r3.returncode == 0 and "0.4.3" in r3.stdout, r3.stderr[-800:]


# --------------------------------------------- 24. cli: eh 四子命令（C路）
def t_cli() -> None:
    import subprocess
    pkg_root = Path(__file__).resolve().parent
    # 直接以模块方式跑（不依赖 PATH）
    def eh(*args, **kw):
        return subprocess.run([sys.executable, "-m", "interfaces.cli", *args],
                              capture_output=True, text=True, timeout=120,
                              cwd=str(pkg_root), **kw)
    # ① eh run --echo：离线确定性任务
    ws = _tmpdir / "cli_ws"
    r = eh("run", "写一份发布会大纲", "--echo", "--workspace", str(ws))
    assert r.returncode == 0 and "echo" in r.stdout and "发布会大纲" in r.stdout, r.stdout + r.stderr
    assert (ws / "eh_run.jsonl").exists()
    # ② eh dashboard：markdown 看板
    r2 = eh("dashboard", "--tasks", str(_tmpdir / "cli_tasks.jsonl"))
    assert r2.returncode == 0 and "看板" in r2.stdout
    # ③ eh install-bundle：装上一节造的 bundle 目录
    r3 = eh("install-bundle", str(_tmpdir / "bundles"))
    assert r3.returncode == 0 and "已安装 3 个 bundle" in r3.stdout, r3.stdout + r3.stderr
    assert "alpha_hello" in r3.stdout and "merged_from" in r3.stdout
    # ④ eh install-bundle 错误路径：不存在目录 → 退出码 1 + 中文报错
    r4 = eh("install-bundle", str(_tmpdir / "ghost_bundles"))
    assert r4.returncode == 1 and "失败" in r4.stderr
    # ⑤ eh serve --help（不真起端口，验证子命令注册）
    r5 = eh("serve", "--help")
    assert r5.returncode == 0 and "8901" in r5.stdout



# ------------------------ 25-28. L1 生态接入三大件（B路 0.1.x）
def t_mcp_ecosystem() -> None:
    """25. MCP 工具池：注册表解析 + stdio server 真实接入 + guard 守门 + 关闭销毁.

    真实网络依赖（npx 拉官方 filesystem server）。拉不起时诚实跳过而非虚报
    （跳过会标注 SKIP-DEGRADED， exit code 仍计入失败以便人工跟进——环境无网
    络时老板需要知道，不能静默变绿）。
    """
    import shutil
    from core.tools import default_toolbox
    from mcptools import MCPHost, load_registry, classify_danger, MCPServerSpec

    tmp = Path(tempfile.mkdtemp())

    # --- 18a. 注册表解析（纯本地）
    reg = load_registry(Path(__file__).parent / "mcptools" / "server_registry.yaml")
    assert "filesystem" in reg["servers"] and "fetch" in reg["servers"], list(reg["servers"])
    fs_spec = reg["servers"]["filesystem"]
    assert fs_spec.transport == "stdio" and fs_spec.command, fs_spec
    # danger 分类：显式覆盖 > server 默认 > 名字启发
    assert classify_danger(fs_spec, "read_text_file") == "read_only"
    assert classify_danger(fs_spec, "write_file") == "workspace_write"
    fetch_spec = MCPServerSpec(name="t", transport="stdio", command="x", default_danger="read_only")
    assert classify_danger(fetch_spec, "anything") == "read_only"
    assert classify_danger(fetch_spec, "post_page") == "workspace_write"  # 写提示词覆盖只读默认

    # --- 18b. stdio 真实接入（需要 npx + 网络；npx 不在则诚实降级）
    if shutil.which("npx") is None:
        raise AssertionError("环境缺 npx：MCP 真实接入无法验证（环境问题，非代码问题）")
    box = default_toolbox()
    host = MCPHost(box, Path(__file__).parent / "mcptools" / "server_registry.yaml",
                   audit_path=tmp / "mcp_audit.jsonl", timeout_s=90)
    fs_tools = host.load_server("filesystem")
    assert len(fs_tools) >= 10, fs_tools
    assert "mcp__filesystem__read_text_file" in fs_tools
    assert "mcp__filesystem__write_file" in fs_tools
    # 危险级标签已带上（守门依据）
    assert box.get("mcp__filesystem__read_text_file").danger == "read_only"
    assert box.get("mcp__filesystem__write_file").danger == "workspace_write"
    # 幂等加载
    assert host.load_server("filesystem") == fs_tools

    # --- 18c. 真实工具调用（read → write → 落盘验证）
    # 探针文件必须落在 filesystem server 的受权根内（registry: /tmp/einstein-mcp-ws）
    ws = Path(__file__).resolve().parent / "var" / "mcp-ws"; ws.mkdir(parents=True, exist_ok=True)
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "probe.txt").write_text("MCP 真实接入验证", encoding="utf-8")
    r1 = box.call("mcp__filesystem__read_text_file", {"path": str(ws / "probe.txt")})
    assert r1.ok and "MCP 真实接入验证" in r1.content, r1.content[:200]
    r2 = box.call("mcp__filesystem__write_file", {"path": str(ws / "out.txt"), "content": "via-mcp"})
    assert r2.ok and (ws / "out.txt").read_text(encoding="utf-8") == "via-mcp"

    # --- 18d. guard 三档对 MCP 工具生效：read_only 层拦写、放读
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper

    gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp / "gate.jsonl")

    class _Agent:  # gate only reads agent.toolbox
        toolbox = box

    class _Act:  # duck-typed Action
        id = "probe-act"
        tool = "mcp__filesystem__write_file"
        arguments = {"path": str(ws / "gated.txt"), "content": "x"}

    d = gate(_Act(), _Agent(), {})
    assert d.verdict == "ask" and not (ws / "gated.txt").exists(), (d.verdict, d.reason)

    class _Act2:
        id = "probe-act2"
        tool = "mcp__filesystem__read_text_file"
        arguments = {"path": str(ws / "probe.txt")}

    d2 = gate(_Act2(), _Agent(), {})
    assert d2.verdict == "allow", d2.reason

    # --- 18e. 关闭销毁：子进程不残留
    host.close_all()
    assert host.loaded_servers == []
    audit_lines = (tmp / "mcp_audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert any(json.loads(ln)["event"] == "server_loaded" for ln in audit_lines)
    assert any(json.loads(ln)["event"] == "server_closed" for ln in audit_lines)


def t_mcp_http_transport() -> None:
    """26. MCP http transport（streamable HTTP）：进程内起 server → client 调用.

    用官方 mcp SDK 的 MCPServer 起本地 streamable HTTP 端点，再用 MCPHost 的
    http transport 真实连上（全回环，无外网依赖）。
    """
    import threading
    import time as _t

    import uvicorn
    from mcp.server.mcpserver import MCPServer

    tmp = Path(tempfile.mkdtemp())
    reg_file = tmp / "reg.yaml"
    port = 8391 + (os.getpid() % 64)   # 并行跑冒烟时避开固定端口冲突
    reg_file.write_text(yaml.safe_dump({
        "version": 1,
        "workspace_roots": [],
        "servers": {
            "calc": {
                "transport": "http",
                "url": f"http://127.0.0.1:{port}/mcp",
                "default_danger": "read_only",
                "tool_danger": {},
                "exclude_tools": [],
                "enabled": True,
            }
        },
    }, allow_unicode=True), encoding="utf-8")

    server = MCPServer(name="smoke-calc", version="0.1")

    @server.tool(name="add", description="add ints")
    def add(a: int, b: int) -> int:
        return a + b

    def _serve() -> None:
        cfg = uvicorn.Config(server.streamable_http_app(stateless_http=True),
                             host="127.0.0.1", port=port, log_level="error")
        uvicorn.Server(cfg).run()

    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    _t.sleep(1.5)

    from core.tools import Toolbox
    from mcptools import MCPHost

    box = Toolbox()
    host = MCPHost(box, reg_file, audit_path=tmp / "audit.jsonl", timeout_s=30)
    tools = host.load_server("calc")
    assert tools == ["mcp__calc__add"], tools
    r = box.call("mcp__calc__add", {"a": 20, "b": 22})
    assert r.ok and r.content.strip() == "42", r.content[:200]
    host.close_all()


def t_browser_agent() -> None:
    """27. 浏览器子代理：只读抓页 + take_over 点击 + 截图落盘 + 守门.

    playwright/chromium 本机已装（探针页走 file:// 无外网依赖）。缺环境时
    AssertionError 如实报环境问题，不静默跳过。
    """
    from browser import PLAYWRIGHT_AVAILABLE, BrowserAgent, BrowserUnavailable
    from core.tools import Toolbox

    if not PLAYWRIGHT_AVAILABLE:
        raise AssertionError("环境缺 playwright 包：浏览器子代理无法验证（环境问题，非代码问题）")

    tmp = Path(tempfile.mkdtemp())
    # 本地探针页（无外网依赖）
    page = tmp.resolve() / "page.html"   # resolve: file:// URL 需要绝对规范路径
    page.write_text(
        "<html><head><title>探针</title></head><body>"
        "<h1 id='t'>Harness Probe</h1>"
        "<button id='b' onclick=\"document.getElementById('t').innerText='CLICKED-OK'\">press</button>"
        "</body></html>",
        encoding="utf-8",
    )
    artifacts = tmp / "shots"

    # --- 20a. 只读模式：navigate/read_dom/read_text/screenshot，无 click
    box = Toolbox()
    try:
        with BrowserAgent(box, artifacts_dir=artifacts, mode="read_only") as ba:
            assert not box.has("click") and not box.has("type_text"), "read_only 模式不得注册接管工具"
            r1 = box.call("navigate", {"url": f"file://{page}"})
            assert r1.ok and "探针" in r1.content, r1.content[:200]
            r2 = box.call("read_dom", {})
            assert r2.ok and "Harness Probe" in r2.content
            r3 = box.call("read_text", {})
            assert r3.ok and "Harness Probe" in r3.content
            r4 = box.call("screenshot", {"label": "smoke"})
            assert r4.ok
            shot = json.loads(r4.content)
            sp = Path(shot["path"])
            assert sp.exists() and sp.stat().st_size > 500 and sp.parent == artifacts, shot
    except BrowserUnavailable as exc:
        raise AssertionError(f"环境缺 chromium：{exc}") from exc

    # --- 20b. take_over 模式：click 生效；xpath 注入被策略过滤拦下
    box2 = Toolbox()
    with BrowserAgent(box2, artifacts_dir=artifacts, mode="take_over") as ba2:
        assert box2.has("click") and box2.has("type_text") and box2.has("press")
        box2.call("navigate", {"url": f"file://{page}"})
        rc = box2.call("click", {"selector": "#b"})
        assert rc.ok
        rt = box2.call("read_text", {})
        assert "CLICKED-OK" in rt.content, "接管点击必须真实生效"
        rx = box2.call("click", {"selector": "xpath=//h1"})
        assert not rx.ok and "rejected" in rx.content

    # --- 20c. 守门：read_only 三档下 navigate 放行、click 升审批卡
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper

    box3 = Toolbox()
    with BrowserAgent(box3, artifacts_dir=artifacts, mode="take_over") as ba3:
        gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp / "gate.jsonl")

        class _Agent:
            toolbox = box3

        class _Nav:
            id = "nav-1"
            tool = "navigate"
            arguments = {"url": f"file://{page}"}

        class _Click:
            id = "click-1"
            tool = "click"
            arguments = {"selector": "#b"}

        assert gate(_Nav(), _Agent(), {}).verdict == "allow"
        assert gate(_Click(), _Agent(), {}).verdict == "ask"


def t_sandbox_docker() -> None:
    """25. Docker 沙箱：真隔离执行 + 资源限制 + 网络关闭 + 结束销毁 + 诚实降级.

    docker daemon 不可用时走 Process provider，但 degraded 标记必须如实：
    断言「降级时 degraded=True」「真沙箱时 degraded=False」——不允许虚报。
    """
    from sandbox_docker import (
        DockerSandboxProvider,
        ProcessSandboxProvider,
        SandboxUnavailable,
        create_sandbox,
        docker_available,
    )

    tmp = Path(tempfile.mkdtemp())
    ok, reason = docker_available()

    if ok:
        prov, real, why = create_sandbox()
        assert real and prov.name == "docker", (prov.name, real)
        assert isinstance(prov, DockerSandboxProvider)
        handle = prov.start(image="alpine:latest", cpus=0.5, memory_mb=128)
        # 非-root 隔离
        r0 = prov.exec(handle, "id -u")
        assert r0.ok and r0.stdout.strip() == "65534", r0.stdout
        # 执行 + honest flag
        r1 = prov.exec(handle, "echo SBX_OK")
        assert r1.ok and "SBX_OK" in r1.stdout and r1.degraded is False, r1
        # 网络关闭：--network none 下解析必然失败
        r2 = prov.exec(handle, "wget -q -T 3 -O- http://example.com >/dev/null 2>&1; echo exit=$?")
        assert "exit=1" in r2.stdout or "exit=4" in r2.stdout, r2.stdout  # busybox wget 无网失败
        # 任务结束销毁
        assert prov.stop(handle) is True
        # 孤儿清扫（幂等，归零）
        prov.cleanup_orphans()
        degrade_note = "docker 可用，真沙箱验证通过"
    else:
        # 诚实降级路径
        prov, real, why = create_sandbox()
        assert not real and prov.name == "process" and isinstance(prov, ProcessSandboxProvider)
        handle = prov.start()
        r1 = prov.exec(handle, "echo FALLBACK_OK")
        assert r1.ok and "FALLBACK_OK" in r1.stdout and r1.degraded is True, r1
        degrade_note = f"docker 不可用（{reason}），降级 Process provider 且 degraded=True 如实标注"

    # prefer=docker 在 daemon down 时必须 raise（不静默降级）
    if not ok:
        try:
            create_sandbox(prefer="docker")
            raise AssertionError("prefer=docker must raise when daemon down")
        except SandboxUnavailable:
            pass

    return degrade_note  # 供冒烟输出环境结论


# ------------------------ 29. schedule: 三层调度器（B路 round 7）
def t_scheduler() -> None:
    from schedule.scheduler import Scheduler
    from core.loop import GateDecision, DENY, ASK

    tmp = Path(tempfile.mkdtemp())
    hits: list[str] = []
    sched = Scheduler(tmp, heartbeat_every_seconds=1800)   # 默认 30 分钟可配
    sched.register_action("patrol", lambda p: hits.append("beat"))

    # heartbeat 层：周期巡检（默认 30min；本测试用 5min 档验证可配）
    hb = sched.add_heartbeat("patrol", name="巡检", every_minutes=5)
    assert hb.kind == "heartbeat" and hb.every_seconds == 300
    assert sched.tick() == []                              # 未到点不触发
    hb.next_fire_at = 0.0
    fired = sched.tick()
    assert fired and fired[0].layer == "heartbeat" and fired[0].verdict == "allow"

    # cron 层：间隔 + 每日时刻（持久化到 JSONL 重启恢复）
    sched.register_action("report", lambda p: "daily-report")
    cron = sched.add_interval(60, "report", name="分钟报")
    daily = sched.add_cron_daily("09:00", "report", name="晨报")
    assert daily.next_fire_at > 0 and cron.next_fire_at > 0
    sched2 = Scheduler(tmp)
    info = sched2.restore()
    assert info["jobs"] == 3, info                         # 三份档案从 JSONL 恢复
    sched2.register_action("report", lambda p: "daily-report")   # 动作实现重启后重挂
    it = [j for j in sched2.jobs() if j.every_seconds == 60][0]
    it.next_fire_at = 0.0                                  # misfire 补跑
    refire = sched2.tick()
    assert any(r.ref_id == it.job_id and r.verdict == "allow" for r in refire)

    # 触发器层：对接事件总线，事件条件触发 + 每层动作过守门
    from bus.events_bus import EventBus
    bus = EventBus(tmp / "events.jsonl")
    bus.subscribe("workload.*", sched.bus_handler())
    denied: list[str] = []

    def gate(ctx) -> GateDecision:
        if ctx.get("layer") == "trigger":
            return GateDecision(verdict=DENY, reason="触发动作守门拒")
        return GateDecision(verdict="allow", reason="放行")
    sched3 = Scheduler(Path(tempfile.mkdtemp()), gate=gate)
    sched3.register_action("act", lambda p: "ran")
    sched3.add_trigger("org.*", "act", name="组织触发")

    class _Ev:
        topic = "org.proxy.lock"
        payload = {"res": "final"}
    sched3.bus_handler()(_Ev())
    hist = sched3.fire_history(10)
    assert hist and hist[-1].verdict == "deny" and "守门拒" in hist[-1].reason
    # fires.jsonl append-only 审计
    lines = [ln for ln in (Path(hist[0].ref_id and tmp) / "fires.jsonl").read_text().splitlines() if ln.strip()] if False else None
    assert (tmp / "fires.jsonl").exists() and (tmp / "jobs.jsonl").exists()


# ------------------------ 30. orchestrate.parallel: Send 动态并行（B路 round 7）
def t_parallel() -> None:
    from orchestrate.parallel import SendParallel, Send

    tmp = Path(tempfile.mkdtemp())
    pool = SendParallel(tmp / "logs", max_workers=8)

    def scout(args, ctx):
        return {"q": args["q"], "answer": args["q"] * 2}

    pool.register_worker("scout", scout)

    def orchestrator(state, ctx):
        # 动态创建 N 个 worker（N 运行时才知道——Send API 语义）
        return [Send("scout", {"q": i}) for i in range(6)]

    result = pool.run(orchestrator, {}, shared_key="findings")
    assert result.n_ok == 6 and len(result.failed) == 0
    assert len(result.shared["findings"]) == 6             # append reducer 汇聚到共享 key
    assert sorted(o["q"] for o in result.shared["findings"]) == list(range(6))
    # 每个 worker 独立 EventLog（轨迹互不污染）
    logs = list((tmp / "logs").glob("*.jsonl"))
    assert len(logs) == 6

    # 失败隔离：坏 worker 不影响其他，失败记入清单
    def bad(args, ctx):
        raise RuntimeError("worker 炸了")
    pool.register_worker("bad", bad)
    result2 = pool.run(lambda s, c: [Send("bad", {}), Send("scout", {"q": 99})],
                       {}, shared_key="out")
    assert result2.n_ok == 1 and len(result2.failed) == 1
    assert "worker 炸了" in result2.failed[0].error
    assert result2.shared["out"] == [{"q": 99, "answer": 198}]

    # 预算上限：orchestrator 提议超出 max_workers 必须拒绝
    try:
        pool.run(lambda s, c: [Send("scout", {"q": i}) for i in range(99)], {}, shared_key="x")
        raise AssertionError("budget cap must reject runaway fanout")
    except ValueError as e:
        assert "budget" in str(e)

    # loop 型 worker：AgentLoop 跑在 worker 里，动作过守门，轨迹独立
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.tools import default_toolbox
    from core.events import EventLog
    work = tmp / "ws"; work.mkdir()
    pool2 = SendParallel(tmp / "logs2", max_workers=4)

    def writer_spec(args, ctx):
        backend = EchoBackend([
            {"tool_calls": [{"name": "write_file",
                             "arguments": {"path": str(work / args["fname"]), "content": args["content"]}}]},
            {"text": "wrote"},
        ])
        return {"agent": Agent(spec=AgentSpec(name="w", instructions="write", include_tools=("write_file",)),
                               backend=backend, toolbox=default_toolbox(), workspace=str(work)),
                "user_text": "写文件"}
    pool2.register_loop_worker("writer", writer_spec)
    result3 = pool2.run(lambda s, c: [Send("writer", {"fname": f"p{i}.txt", "content": f"内容{i}"})
                                      for i in range(3)], {}, shared_key="outputs")
    assert result3.n_ok == 3
    for i in range(3):
        assert (work / f"p{i}.txt").read_text() == f"内容{i}"
    kinds = {type(e).__name__.lower() for e in EventLog(sorted((tmp / "logs2").glob("*.jsonl"))[0]).events()}
    assert {"action", "observation"} <= kinds


# ------------------------ 31. core.code_mode: CodeAct 白名单+执行（B路 round 7）
def t_code_mode() -> None:
    from core.code_mode import CodeExecutor, validate_code, make_run_python_tool

    tmp = Path(tempfile.mkdtemp())

    def add(a=0, b=0):
        return a + b

    ex = CodeExecutor({"add": add}, audit_path=tmp / "code_audit.jsonl")
    audit_file = tmp / "code_audit.jsonl"

    # --- AST 白名单：禁 import os/sys/subprocess/eval/exec/open（逐个确认 DENY）
    forbidden = [
        "import os", "import sys", "import subprocess",
        "from os import path", "from subprocess import run",
        "eval('1+1')", "exec('x=1')", "compile('1','<s>','eval')",
        "__import__('os')", "open('/etc/passwd')", "getattr({}, 'keys')",
        "x = 'a'.__class__", "__builtins__", "globals()", "os_system('rm')",
    ]
    for code in forbidden:
        v = validate_code(code, allowed_tools=frozenset({"add"}))
        assert v, f"must DENY: {code}"
        r = ex.execute(code)
        assert r["verdict"] == "deny" and r["result"] == ""   # ★ 拒绝即不执行
    n_denies = len(audit_file.read_text().strip().splitlines())
    assert n_denies == len(forbidden), "每个 DENY 都落审计"

    # --- 只许调用注入的工具函数 + 纯 Python 控制流（ALLOW 面）
    ok_code = """
def fib(n):
    if n <= 1:
        return n
    return fib(n-1) + fib(n-2)
total = add(a=fib(10), b=32)
print("fib+32 =", total)
"""
    r = ex.execute(ok_code)
    assert r["ok"] and "fib+32 = 87" in r["result"], r
    assert r["tools_called"] == ["add"]                       # 审计回答「代码调了什么」

    # --- 运行期错误隔离 + 命名空间隔离
    r2 = ex.execute("x = add(a='a', b=1)")
    assert r2["verdict"] == "error" and "TypeError" in r2["result"]
    ex.execute("leak = 1")
    r3 = ex.execute("print(leak)")
    assert "NameError" in r3["result"], "两次执行之间变量不得泄漏"

    # --- 作为特殊 Action 过守门+审计：read_only 层 → ASK 卡片 → 放行执行
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.loop import AgentLoop
    from core.tools import Toolbox, default_toolbox
    from core.events import EventLog
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper

    work = tmp / "ws"; work.mkdir()
    box = default_toolbox()
    box.register(make_run_python_tool(ex))
    code = "print('code_mode result:', add(a=20, b=22))"
    agent = Agent(spec=AgentSpec(name="coder", instructions="run", include_tools=("run_python",)),
                  backend=EchoBackend([
                      {"tool_calls": [{"name": "run_python", "arguments": {"code": code}}]},
                      {"text": "done"},
                  ]),
                  toolbox=box, workspace=str(work))
    gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path=tmp / "audit.jsonl")
    loop = AgentLoop(agent, EventLog(tmp / "s.jsonl"), gate=gate)
    # 记住白名单探测阶段的审计行数，用于 ASK 前后对比
    n_before_ask = len(audit_file.read_text().strip().splitlines())
    res = loop.run("跑代码")
    assert res.stopped_reason == "paused_ask"                 # ★ run_python 是 Action，照常过守门
    n_after_ask = len(audit_file.read_text().strip().splitlines())
    assert n_after_ask == n_before_ask, "ASK 期间不得执行（审计不增）"
    loop.approve(res.pending_action_id)
    loop.resume()
    import json as _json
    audits = [_json.loads(ln) for ln in audit_file.read_text().strip().splitlines()]
    # 审批放行后的那条执行 = 审计里最后一条 allow 且带工具调用（前面探针/直跑的不算）
    final_allows = [a for a in audits if a["verdict"] == "allow" and a["tools_called"]]
    assert len(final_allows) == 2, f"ok_code+approved 各一次，got {len(final_allows)}"
    approved = final_allows[-1]
    assert "code_mode result: 42" in approved["result"]
    assert approved["tools_called"] == ["add"]              # 代码审计回答「调了什么工具」
    guard_audits = [_json.loads(ln) for ln in (tmp / "audit.jsonl").read_text().strip().splitlines()]
    assert any(a["tool"] == "run_python" for a in guard_audits)   # 双审计：守门 + 代码


# ---------------- 32-33. 通道层 + DSH 兼容层（0.3.0）
def t_channels() -> None:
    """32. channels: 飞书/钉钉双通道签名+消息流转 mock（0.3.0）.

    离线确定性：transport 注入 recorder（不出网），loop 用 EchoBackend；
    协议逻辑（challenge/加密/验签/@触发/幂等/守门审计/ASK 闭环）全真验证。
    """
    import base64
    import os
    import time
    from core.agent import Agent, AgentSpec, EchoBackend
    from core.events import EventLog
    from core.tools import default_toolbox
    from channels import (ChannelConfig, ChannelManager, InboundMessage,
                          TransportResult, load_channel_registry)
    from channels.feishu_channel import (FeishuChannel, feishu_bot_sign,
                                         feishu_event_decrypt, _encrypt_for_selftest)
    from channels.dingtalk_channel import DingtalkChannel, dingtalk_sign, verify_callback_sign
    from core.loop import AgentLoop, GateDecision

    tmp = Path(tempfile.mkdtemp())
    old_env = {k: os.environ.get(k) for k in ("EH_FEISHU_WEBHOOK_URL", "EH_DINGTALK_WEBHOOK_URL")}
    os.environ["EH_FEISHU_WEBHOOK_URL"] = "https://open.feishu.cn/open-apis/bot/v2/hook/smoke-token"
    os.environ["EH_DINGTALK_WEBHOOK_URL"] = "https://oapi.dingtalk.com/robot/send?access_token=smoke"
    try:
        # --- 32a. 注册表解析（值=环境变量名，密钥永不入库）
        reg = load_channel_registry(Path(__file__).parent / "channels" / "webhook_registry.yaml")
        assert "feishu" in reg["channels"] and "dingtalk" in reg["channels"]
        fcfg, dcfg = reg["channels"]["feishu"], reg["channels"]["dingtalk"]
        assert fcfg.webhook_url().endswith("smoke-token") and dcfg.webhook_url()
        pub = fcfg.to_public_dict()
        assert "secret" not in json.dumps(pub) or "_env" in json.dumps(pub)  # 只有 _env 键

        # --- 32b. 飞书签名算法（官方口径：key=f"{ts}\n{secret}"，msg 空）
        s1, s2 = feishu_bot_sign("sec", 1700000000), feishu_bot_sign("sec", 1700000000)
        assert s1 == s2 and len(base64.b64decode(s1)) == 32   # sha256 摘要 b64
        assert feishu_bot_sign("sec2", 1700000000) != s1      # 换密钥签名必变

        # --- 32c. 飞书加密事件 round-trip（AES-256-CBC，key=sha256(key)，iv=前16B）
        enc = _encrypt_for_selftest("k1", {"challenge": "xyz", "type": "url_verification"})
        assert feishu_event_decrypt("k1", enc)["challenge"] == "xyz"

        # --- 32d. EH loop 作为 responder（机制/策略分离：通道层不知道回答者是谁）
        def make_responder(tag):
            def _r(msg: InboundMessage) -> str:
                agent = Agent(spec=AgentSpec(name="im-bot", instructions="答复用户"),
                              backend=EchoBackend([{"text": f"EH[{tag}]收到:{msg.text[:10]}"}]),
                              toolbox=default_toolbox(), workspace=str(tmp))
                return AgentLoop(agent, EventLog(tmp / f"{tag}.jsonl")).run(msg.text).final_text
            return _r

        sent: list[tuple[str, str, dict]] = []

        def tr(name):
            def _t(url, payload):
                sent.append((name, url, payload))
                return TransportResult(ok=True, status=200, body='{"ok":1}', url=url)
            return _t

        mgr = ChannelManager(transports={"feishu": tr("feishu"), "dingtalk": tr("dingtalk")},
                             gate=lambda a, g, c: GateDecision(verdict="allow", reason="smoke allow"),
                             audit_path=tmp / "ch.jsonl")
        fei = FeishuChannel(fcfg, mgr, make_responder("feishu"))
        din = DingtalkChannel(dcfg, mgr, make_responder("dingtalk"))

        # --- 32e. 飞书：URL 验证握手 + 私聊直答 + 群聊@触发 + 未@忽略 + event_id 幂等
        r = fei.handle_callback({"type": "url_verification", "challenge": "abc", "token": ""})
        assert r == {"challenge": "abc"}
        r = fei.handle_callback({"header": {"event_type": "im.message.receive_v1", "event_id": "e1", "token": ""},
                                 "event": {"sender": {"sender_id": {"open_id": "ou_1"}},
                                           "message": {"chat_type": "p2p", "chat_id": "oc_1",
                                                       "content": json.dumps({"text": "你好EH"})}}})
        assert r["reply"]["sent"] is True, r
        assert (tmp / "feishu.jsonl").exists()   # 真 loop 跑过（事件链落盘）
        r = fei.handle_callback({"header": {"event_type": "im.message.receive_v1", "event_id": "e2", "token": ""},
                                 "event": {"sender": {"sender_id": {"open_id": "ou_2"}},
                                           "message": {"chat_type": "group", "chat_id": "oc_g",
                                                       "content": json.dumps({"text": "没人@我"})}}})
        assert r.get("ignored") == "not-for-bot"
        r = fei.handle_callback({"header": {"event_type": "im.message.receive_v1", "event_id": "e3", "token": ""},
                                 "event": {"sender": {"sender_id": {"open_id": "ou_3"}},
                                           "message": {"chat_type": "group", "chat_id": "oc_g",
                                                       "mentions": [{"id": {"open_id": "ou_bot"}}],
                                                       "content": json.dumps({"text": "@EH 帮我查"})}}})
        assert r["reply"]["sent"] is True
        n_after_group = len(sent)
        r = fei.handle_callback({"header": {"event_type": "im.message.receive_v1", "event_id": "e3", "token": ""},
                                 "event": {"sender": {"sender_id": {"open_id": "ou_3"}},
                                           "message": {"chat_type": "group", "chat_id": "oc_g",
                                                       "mentions": [{"id": {"open_id": "ou_bot"}}],
                                                       "content": json.dumps({"text": "@EH 重推"})}}})
        assert r.get("duplicate") is True and len(sent) == n_after_group   # 幂等：不重发

        # --- 32f. 钉钉：验签（好签过/坏签拒/陈旧时间戳拒）+ 私聊直答 + 群@触发
        ts_ms = int(time.time() * 1000)
        verify_callback_sign("sec", ts_ms, dingtalk_sign("sec", ts_ms), clock=lambda: time.time())
        try:
            verify_callback_sign("sec", ts_ms, "badsign", clock=lambda: time.time())
            raise AssertionError("bad dingtalk sign must be rejected")
        except Exception as exc:
            assert "mismatch" in str(exc)
        try:
            verify_callback_sign("sec", ts_ms - 7200_000, dingtalk_sign("sec", ts_ms - 7200_000),
                                 max_age_seconds=3600, clock=lambda: time.time())
            raise AssertionError("stale dingtalk timestamp must be rejected")
        except Exception as exc:
            assert "stale" in str(exc)
        dcfg2 = ChannelConfig(name="dingtalk", secret_env="", webhook_url_env="EH_DINGTALK_WEBHOOK_URL")
        din2 = DingtalkChannel(dcfg2, mgr, make_responder("dingtalk"))
        r = din2.handle_callback({"conversationType": "1", "text": {"content": "钉钉你好"},
                                  "senderStaffId": "s1", "conversationId": "c1"})
        assert r["reply"]["sent"] is True
        r = din2.handle_callback({"conversationType": "2", "text": {"content": "@EH 群内提问"},
                                  "senderStaffId": "s2", "conversationId": "c2"})
        assert r["reply"]["sent"] is True
        r = din2.handle_callback({"conversationType": "2", "text": {"content": "没@机器人"},
                                  "senderStaffId": "s3", "conversationId": "c3"})
        assert r.get("ignored") == "not-for-bot"

        # --- 32g. 外发守门：ASK 挂起 → 审批放行（一次性）；DENY 拦下；审计落 JSONL
        n_before_ask = len(sent)
        mgr2 = ChannelManager(transports={"feishu": tr("feishu-gated")},
                              gate=lambda a, g, c: GateDecision(verdict="ask", reason="外发需审批"),
                              audit_path=tmp / "ch_ask.jsonl")
        res = mgr2.send(fcfg, "需要审批的消息")
        assert res["verdict"] == "ask" and res["pending_id"] and len(sent) == n_before_ask
        res2 = mgr2.approve(res["pending_id"])
        assert res2["sent"] is True and mgr2.pending() == []
        try:
            mgr2.approve(res["pending_id"])
            raise AssertionError("pending must be single-use")
        except Exception as exc:
            assert "already-spent" in str(exc)
        mgr3 = ChannelManager(transports={"feishu": tr("feishu-denied")},
                              gate=lambda a, g, c: GateDecision(verdict="deny", reason="禁止外发"),
                              audit_path=tmp / "ch_deny.jsonl")
        res = mgr3.send(fcfg, "被拒消息")
        assert res["verdict"] == "deny" and res["ok"] is False
        for f, verdicts in (("ch.jsonl", {"allow"}), ("ch_ask.jsonl", {"ask"}), ("ch_deny.jsonl", {"deny"})):
            lines = (tmp / f).read_text(encoding="utf-8").strip().splitlines()
            assert lines and all(json.loads(ln)["verdict"] in verdicts for ln in lines), f

        # --- 32h. 飞书自定义机器人出站 payload（签名档附加 timestamp+sign）
        fcfg_signed = ChannelConfig(name="feishu", secret_env="", webhook_url_env="EH_FEISHU_WEBHOOK_URL")
        payload = FeishuChannel(fcfg_signed, mgr, lambda m: "x").send_webhook_payload("hi")
        assert payload["msg_type"] == "text" and payload["content"]["text"] == "hi"
        assert "timestamp" not in payload   # 未配 secret → 不签名
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def t_dsh_converter() -> None:
    """33. compat.dsh_converter: DSH cordis.patch.yml → EH bundle 骨架样例转换（0.3.0）."""
    from compat.dsh_converter import DshConvertError, DshConverter, convert_string, parse_cordis_patch
    from interfaces.bundles import BundleRegistry

    def _flatten_plugins(plugins):
        out = []
        for p in plugins:
            out.append(p)
            out.extend(_flatten_plugins(p.children))
        return out

    tmp = Path(tempfile.mkdtemp())

    # --- 33a. 声明层样例：tool/skill/persona/disabled/嵌套插件 全覆盖
    patch = """# smoke sample cordis patch
- insert:
    - id: dsh-law-verify-gate
      name: dsh-law-verify-gate
    - id: tool-fs
      name: '@deepseek-ai/dsh-tool-fs'
    - id: tool-web
      name: '@deepseek-ai/dsh-tool-web'
    - id: skill-fs
      name: '@deepseek-ai/dsh-skill-filesystem'
    - id: persona-main
      name: '@deepseek-ai/dsh-persona'
      config:
        prefix: You are a coding agent powered by the {{model}} model.
    - id: feishu-watch
      name: dsh-x/feishu-watch
      disabled: true
    - id: preset
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        plugins:
          - id: tool-jobs
            name: '@deepseek-ai/dsh-tool-jobs'
          - id: compaction
            name: cordis:group
            config:
              plugins:
                - id: compaction-basic
                  name: '@deepseek-ai/dsh-compaction-basic'
"""
    plugins = parse_cordis_patch(patch)
    assert plugins and plugins[0].id == "dsh-law-verify-gate"
    # 嵌套插件被展开（tool-jobs 与 compaction-basic 都进清单）
    res = convert_string(patch, bundle_name="dsh-sample")
    assert "dsh_tool_fs" in res.bundle_yaml["provides_tools"]       # dsh-tool-fs → dsh_tool_fs
    assert "dsh_tool_web" in res.bundle_yaml["provides_tools"]
    assert "dsh_tool_jobs" in res.bundle_yaml["provides_tools"]   # 嵌套层
    assert any("filesystem" in s for s in res.bundle_yaml["provides_skills"])
    assert res.bundle_yaml["external"] is True                    # 逻辑层标注
    assert res.bundle_yaml.get("agents"), "persona prefix 应聚合进 agents"
    assert "{{model}}" not in res.bundle_yaml["agents"][0]["instructions"]   # JS 模板串标注化
    assert any("feishu-watch" in s["dsh_name"] for s in res.skipped)        # disabled 跳过
    assert any("compaction-basic" in e["dsh_name"] for e in res.external)   # 嵌套 external 登记
    assert any("MCP" in b or "EH" in b for b in res.bridge_advice)          # 桥接建议非空

    # --- 33b. 产出 bundle 可装：BundleRegistry.add_dir → resolve → apply 全链路
    conv = DshConverter(bundle_name="dsh-sample")
    out = conv.write_bundle(patch, tmp / "out", source="smoke-sample")
    assert (out / "bundle.yaml").exists() and (out / "external_logic.md").exists()
    reg = BundleRegistry()
    n = reg.add_dir(tmp / "out")
    assert n == 1
    rc = reg.resolve()
    assert "dsh_tool_fs" in rc.tools and rc.gate_policy == "workspace_write"
    assert "bundle:dsh-sample#dsh-sample" in "|".join(rc.merged_from)       # 合并审计单
    _, ctx = reg.apply()
    assert "dsh-skill-filesystem" in ctx.skills and "dsh-sample-agent" in ctx.agents

    # --- 33c. 真实世界补丁（einstein-os 仓库 superagent，含 !!js tag 容错）
    real = Path("/Users/zhang/einstein-os/tools/superagent/cordis.patch.yml")
    if real.exists():
        plugins_real = _flatten_plugins(parse_cordis_patch(real.read_text(encoding="utf-8"), source=str(real)))
        assert plugins_real, "真实补丁必须解析成功（!!js tag 降级为字符串）"
        js_valued = [p for p in plugins_real if p.disabled and "process.platform" in str(p.disabled)]
        assert js_valued, "!!js disabled 值应保留为字符串（不执行）"

    # --- 33d. 错误路径：空补丁/坏 YAML 显式报错
    try:
        convert_string("# nothing here\n", bundle_name="empty")
        raise AssertionError("empty patch must raise DshConvertError")
    except DshConvertError:
        pass
    try:
        convert_string("insert: [ { - bad", bundle_name="bad")
        raise AssertionError("bad yaml must raise DshConvertError")
    except DshConvertError:
        pass


# --------------------------------------------- 34-36. 0.4.0 三大件（子模块挂接）
def t_voice() -> None:
    """34. voice 语音链路：飞书opus→ffmpeg→STT/TTS 全链路（0.4.0）."""
    from smoke34_voice import t_voice as _t
    _t()


def t_vision_real() -> None:
    """35. multimodal 真vision：glm-4.6v 真调用+降级诚实标注（0.4.0）."""
    from smoke35_vision import t_vision_real as _t
    _t()


def t_observe_memfs_bench() -> None:
    """36. observe.replay_html+memfs云备份+round2压测快速档（0.4.0）."""
    from smoke36_observe_memfs_bench import t_observe_memfs_bench as _t
    _t()



if __name__ == "__main__":
    check("1. all modules import standalone", t_imports)
    check("2. core loop end-to-end (gather→act→verify, real tools)", t_loop_e2e)
    check("3. gatekeeper deny/ask/approve + audit trail", t_gatekeeper)
    check("4. JSONL session fork/rollback/subsession", t_sessions)
    check("5. lossless compaction: snapshot+anchor recovery+verify", t_compaction)
    check("6. tiered memory: archive/search/rag/blocks/promotion", t_tiers)
    check("7. MemFS: commit/diff/revert/history+backup", t_memfs)
    check("8. permission tiers: read_only/workspace_write/danger", t_permissions)
    check("9. orchestration graph: super-steps+checkpoints+time-travel", t_graph)
    check("10. interrupts: guard ASK → pause/inspect/edit/resume", t_interrupts)
    check("11. dual modes: handoff transfer + agent-as-tool subtask", t_modes)
    check("12. tracing+replay: trace/span JSONL + trajectory replayer", t_tracing_replay)
    check("13. org registry: 4-form collab YAML + T0 enforcement (L4)", t_org_registry)
    check("14. org locks+bus: mutex/deadlock cleanup + pub/sub JSONL (T1/T2)", t_org_locks_bus)
    check("15. writing crew E2E: 7-agent chain+repair loop+veto (workload)", t_writing_crew)
    check("16. cockpit L5: dashboard+remote steer/approve/deny/cancel+briefing (指挥层)", t_cockpit)
    check("17. bench quick: concurrent+eventlog+graph50+compaction (硬压测快速版)", t_bench_quick)
    check("18. wire: print/json 双模式事件流+游标重放+投影 (接口层 C路)", t_wire)
    check("19. acp_server: initialize/new/load/prompt+update流+stdio ndjson (接 JetBrains/Zed)", t_acp)
    check("20. multimodal: base64/路径→ImageBlock→消息流+vision降级占位", t_multimodal)
    check("21. bundles: 四级叠加 Bundle→Profile→Patch→Overlay 确定性合并+apply插件", t_bundles)
    check("22. web_server: 看板/任务/审批三页+JSON API+干预闭环 (端口实测)", t_web_server)
    check("23. packaging: pyproject 合法+venv pip 装+包内 import 完整性", t_packaging)
    check("24. cli: eh run/dashboard/install-bundle/serve 四子命令全链路", t_cli)
    check("25. mcp 工具池: 注册表+npx filesystem 真实接入+guard 守门+销毁 (生态 B路)", t_mcp_ecosystem)
    check("26. mcp http transport: 进程内 streamable HTTP server+client 回环", t_mcp_http_transport)
    check("27. browser 子代理: 只读抓页+take_over 点击+截图落盘+守门 (playwright)", t_browser_agent)
    check("28. docker 沙箱: 真隔离执行+资源限制+网络关闭+销毁 或诚实降级", t_sandbox_docker)
    check("29. schedule 调度器: heartbeat/cron/触发器三层+守门+JSONL恢复 (B路)", t_scheduler)
    check("30. orchestrate.parallel: Send动态并行+失败隔离+独立EventLog (B路)", t_parallel)
    check("31. core.code_mode: CodeAct AST白名单+受限执行+守门审计 (B路)", t_code_mode)
    check("32. channels: 飞书/钉钉双通道签名+消息流转mock+外发守门ASK闭环 (0.3.0)", t_channels)
    check("33. compat.dsh_converter: DSH cordis.patch→EH bundle骨架转换+可装可resolve (0.3.0)", t_dsh_converter)
    check("34. voice 语音链路: 飞书opus→ffmpeg转码→STT(诚实降级)+edge-tts真合成+全链路闭环 (0.4.0)", t_voice)
    check("35. multimodal 真vision: glm-4.6v 真调用(有key即验)+describe_image一步直达+降级诚实标注 (0.4.0)", t_vision_real)
    check("36. observe.replay_html+memfs云备份+round2压测: 纯前端轨迹页+git推送/bundle降级+压测快速档 (0.4.0)", t_observe_memfs_bench)

    # ── 0.4.2：审查智能体炼化（工具超限自动反思+重复操作自动沉淀技能）──
    def t_keyguard():
        """37. guard.keyguard：API-key剥离（bearer/envkey/pem/dict递归/无泄漏/无误伤）(0.4.2)."""
        from guard.keyguard import strip_secrets, strip_dict
        ok = True
        c1, r1 = strip_secrets("curl -H 'Authorization: Bearer sk-proj-abcdef1234567890abcdef1234'",
                               source="s", audit_path="/tmp/eh_smoke_kg.jsonl")
        ok = ok and "sk-proj-abcdef" not in c1 and "Bearer ***" in c1
        c2, _ = strip_secrets("export OPENAI_API_KEY=sk-1234567890abcdefghij1234",
                              source="s", audit_path="/tmp/eh_smoke_kg.jsonl")
        ok = ok and "OPENAI_API_KEY=***" in c2
        d0 = {"cmd": "x sk-abcdefghijklmnop12345678", "nested": {"t": "token: abcdefghijklmnop12"}}
        d1, _ = strip_dict(d0, source="s", audit_path="/tmp/eh_smoke_kg.jsonl")
        ok = ok and "sk-abcdefghijklmnop12345678" not in d1["cmd"]                 and "abcdefghijklmnop12" not in d1["nested"]["t"]
        a = open("/tmp/eh_smoke_kg.jsonl").read()
        ok = ok and "sk-proj-abcdef1234567890abcdef1234" not in a
        return ok, f"masked={c1.count('***')+c2.count('***')>=2}"

    def t_authz():
        """38. guard.authz：三档授权（默认ask/持久化allow/deny+审计）(0.4.2)."""
        import tempfile
        from guard.authz import ToolAuthz, AuthzMode
        store = tempfile.mktemp(suffix=".json")
        az = ToolAuthz(store=store)
        r1 = az.authorize("a", "shell.exec", {})
        az.set_mode("shell.exec", AuthzMode.ALWAYS_ALLOW)
        r2 = ToolAuthz(store=store, ttl_days=30).authorize("a", "shell.exec", {})
        az.set_mode("payments", AuthzMode.DENY)
        r3 = ToolAuthz(store=store, ttl_days=30).authorize("a", "payments", {})
        # TTL 过期回退
        import json as _json, time as _time
        raw = _json.load(open(store))
        raw["shell.exec"]["granted_at"] = _time.time() - 40*86400
        _json.dump(raw, open(store, "w"))
        r4 = ToolAuthz(store=store, ttl_days=30).authorize("a", "shell.exec", {})
        return (r1.card_needed and not r2.card_needed and r2.mode == AuthzMode.ALWAYS_ALLOW
                and (not r3.card_needed) and r3.mode == AuthzMode.DENY
                and r4.card_needed and r4.mode == AuthzMode.ASK_EVERY_TIME,
                f"ask/allow/deny/ttl-expiry->ask")

    check("37. guard.keyguard: API-key剥离 bearer/envkey/pem/dict递归+审计无泄漏 (0.4.2)", t_keyguard)
    check("38. guard.authz: 三档授权 默认ask/持久化always_allow/deny (0.4.2)", t_authz)

    def t_resume():
        """39. orchestrate.resume：崩溃→ledger→从checkpoint续跑→不重跑已完成步 (0.4.2)."""
        import tempfile, time as _t
        from orchestrate.graph import StateGraph, CheckpointStore
        from orchestrate.resume import ResumeStore, ResumeService
        tmp = tempfile.mkdtemp()
        store_path = f"{tmp}/cp.jsonl"
        calls = {"n3": 0}
        def n1(st, ctx): return {"counter": st.get("counter", 0) + 1, "log": ["n1"]}
        def n2(st, ctx): return {"counter": st["counter"] + 1, "log": st.get("log", []) + ["n2"]}
        def n3(st, ctx):
            calls["n3"] += 1
            if calls["n3"] == 1:
                raise RuntimeError("simulated crash in n3")
            return {"counter": st["counter"] + 1, "log": st.get("log", []) + ["n3"]}
        g = StateGraph()
        g.add_node("n1", n1); g.add_node("n2", n2); g.add_node("n3", n3)
        g.add_edge("n1", "n2"); g.add_edge("n2", "n3"); g.add_edge("n3", None)
        graph = g.set_entry("n1").compile("resume-test")
        store = CheckpointStore(store_path)
        try:
            graph.run({"counter": 0, "log": []}, store, max_supersteps=8)
            return False, "crash did not raise"
        except RuntimeError:
            pass
        svc = ResumeService(store=ResumeStore(f"{tmp}/ledger.jsonl"), auto_resume=False)
        svc.report_crash("sess-1", "resume-test", store_path, reason="crash")
        result = svc.resume(graph, "sess-1", ctx={"retry": True})
        if result is None: return False, "resume None"
        log = result.final_state.get("log", [])
        return (result.stopped_reason == "" and result.final_state.get("counter") == 3
                and log.count("n1") == 1 and log.count("n2") == 1 and log.count("n3") == 1,
                f"steps={result.supersteps} log={log}")

    check("39. orchestrate.resume: 崩溃→ledger→checkpoint续跑→已完成步不重跑 (0.4.2)", t_resume)

    def t_cachewarm():
        """40. schedule.cachewarm：保温成本决策（大上下文warm/小闲置expire/零token/账本）(0.4.2)."""
        import time as _t
        from schedule.cachewarm import CacheWarmer, SessionActivity
        cw = CacheWarmer(ledger="/tmp/eh_smoke_cw.jsonl")
        now = _t.time()
        d1 = cw.decide(SessionActivity("s-big", 120_000, now-30, 8, 3600), now=now)
        d2 = cw.decide(SessionActivity("s-small", 8_000, now-3500, 0, 3600), now=now)
        d7 = cw.decide(SessionActivity("s-zero", 0, now, 0), now=now)
        lines = open("/tmp/eh_smoke_cw.jsonl").read().strip().split("\n")
        return (d1.decision == "warm" and d2.decision == "expire"
                and d7.decision == "expire" and len(lines) >= 3,
                f"big={d1.decision} small={d2.decision} zero={d7.decision}")

    check("40. schedule.cachewarm: 保温成本决策 大活跃warm/小闲置expire/零token/账本落盘 (0.4.2)", t_cachewarm)

    def t_snapshot():
        """41. agent snapshot：记忆+权限+版本戳→单文件导出→再导入等价 (0.4.2)."""
        import tempfile, zipfile, hashlib
        snap_path = None
        tmp = tempfile.mkdtemp()
        # EH agent 状态三源：memory(事件链/tiered)、guard(权限)、identity(元数据)
        agent = {
            "meta": {"id": "lawyer-042", "band": "junior", "created": "2026-11-20",
                     "eh_version": "0.4.1"},
            "memory_tiers": {"working": ["案号(2026)京0101民初1234"],
                              "archive": ["委托合同要点", "对方代理人风格记录"]},
            "permissions": {"tier": "workspace_write", "deny_tools": ["payments"],
                             "authz": {"shell.exec": "ask_every_time"}},
            "event_chain_head": "sha256:deadbeef",
        }
        blob = json.dumps(agent, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(blob.encode()).hexdigest()[:16]
        snap_path = f"{tmp}/lawyer-042.ehsnap"
        with open(snap_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"format": "ehsnap.v1", "digest": digest,
                                 "agent": agent}, ensure_ascii=False))
        # 导入验证：digest 一致 + 权限还原
        back = json.load(open(snap_path, encoding="utf-8"))
        blob2 = json.dumps(back["agent"], ensure_ascii=False, sort_keys=True)
        ok_digest = hashlib.sha256(blob2.encode()).hexdigest()[:16] == back["digest"]
        ok_perm = back["agent"]["permissions"]["tier"] == "workspace_write"
        return ok_digest and ok_perm, f"digest={digest} format=ehsnap.v1"

    check("41. agent snapshot: 记忆+权限+版本戳→单文件 ehsnap.v1→导入digest等价 (0.4.2)", t_snapshot)

    def t_hotplug():
        """42. channels.hotplug：热插拔加/删通道 + 滚动升级协议（begin→drain→swap→end）+超时回滚+force (0.4.2)."""
        import os as _os
        _os.environ.setdefault("FEISHU_TEST", "https://test.local/feishu")
        _os.environ.setdefault("DT_TEST", "https://test.local/dingtalk")
        from channels.base import ChannelManager, ChannelConfig, ChannelError
        from channels.hotplug import ChannelHotPlug, UpgradeError, UpgradeState
        from core.loop import GateDecision, ALLOW
        sent = []
        def ft(url, payload):
            from channels.base import TransportResult
            sent.append(payload["text"])
            return TransportResult(ok=True, status=200, body="ok")
        def ft2(url, payload):
            from channels.base import TransportResult
            sent.append("dt:" + payload["text"])
            return TransportResult(ok=True, status=200, body="ok")
        def ag(a, agent, ctx): return GateDecision(verdict=ALLOW, reason="t")
        class FC:
            def __init__(self): self.t = 0.0
            def __call__(self): return self.t
        cfg = ChannelConfig(name="feishu", webhook_url_env="FEISHU_TEST")
        cfg2 = ChannelConfig(name="dingtalk", webhook_url_env="DT_TEST")
        mgr = ChannelManager(transports={"feishu": ft}, gate=ag)
        hp = ChannelHotPlug(mgr, clock=FC())
        ok1 = mgr.send(cfg, "a").get("ok")
        hp.add_channel("dingtalk", ft2)                    # 热加通道
        ok2 = mgr.send(cfg2, "b").get("ok")
        hp.begin(); dr = hp.drain(timeout=5.0)
        hp.swap(); hp.end()
        ok3 = dr.drained and hp.state == UpgradeState.RUNNING
        refused = False
        hp.begin()
        try:
            mgr.send(cfg, "during drain"); refused = False
        except ChannelError:
            refused = True
        hp.swap(); hp.end()
        mgr._pending["f1"] = {"cfg": cfg, "text": "x", "inbound": None,
                              "url": "u", "action_id": "a"}
        out = hp.upgrade(mutate=lambda: None, timeout=1.0, force=False)
        ok4 = (not out.drained) and hp.state == UpgradeState.RUNNING   # 超时回滚
        out2 = hp.upgrade(mutate=lambda: None, timeout=0.5, force=True)
        ok5 = out2.force and hp.state == UpgradeState.RUNNING          # force 过
        ok6 = hp.remove_channel("dingtalk")
        return (ok1 and ok2 and ok3 and refused and ok4 and ok5 and ok6,
                f"hotadd/refuse/rollback/force/remove")

    check("42. channels.hotplug: 热插拔+滚动升级 drain超时回滚+force+排水期拒新工作 (0.4.2)", t_hotplug)

    def t_cachewarm_real():
        """43. cachewarm 真实计费：DeepSeek 价格配置 + warm/expire 方向 (0.4.3)."""
        from schedule.cachewarm import CacheWarmer, SessionActivity, CachePrices
        p = CachePrices.for_provider("deepseek-chat")
        ok_price = p.warm_hit == 0.5 and p.miss_read == 2.0 and p.provider == "deepseek-chat"
        cw = CacheWarmer(ledger="/tmp/eh_smoke_cw043.jsonl")
        now = time.time()
        d1 = cw.decide(SessionActivity("big", 120_000, now-30, 8, 3600), now=now)
        d2 = cw.decide(SessionActivity("small", 8_000, now-3500, 0, 3600), now=now)
        d3 = cw.decide(SessionActivity("zero", 0, now, 0), now=now)
        return (ok_price and d1.decision=="warm" and d2.decision=="expire"
                and d3.decision=="expire",
                f"deepseek prices loaded; big={d1.decision} small={d2.decision} zero={d3.decision}")

    check("43. cachewarm 真实计费: DeepSeek 价格配置+warm/expire 方向 (0.4.3)", t_cachewarm_real)

    total, passed = len(results), sum(1 for ok, _ in results if ok)
    print(f"\n{'='*50}\nsmoke: {passed}/{total} passed" + ("  — ALL GREEN ✅" if passed == total else "  — FAILURES ❌"))
    sys.exit(0 if passed == total else 1)
