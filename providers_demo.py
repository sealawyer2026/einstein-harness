#!/usr/bin/env python3
"""providers_demo.py — real-LLM end-to-end verification (round 2 deliverable #3).

Offline smoke stays deterministic in smoke.py; this script exercises the REAL
backends (ZAI GLM via the OpenClaw local provider router, DeepSeek via the
official API), replacing EchoBackend for one real task:
    "让 agent 用 write_file 写一个 hello 文件"

Also demonstrates the full stack on real models:
    graph(draft→review) + trace spans + checkpoints
Run: python3 providers_demo.py   (needs network + configured keys)
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def demo_zai_hello() -> None:
    """Real GLM agent writes a hello file through gate + loop + real tools."""
    from providers.zai_backend import make_zai_backend
    from core.agent import Agent, AgentSpec
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog
    from guard.permissions import PermissionPolicy
    from guard.gatekeeper import PolicyGatekeeper

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()
    backend = make_zai_backend()  # local OpenClaw provider router → glm-5.3-flash
    agent = Agent(
        spec=AgentSpec(
            name="hello-writer",
            instructions='你是一个文件助手。用 write_file 工具把 "hello from Einstein-Harness" 写入指定路径，然后简短确认完成。',
            include_tools=("write_file", "read_file"),
        ),
        backend=backend,
        toolbox=default_toolbox(),
        workspace=str(work),
    )
    gate = PolicyGatekeeper(PermissionPolicy.workspace_write(str(work)), audit_path=tmp / "audit.jsonl")
    loop = AgentLoop(agent, EventLog(tmp / "session.jsonl"), gate=gate)
    result = loop.run(f'请把内容 "hello from Einstein-Harness" 写入 {work}/hello.txt')
    if result.stopped_reason == "paused_ask":
        loop.approve(result.pending_action_id)
        result = loop.resume()
    content = (work / "hello.txt").read_text() if (work / "hello.txt").exists() else None
    assert content and "hello" in content.lower(), f"GLM did not write the file: {result}"
    print(f"✅ ZAI GLM e2e: file written | steps={result.steps} | content={content!r}")
    print(f"   final: {result.final_text[:100]}")


def demo_deepseek_hello() -> None:
    """Real DeepSeek agent writes a hello file (official OpenAI-compatible API)."""
    from providers.deepseek_backend import make_deepseek_backend
    from core.agent import Agent, AgentSpec
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog

    tmp = Path(tempfile.mkdtemp())
    work = tmp / "ws"
    work.mkdir()
    agent = Agent(
        spec=AgentSpec(
            name="hello-writer-ds",
            instructions='用 write_file 工具把 "hello from DeepSeek" 写入指定路径，然后简短确认。',
            include_tools=("write_file",),
        ),
        backend=make_deepseek_backend(),
        toolbox=default_toolbox(),
        workspace=str(work),
    )
    result = AgentLoop(agent, EventLog(tmp / "s.jsonl")).run(f'请把 "hello from DeepSeek" 写入 {work}/hello_ds.txt')
    content = (work / "hello_ds.txt").read_text() if (work / "hello_ds.txt").exists() else None
    assert content and "hello" in content.lower(), f"DeepSeek did not write the file: {result}"
    print(f"✅ DeepSeek e2e: file written | steps={result.steps} | content={content!r}")


def demo_graph_llm_traced() -> None:
    """Real two-agent graph (draft→review) with workflow/run spans + checkpoints."""
    from providers.zai_backend import make_zai_backend
    from core.agent import Agent, AgentSpec
    from core.loop import AgentLoop
    from core.tools import default_toolbox
    from core.events import EventLog
    from orchestrate.graph import StateGraph, CheckpointStore, MERGE_APPEND
    from observe.tracing import Tracer

    tmp = Path(tempfile.mkdtemp())
    tracer = Tracer(tmp / "trace.jsonl")
    trace = tracer.start_trace("writer-pipeline", "writer-graph", {"backend": "glm-5.3-flash"})
    root = tracer.start_span(trace, "writer-graph", "workflow")
    store = CheckpointStore(tmp / "cp.jsonl")

    def make_node(name, instructions, log_key):
        def node(state, ctx):
            span = tracer.start_span(trace, f"{name}-agent", "run", parent=root)
            agent = Agent(
                spec=AgentSpec(name=name, instructions=instructions, include_tools=()),
                backend=make_zai_backend(),
                toolbox=default_toolbox(),
            )
            prompt = "请输出格言" if name == "drafter" else f'审校并输出定稿：{state["draft"]}'
            r = AgentLoop(agent, EventLog(tmp / f"{name}.jsonl")).run(prompt)
            tracer.end_span(span, attributes={"final": r.final_text[:60]})
            key = "draft" if name == "drafter" else "final"
            return {key: r.final_text.strip(), "log": [log_key]}
        return node

    g = StateGraph(reducers={"log": MERGE_APPEND})
    g.add_node("draft", make_node("drafter", "写一句20字以内的关于AI的格言，只输出格言。", "draft"))
    g.add_node("review", make_node("reviewer", "你是审校员。对输入格言给出定稿（可原样保留）。只输出定稿文字。", "review"))
    g.set_entry("draft")
    g.add_edge("draft", "review")
    g.add_edge("review", None)
    res = g.run({"log": []}, store)
    tracer.end_span(root)
    tracer.end_trace(trace)
    assert res.stopped_reason == "" and res.final_state.get("final"), res

    tree = tracer.tree(trace.id)
    kids = tree["spans"][0]["children"]
    assert [k["name"] for k in kids] == ["drafter-agent", "reviewer-agent"], kids
    cps = store.load_all()
    assert cps[-1].status == "done"
    print(f"✅ graph+LLM+trace: draft={res.final_state['draft'][:30]}… final={res.final_state['final'][:30]}…")
    print(f"   spans: {[(k['name'], round(k['duration_ms'])) for k in kids]} ms")
    print(f"   checkpoints: {[(cp.superstep, cp.status) for cp in cps]}")


if __name__ == "__main__":
    demo_zai_hello()
    demo_deepseek_hello()
    demo_graph_llm_traced()
    print("\nproviders_demo: all real-LLM verifications passed ✅")
