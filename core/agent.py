"""core.agent — Agent = model + instructions + tools + gating policy (Kosong-style).

Mechanism/policy separation:
- ``ModelBackend`` (mechanism): only turns messages into text. No policy lives here.
- ``AgentSpec`` (policy bundle): instructions, tool whitelist, gating policy name.
- ``Agent``: the immutable composition; loops live in ``loop.py``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol

from .tools import Tool, Toolbox


# --------------------------------------------------------------------------
# Model backend (mechanism only — swappable, testable)
# --------------------------------------------------------------------------

class ModelBackend(Protocol):
    """Minimal chat protocol; concrete adapters plug in here."""

    def complete(self, messages: list[dict[str, str]], tools: list[dict[str, Any]]) -> "ModelReply":
        ...


@dataclass
class ToolCall:
    """A single tool invocation requested by a model reply."""

    name: str
    arguments: dict[str, Any]


@dataclass
class ModelReply:
    """Model output normalized: either text, or tool calls, or both."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw: Optional[Any] = None
    usage: dict[str, int] = field(default_factory=dict)


class EchoBackend:
    """Deterministic offline backend for tests/smoke: emits a fixed reply script.

    ``script`` is a list of ModelReply-shaped dicts consumed in order; it lets
    loop tests run end-to-end without any network/model dependency.
    """

    def __init__(self, script: list[dict[str, Any]]) -> None:
        self._script = list(script)
        self._i = 0

    def complete(self, messages: list[dict[str, str]], tools: list[dict[str, Any]]) -> ModelReply:
        if self._i >= len(self._script):
            return ModelReply(text="(script exhausted)")
        step = self._script[self._i]
        self._i += 1
        calls = [ToolCall(name=c["name"], arguments=c.get("arguments", {})) for c in step.get("tool_calls", [])]
        return ModelReply(text=step.get("text", ""), tool_calls=calls, usage={"calls": 1})


# --------------------------------------------------------------------------
# Agent spec + Agent
# --------------------------------------------------------------------------

GatePolicyName = str  # "allow_all" | "read_only" | a guard gatekeeper id


@dataclass(frozen=True)
class AgentSpec:
    """Declarative policy bundle (Kimi YAML-agent-spec idea, typed for v0).

    ``exclude_tools`` wins over ``include_tools`` so a bundle can subtract from
    a shared toolbox without re-listing everything.
    """

    name: str
    instructions: str
    include_tools: tuple[str, ...] = ()          # empty = all registered tools
    exclude_tools: tuple[str, ...] = ()
    gate_policy: str = "allow_all"              # name resolved by guard.Gatekeeper
    max_steps: int = 12

    def visible_tools(self, toolbox: Toolbox) -> list[Tool]:
        visible = []
        for tool in toolbox._tools.values():  # noqa: SLF001 — spec owns curation
            if tool.name in self.exclude_tools:
                continue
            if self.include_tools and tool.name not in self.include_tools:
                continue
            visible.append(tool)
        return visible


class Agent:
    """An agent is a frozen composition: backend + spec + toolbox.

    Nothing else. The loop (core.loop) drives it; the guard (guard.*)
    intercepts its actions. This class only *assembles* and *renders*.
    """

    def __init__(
        self,
        spec: AgentSpec,
        backend: ModelBackend,
        toolbox: Toolbox,
        workspace: str = ".",
    ) -> None:
        self.spec = spec
        self.backend = backend
        self.toolbox = toolbox
        self.workspace = workspace

    # -- context rendering -------------------------------------------------
    def system_prompt(self) -> str:
        tool_lines = [
            f"- {t.name} [{t.danger}]: {t.description}" for t in self.spec.visible_tools(self.toolbox)
        ]
        return "\n".join(
            [
                f"You are {self.spec.name}.",
                "",
                "## Instructions",
                self.spec.instructions.strip(),
                "",
                "## Tools",
                *(tool_lines or ["- (none)"]),
                "",
                "Policy: every action passes an independent gatekeeper before execution.",
            ]
        )

    def render_messages(self, events: list[Any]) -> list[dict[str, str]]:
        """Project the typed event chain into plain chat messages for the backend."""
        messages: list[dict[str, str]] = [{"role": "system", "content": self.system_prompt()}]
        for ev in events:
            kind = getattr(ev, "kind", None)
            if kind == "user_message":
                messages.append({"role": "user", "content": ev.content})
            elif kind == "agent_message":
                messages.append({"role": "assistant", "content": ev.content})
            elif kind == "action":
                messages.append({"role": "assistant", "content": f"[action] {ev.summarize()}"})
            elif kind == "observation":
                messages.append({"role": "user", "content": f"[observation:{ev.tool}] {ev.content[:4000]}"})
            elif kind == "error":
                messages.append({"role": "user", "content": f"[error:{ev.source}] {ev.message}"})
            elif kind == "steer":
                messages.append({"role": "user", "content": f"[steer] {ev.content}"})
        return messages
