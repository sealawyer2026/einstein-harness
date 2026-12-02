"""orchestrate.modes — the two orchestration patterns (OpenAI Agents SDK ideas).

Absorbed *concepts* only:
1. handoff  — agent A transfers the WHOLE conversation to agent B: B becomes
              the responder; A is out of the loop from then on. Ownership moves.
2. agent-as-tool — the caller agent keeps the conversation and invokes another
              agent inside ONE tool call; the sub-agent gets a restricted task,
              runs its own private loop, and returns a result string. The caller
              sees only the final answer (sub-agent's internal steps stay private
              in its own EventLog).

Both modes ride on the existing kernel (core.loop + core.events), so tracing,
guard, and replay apply unchanged. No framework code copied — wiring is ours.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from core.agent import Agent, AgentSpec, ModelBackend, ToolCall
from core.events import EventLog
from core.loop import AgentLoop, LoopResult, GateDecision, Gate
from core.tools import Toolbox, Tool, ToolResult


# ---------------------------------------------------------------------------
# 1. Handoff orchestration — 对话所有权移交
# ---------------------------------------------------------------------------

@dataclass
class HandoffTarget:
    """One possible handoff destination."""

    agent: Agent
    #: decides whether this agent should take over, given the user turn
    accept: Callable[[str], bool] = lambda text: False
    description: str = ""


class HandoffOrchestrator:
    """Router that transfers the whole conversation to a specialist.

    The active agent's backend decides: we prompt it with a handoff decision
    format (HANDOFF: <name> or ANSWER: <text>). When it hands off, a NEW
    AgentLoop is created over a NEW event log forked from the conversation so
    far, and the specialist responds from there (ownership transfer).
    """

    HANDOFF_RE = re.compile(r"^\s*HANDOFF\s*:\s*([\w\-\u4e00-\u9fa5]+)\s*$", re.I)

    def __init__(
        self,
        agents: dict[str, Agent],
        logs_dir: str | Path,
        gate: Gate = None,
        max_handoffs: int = 3,
    ) -> None:
        self.agents = agents
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.gate = gate
        self.max_handoffs = max_handoffs
        #: transcript handed across agents (conversation survives the handoff)
        self.history: list[dict[str, str]] = []

    def _handoff_prompt(self) -> str:
        names = ", ".join(self.agents)
        return (
            "你是路由器。若问题超出你的职责，输出一行 HANDOFF: <专家名> 移交；否则直接 ANSWER。\n"
            f"可用专家: {names}\n格式: HANDOFF: <name> 或 ANSWER: <你的回答>"
        )

    def _strip_router_protocol(self, text: str) -> str:
        text = text.strip()
        if text.upper().startswith("ANSWER:"):
            return text[7:].strip()
        return text

    def run(self, user_text: str, entry: str) -> LoopResult:
        """Route the turn: entry agent first; handoffs may cascade (bounded)."""
        if entry not in self.agents:
            raise KeyError(f"unknown entry agent: {entry}")
        current = entry
        handoffs = 0
        log_path = self.logs_dir / f"handoff_{uuid.uuid4().hex[:10]}.jsonl"
        log = EventLog(log_path)
        from core.events import UserMessage, SteerRecord

        log.append(UserMessage(content=user_text))
        self.history.append({"role": "user", "content": user_text})

        loop_gate: Gate = self.gate if self.gate is not None else (lambda a, g, c: GateDecision(verdict="allow"))
        loop = AgentLoop(self.agents[current], log, gate=loop_gate)
        while True:
            agent = self.agents[current]
            # ask the CURRENT agent whether to keep or hand off (one decision call)
            decision_messages = self.history + [
                {"role": "system", "content": self._handoff_prompt()}
            ]
            reply = agent.backend.complete(decision_messages, agent.toolbox.schemas())
            m = self.HANDOFF_RE.match(reply.text.strip())
            if m and m.group(1) in self.agents and handoffs < self.max_handoffs:
                nxt = m.group(1)
                if nxt == current:
                    # router must not hand off to itself → treat as keep
                    pass
                else:
                    handoffs += 1
                    # provenance: record the transfer in the shared log
                    log.append(SteerRecord(content=f"HANDOFF {current} → {nxt}"))
                    self.history.append({"role": "assistant", "content": f"[handoff to {nxt}]"})
                    current = nxt
                    # fresh loop bound to the NEW owner; conversation log persists
                    loop = AgentLoop(self.agents[current], log, gate=loop_gate)
                    continue

            # keep → the active agent owns the conversation; run its loop
            result = loop.run(self._strip_router_protocol(reply.text) if not reply.tool_calls else "")
            self.history.append({"role": "assistant", "content": result.final_text})
            return result


# ---------------------------------------------------------------------------
# 2. Agent-as-tool — 受限子任务（caller keeps the conversation）
# ---------------------------------------------------------------------------

def make_agent_tool(
    name: str,
    sub_agent: Agent,
    runs_dir: str | Path,
    gate: Gate = None,
    description: str = "",
) -> Tool:
    """Wrap a whole Agent as a callable Tool for a caller agent.

    The sub-agent runs in its OWN EventLog (private trajectory, replayable),
    receives the task text, and its final message is the tool result. Tools
    exposed to the sub-agent are exactly its spec's whitelist — restricted
    surface by construction (Agents-as-tool 受限子任务).
    """

    runs_dir = Path(runs_dir)

    def handler(task: str, max_steps: int = 8) -> str:
        sub_log = EventLog(runs_dir / f"sub_{name}_{uuid.uuid4().hex[:8]}.jsonl")
        loop_gate: Gate = gate if gate is not None else (lambda a, g, c: GateDecision(verdict="allow"))
        sub_loop = AgentLoop(sub_agent, sub_log, gate=loop_gate, max_steps=max_steps)
        result = sub_loop.run(task)
        if result.stopped_reason == "paused_ask":
            return f"[agent-tool {name}] PAUSED_FOR_APPROVAL action={result.pending_action_id}"
        tag = "" if result.stopped_reason == "" else f" (stopped: {result.stopped_reason})"
        return f"{result.final_text}{tag}"

    return Tool(
        name=name,
        description=description or f"Delegate a bounded sub-task to specialist agent '{sub_agent.spec.name}'. Input: the task text.",
        danger="read_only",  # the call itself is safe; the sub-loop is gated inside
        handler=handler,
    )


class AgentToolOrchestrator:
    """Convenience builder: caller agent + specialist agents exposed as tools.

    Specialists keep their own logs (observability per sub-run); the caller's
    log records only the tool Actions/Observations (call-level facts).
    """

    def __init__(
        self,
        caller_spec: AgentSpec,
        caller_backend: ModelBackend,
        base_toolbox: Toolbox,
        specialists: dict[str, Agent],
        runs_dir: str | Path,
        gate: Gate = None,
        workspace: str = ".",
    ) -> None:
        self.runs_dir = Path(runs_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.specialists = specialists
        box = Toolbox()
        for t in base_toolbox.schemas():
            t0 = base_toolbox.get(t["name"])
            box.register(t0)
        for sname, sagent in specialists.items():
            box.register(make_agent_tool(f"ask_{sname}", sagent, self.runs_dir, gate=gate))
        self.caller = Agent(
            spec=caller_spec,
            backend=caller_backend,
            toolbox=box,
            workspace=workspace,
        )

    def run(self, user_text: str, log_path: str | Path, gate: Gate = None) -> LoopResult:
        log = EventLog(log_path)
        loop = AgentLoop(self.caller, log, gate=gate or (lambda a, g, c: GateDecision(verdict="allow")))
        return loop.run(user_text)
