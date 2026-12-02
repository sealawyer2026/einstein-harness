"""core.loop — the agent loop: gather → act → verify (Kosong-style minimal core).

The loop is *mechanism only*: it never embeds business policy. Every proposed
Action is routed through a ``Gate`` callable (resolved from the guard layer)
before the tool fires. The verify phase enforces typed symmetric events
(every Action gets an Observation) and budget limits.

Flow per step:
    1. GATHER — render typed events → chat messages → backend.complete
    2. ACT    — gate → execute tool (or accept final text)
    3. VERIFY — append typed Observation/ErrorObservation, check loop budget
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .agent import Agent, ModelReply
from .events import Action, AgentMessage, ErrorObservation, EventLog, Observation, SteerRecord, UserMessage

# Gate verdict contract (implemented concretely in guard.gatekeeper)
ALLOW = "allow"
DENY = "deny"
ASK = "ask"


@dataclass
class GateDecision:
    verdict: str                 # allow | deny | ask
    reason: str = ""
    #: when verdict=ask, loop pauses and stores pending action id here
    pending_action_id: Optional[str] = None


#: A Gate receives the proposed Action + agent context and returns a decision.
Gate = Callable[[Action, "Agent", dict[str, Any]], GateDecision]


def allow_all_gate(action: Action, agent: Agent, ctx: dict[str, Any]) -> GateDecision:
    """Default permissive gate — used only when no guard layer is wired."""
    return GateDecision(verdict=ALLOW, reason="allow_all (no guard configured)")


@dataclass
class LoopResult:
    """Terminal outcome of one run of the loop."""

    final_text: str = ""
    steps: int = 0
    stopped_reason: str = ""     # "" = natural finish | "max_steps" | "paused_ask" | "gate_denied"
    pending_action_id: Optional[str] = None
    usage: dict[str, Any] = field(default_factory=dict)


class AgentLoop:
    """Drives one agent over one event log. Restartable: state lives in the log."""

    def __init__(
        self,
        agent: Agent,
        log: EventLog,
        gate: Gate = allow_all_gate,
        max_steps: Optional[int] = None,
    ) -> None:
        self.agent = agent
        self.log = log
        self.gate = gate
        self.max_steps = max_steps or agent.spec.max_steps
        #: actions approved while paused (ask → human approves → resume)
        self._approved: set[str] = set()
        self._denied: set[str] = set()
        #: action ids whose gate decision has already been applied to the log
        #: (single-use approvals; v0.4.1 anti-replay)
        self._spent_action_ids: set[str] = set()

    # ------------------------------------------------------------------
    def submit(self, user_text: str) -> None:
        """Append a user message (entry point of a turn)."""
        self.log.append(UserMessage(content=user_text))

    def steer(self, text: str) -> None:
        """Mid-run pivot (Pi-style): appended between steps, honored on next gather."""
        self.log.append(SteerRecord(content=text))

    def approve(self, action_id: str) -> None:
        """Human approves a pending 'ask' action; next ``resume`` executes it."""
        self._approved.add(action_id)

    def deny(self, action_id: str, reason: str = "human denied") -> None:
        self._denied.add(action_id)

    # ------------------------------------------------------------------
    def run(self, user_text: Optional[str] = None) -> LoopResult:
        if user_text is not None:
            self.submit(user_text)
        return self._run_steps()

    def resume(self) -> LoopResult:
        """Continue after approvals/denials of pending asks.

        Any still-gated (ask) actions recorded in the log are replayed through
        the gate first: an approved action now executes; a denied one gets a
        DENIED observation. The model then continues from the refreshed chain.
        """
        pending = [
            ev for ev in self.log.events()
            if type(ev).__name__ == "Action" and ev.id in (self._approved | self._denied)
        ]
        if pending:
            self._execute_gated(pending)
        return self._run_steps()

    # -- gate-override discipline (v0.4.1 audit) --------------------------------
    #: actions whose gate verdict is DENY (hard-denied) may never be flipped to
    #: ALLOW by an approval — approval legitimizes an ASK, not a hard DENY.
    #: (v0.4.1: ``approve()`` used to override DENY too; a human "yes" on a
    #: forbidden payload would have executed it. Red line: forbidden patterns
    #: and hard-deny rules stay deny-closed even under approval.)
    def _gate_override_verdict(self, decision: GateDecision, action_id: str) -> GateDecision:
        if decision.verdict == ASK and action_id in self._approved:
            return GateDecision(verdict=ALLOW, reason="human approved pending ask")
        if decision.verdict == DENY:
            return decision  # hard DENY is never overridable by approval
        if action_id in self._denied:
            return GateDecision(verdict=DENY, reason="human denied pending ask")
        return decision

    # ------------------------------------------------------------------
    def _run_steps(self) -> LoopResult:
        result = LoopResult()
        events = self.log.events()

        for step in range(self.max_steps):
            # ---- 1. GATHER -------------------------------------------------
            messages = self.agent.render_messages(events)
            reply: ModelReply = self.agent.backend.complete(
                messages, self.agent.toolbox.schemas()
            )
            result.steps += 1

            if reply.tool_calls:
                events = self._handle_tool_calls(reply, result)
                if result.stopped_reason == "paused_ask":
                    return result  # waiting for human approval; resume() continues
                continue

            # ---- no tool calls → final text --------------------------------
            msg = self.log.append(AgentMessage(content=reply.text))
            events.append(msg)
            result.final_text = reply.text
            return result

        result.stopped_reason = "max_steps"
        self.log.append(ErrorObservation(source="loop", message=f"exceeded max_steps={self.max_steps}"))
        return result

    # ------------------------------------------------------------------
    def _execute_gated(self, actions: list[Action]) -> None:
        """Re-run gate + execution for human-approved/denied actions (resume path).

        v0.4.1 (audit 2026-12-02): previously an id stayed in ``_approved``
        forever, so every later ``resume()`` re-found the same Action and
        re-executed it (probe: 1 approval + 3 resumes = 3 executions). Each
        decision is now consumed exactly once — replay of an already-decided
        action is skipped, the approval is single-use.
        """
        for stamped in actions:
            if stamped.id in self._spent_action_ids:
                continue  # decision already applied to the log exactly once
            ctx = {"step": 0, "workspace": self.agent.workspace}
            decision = self._gate_override_verdict(self.gate(stamped, self.agent, ctx), stamped.id)

            if decision.verdict == ALLOW:
                self._spent_action_ids.add(stamped.id)
                try:
                    tool_result = self.agent.toolbox.call(
                        stamped.tool, stamped.arguments, workspace=self.agent.workspace
                    )
                    obs = Observation(
                        action_id=stamped.id,
                        tool=stamped.tool,
                        content=tool_result.content,
                        is_error=not tool_result.ok,
                        metrics=tool_result.meta,
                    )
                except KeyError:
                    obs = Observation(
                        action_id=stamped.id,
                        tool=stamped.tool,
                        content=f"unknown tool: {stamped.tool}",
                        is_error=True,
                    )
                self.log.append(obs)
            else:  # DENY (or ASK while denied)
                self.log.append(
                    Observation(
                        action_id=stamped.id,
                        tool=stamped.tool,
                        content=f"DENIED by gate: {decision.reason}",
                        is_error=True,
                    )
                )

    # ------------------------------------------------------------------
    def _handle_tool_calls(self, reply: ModelReply, result: LoopResult) -> list[Any]:
        """ACT + VERIFY for every tool call in the reply. Returns refreshed events."""
        events = self.log.events()
        for call in reply.tool_calls:
            action = Action(tool=call.name, arguments=call.arguments)
            stamped = self.log.append(action)
            events.append(stamped)

            # ---- VERIFY phase 1: gate ------------------------------------
            ctx = {"step": result.steps, "workspace": self.agent.workspace}
            decision = self._gate_override_verdict(self.gate(stamped, self.agent, ctx), stamped.id)

            if decision.verdict == ASK:
                result.stopped_reason = "paused_ask"
                result.pending_action_id = stamped.id
                self.log.append(
                    ErrorObservation(
                        source="guard",
                        message=f"ASK: action {stamped.id} awaits approval — {decision.reason}",
                    )
                )
                return self.log.events()

            if decision.verdict == DENY:
                obs = Observation(
                    action_id=stamped.id,
                    tool=stamped.tool,
                    content=f"DENIED by gate: {decision.reason}",
                    is_error=True,
                )
                so = self.log.append(obs)
                events.append(so)
                continue  # model sees denial as observation and can adapt

            # ---- ACT: execute through toolbox ------------------------------
            try:
                tool_result = self.agent.toolbox.call(
                    stamped.tool, stamped.arguments, workspace=self.agent.workspace
                )
                obs = Observation(
                    action_id=stamped.id,
                    tool=stamped.tool,
                    content=tool_result.content,
                    is_error=not tool_result.ok,
                    metrics=tool_result.meta,
                )
            except KeyError:
                obs = Observation(
                    action_id=stamped.id,
                    tool=stamped.tool,
                    content=f"unknown tool: {stamped.tool}",
                    is_error=True,
                )
            so = self.log.append(obs)
            events.append(so)
        return events
