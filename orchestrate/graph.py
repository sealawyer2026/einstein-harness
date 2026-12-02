"""orchestrate.graph — LangGraph-inspired Pregel-style graph engine (ideas only).

Absorbed *concepts* (no framework code):
- nodes = functions over a shared state; edges = static routing; conditional
  edges = dynamic routing functions
- super-step semantics: all nodes in one step read the same state snapshot,
  then a barrier applies their writes together (BSP / Pregel model)
- checkpoint after every super-step: the ENTIRE graph state (channel values +
  pending tasks + step counter) is snapshotted as one JSONL line, so a crash
  anywhere is recoverable and time-travel to any earlier super-step is a pure
  read of history
- interrupts: a node can raise NodeInterrupt → the super-step ends, the state
  is checkpointed, and the graph pauses for human-in-the-loop (orchestrate.interrupts)

State channels: simple dict state with a merge policy per key
    (last_value | append | custom reducer) — the minimal core of the idea.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

MERGE_LAST = "last_value"
MERGE_APPEND = "append"

#: reducer type: (state, delta) -> new value
Reducer = Callable[[dict, Any], Any]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class NodeInterrupt(Exception):
    """Raised by a node to pause the graph (human-in-the-loop checkpoint)."""

    def __init__(self, reason: str, payload: Optional[dict] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.payload = payload or {}


class Checkpoint:
    """One super-step snapshot: enough to resume the world from here."""

    def __init__(
        self,
        graph_id: str,
        superstep: int,
        state: dict[str, Any],
        pending_nodes: list[str],
        history: list[dict[str, Any]],
        status: str = "checkpoint",  # checkpoint | interrupted | done | error
        interrupt: Optional[dict[str, Any]] = None,
    ) -> None:
        self.checkpoint_id = uuid.uuid4().hex[:12]
        self.graph_id = graph_id
        self.superstep = superstep
        self.state = state
        self.pending_nodes = pending_nodes
        self.history = history          # per-superstep execution records
        self.status = status
        self.interrupt = interrupt
        self.ts = _now()

    def to_json(self) -> str:
        return json.dumps(
            {
                "record": "checkpoint",
                "checkpoint_id": self.checkpoint_id,
                "graph_id": self.graph_id,
                "superstep": self.superstep,
                "state": self.state,
                "pending_nodes": self.pending_nodes,
                "history": self.history,
                "status": self.status,
                "interrupt": self.interrupt,
                "ts": self.ts,
            },
            ensure_ascii=False,
        )

    @staticmethod
    def from_json(line: str) -> "Checkpoint":
        d = json.loads(line)
        return Checkpoint(
            graph_id=d["graph_id"],
            superstep=d["superstep"],
            state=d["state"],
            pending_nodes=d["pending_nodes"],
            history=d["history"],
            status=d.get("status", "checkpoint"),
            interrupt=d.get("interrupt"),
        )


class CheckpointStore:
    """JSONL append-only checkpoint history — time travel = read line N."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def save(self, cp: Checkpoint) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(cp.to_json() + "\n")

    def load_all(self) -> list[Checkpoint]:
        if not self.path.exists():
            return []
        return [
            Checkpoint.from_json(ln)
            for ln in self.path.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]

    def latest(self) -> Optional[Checkpoint]:
        cps = self.load_all()
        return cps[-1] if cps else None

    def at_superstep(self, superstep: int) -> Optional[Checkpoint]:
        for cp in self.load_all():
            if cp.superstep == superstep:
                return cp
        return None


@dataclass
class Node:
    """A unit of work: fn(state, ctx) -> dict of channel updates."""

    name: str
    fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]

    def __call__(self, state: dict, ctx: dict) -> dict:
        return self.fn(state, ctx)


@dataclass
class Edge:
    """Static edge: after ``src``, always include ``dst`` (dst=None → END)."""

    src: str
    dst: Optional[str]


@dataclass
class ConditionalEdge:
    """Dynamic edge: router(state) -> name of the next node (or END='__end__')."""

    src: str
    router: Callable[[dict[str, Any]], str]
    #: map router output → node name; unlisted → treated literally
    mapping: dict[str, str] = field(default_factory=dict)


END = "__end__"


class StateGraph:
    """Graph assembly: add nodes/edges, compile into a runnable Graph."""

    def __init__(self, reducers: Optional[dict[str, str]] = None) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: list[Edge] = []
        self.conditional: list[ConditionalEdge] = []
        self.entry: Optional[str] = None
        self.reducers = dict(reducers or {})  # channel → MERGE_LAST | MERGE_APPEND

    def add_node(self, name: str, fn: Callable[[dict, dict], dict]) -> "StateGraph":
        if name in self.nodes:
            raise ValueError(f"duplicate node: {name}")
        self.nodes[name] = Node(name, fn)
        return self

    def add_edge(self, src: str, dst: Optional[str]) -> "StateGraph":
        self.edges.append(Edge(src, dst))
        return self

    def add_conditional_edge(self, src: str, router: Callable[[dict], str], mapping: Optional[dict] = None) -> "StateGraph":
        self.conditional.append(ConditionalEdge(src, router, mapping or {}))
        return self

    def set_entry(self, name: str) -> "StateGraph":
        self.entry = name
        return self

    def compile(self, graph_id: str = "") -> "Graph":
        if not self.entry:
            raise ValueError("entry node not set")
        return Graph(
            graph_id=graph_id or uuid.uuid4().hex[:8],
            nodes=dict(self.nodes),
            edges=list(self.edges),
            conditional=list(self.conditional),
            entry=self.entry,
            reducers=dict(self.reducers),
        )

    def run(self, initial_state, store, ctx=None, max_supersteps=32, **kw):
        """Sugar: compile-and-run in one call."""
        return self.compile().run(initial_state, store, ctx=ctx, max_supersteps=max_supersteps, **kw)


@dataclass
class GraphResult:
    final_state: dict[str, Any]
    supersteps: int
    stopped_reason: str            # "" | "interrupted" | "error"
    interrupt: Optional[dict[str, Any]] = None
    checkpoint_id: Optional[str] = None
    errors: Optional[list[dict[str, Any]]] = None  # guard拒绝/未知节点等错误记录


class Graph:
    """Runnable Pregel-style graph with super-step checkpointing.

    Execution model:
      each super-step = { barrier-read(state snapshot) → run pending nodes →
      barrier-write(merge all deltas) → checkpoint }.
    Time travel: ``run(resume_from=Checkpoint)`` or ``run(start_from=superstep)``.
    """

    def __init__(
        self,
        graph_id: str,
        nodes: dict[str, Node],
        edges: list[Edge],
        conditional: list[ConditionalEdge],
        entry: str,
        reducers: dict[str, str],
    ) -> None:
        self.graph_id = graph_id
        self.nodes = nodes
        self.edges = edges
        self.conditional = conditional
        self.entry = entry
        self.reducers = reducers
        # guard hook (拍板①：图节点守门) —— 可选注入；注入后每个节点执行前后走守门
        self.guard = None  # Callable[[str, dict, dict], None] -> raises PermissionError

    def _guard_check(self, node_name: str, state: dict, ctx: dict) -> None:
        """Run the injected guard hook before a node executes.

        guard(node_name, state, ctx) 返回 None 放行；抛 PermissionError 则该节点被拒。
        拒绝会记入 result.errors（含 'guard' 标记），不静默放行。
        """
        if self.guard is None:
            return
        self.guard(node_name, state, ctx)

    # -- routing -----------------------------------------------------------
    def _successors(self, node: str, state: dict) -> list[str]:
        succ: list[str] = []
        for e in self.edges:
            if e.src == node and e.dst:
                succ.append(e.dst)
        for c in self.conditional:
            if c.src == node:
                raw = c.router(state)
                resolved = c.mapping.get(raw, raw)
                if resolved and resolved != END:
                    succ.append(resolved)
        return succ

    # -- state merge ---------------------------------------------------------
    def _merge(self, state: dict, deltas: list[tuple[str, dict[str, Any]]]) -> dict:
        merged = dict(state)
        for _, delta in deltas:
            for k, v in delta.items():
                if self.reducers.get(k) == MERGE_APPEND:
                    merged[k] = list(merged.get(k, [])) + list(v) if isinstance(v, list) else list(merged.get(k, [])) + [v]
                else:
                    merged[k] = v
        return merged

    # -- execution -----------------------------------------------------------
    def run(
        self,
        initial_state: dict[str, Any],
        store: CheckpointStore,
        ctx: Optional[dict[str, Any]] = None,
        max_supersteps: int = 32,
        resume_from: Optional[Checkpoint] = None,
        start_from: Optional[int] = None,
        resume_interrupt: bool = False,
    ) -> GraphResult:
        """Execute (or continue/time-travel-resume) the graph.

        resume_from    — replay from a checkpoint object (time travel)
        start_from     — replay from the checkpoint saved at this superstep
        resume_interrupt — False (fresh run at that state) | True (continue
                           past a NodeInterrupt, re-entering the interrupted
                           node unless its payload was edited in the state)
        """
        if resume_from is not None:
            state = dict(resume_from.state)
            superstep = resume_from.superstep
            history = list(resume_from.history)
            pending = list(resume_from.pending_nodes)
        elif start_from is not None:
            cp = store.at_superstep(start_from)
            if cp is None:
                raise ValueError(f"no checkpoint at superstep {start_from}")
            state = dict(cp.state)
            superstep = cp.superstep
            history = list(cp.history)
            pending = list(cp.pending_nodes)
        else:
            state = dict(initial_state)
            superstep = 0
            history: list[dict[str, Any]] = []
            pending = [self.entry]

        ctx = dict(ctx or {})
        ctx.setdefault("graph_id", self.graph_id)

        # initial checkpoint for a fresh run
        if superstep == 0 and not history and not store.load_all():
            cp = Checkpoint(self.graph_id, 0, state, pending, history)
            store.save(cp)

        for _ in range(max_supersteps):
            if not pending:
                cp = Checkpoint(self.graph_id, superstep, state, [], history, status="done")
                store.save(cp)
                return GraphResult(final_state=state, supersteps=superstep, stopped_reason="")

            # ---- barrier READ: everyone sees the same snapshot -------------
            snapshot = dict(state)
            deltas: list[tuple[str, dict[str, Any]]] = []
            errors: list[dict] = []
            interrupted: Optional[NodeInterrupt] = None
            next_round: list[str] = []
            executed: list[str] = []

            for node_name in pending:
                node = self.nodes.get(node_name)
                if node is None:
                    errors.append({"node": node_name, "error": f"unknown node {node_name}"})
                    continue
                try:
                    self._guard_check(node_name, snapshot, ctx)
                    delta = node.fn(snapshot, ctx) or {}
                    deltas.append((node_name, delta))
                    executed.append(node_name)
                except NodeInterrupt as ir:
                    interrupted = ir
                    executed.append(node_name)
                    break  # barrier closes; remaining pending nodes stay pending
                except PermissionError as pe:
                    errors.append({"node": node_name, "guard": True, "error": str(pe)})
                    continue  # 被守门拒绝的节点不执行、不静默

            if interrupted is not None:
                state = self._merge(state, deltas)
                still_pending = [n for n in pending if n not in executed]
                superstep += 1
                cp = Checkpoint(
                    self.graph_id, superstep, state, still_pending or [executed[-1]],
                    history + [{"superstep": superstep, "nodes": executed, "interrupted": True}],
                    status="interrupted",
                    interrupt={"node": executed[-1], "reason": interrupted.reason, "payload": interrupted.payload},
                )
                store.save(cp)
                return GraphResult(
                    final_state=state, supersteps=superstep, stopped_reason="interrupted",
                    interrupt=cp.interrupt, checkpoint_id=cp.checkpoint_id,
                )

            # ---- barrier WRITE: merge deltas, compute next round -----------
            state = self._merge(state, deltas)
            next_round = []
            for node_name in executed:
                next_round.extend(self._successors(node_name, state))
            # dedupe preserving order
            seen = set()
            next_round = [n for n in next_round if not (n in seen or seen.add(n))]
            if not next_round:
                next_round = [n for n in pending if n not in executed]  # advance past terminal nodes

            superstep += 1
            history = history + [{"superstep": superstep, "nodes": executed}]
            cp = Checkpoint(self.graph_id, superstep, state, next_round, history)
            store.save(cp)
            pending = next_round

            if errors:
                return GraphResult(final_state=state, supersteps=superstep, stopped_reason="error", errors=errors)

        cp = Checkpoint(self.graph_id, superstep, state, pending, history, status="error")
        store.save(cp)
        return GraphResult(final_state=state, supersteps=superstep, stopped_reason="error", errors=errors)

    # -- time travel convenience ----------------------------------------------
    def history(self, store: CheckpointStore) -> list[dict[str, Any]]:
        return [
            {"checkpoint_id": cp.checkpoint_id, "superstep": cp.superstep, "status": cp.status,
             "nodes": (cp.history[-1]["nodes"] if cp.history else [])}
            for cp in store.load_all()
        ]
