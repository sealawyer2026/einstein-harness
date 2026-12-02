<div align="center">

# Einstein-Harness

![Einstein-Harness](../assets/banner.png)

**The world's first "organizational" AI agent runtime framework** — 33 smoke tests all green (interfaces 18–24, ecosystem 25–31, channels & compat 32–33), four hard benchmarks with published numbers.

**English** | [中文](README.md)

MIT License · Python ≥ 3.10 · Zero heavy dependencies

</div>

> **One-line pitch:** Every other framework compresses your context *lossily*, treats agents as lone individuals, and asks you to trust their tool calls blindly. Einstein-Harness refuses all three: **lossless compaction, multi-entity organizations, and a proposal-≠-authorization gatekeeper.**
>
> Version 0.3.0 (single source of truth: `VERSION` + `__init__.__version__` + `pyproject.toml`)
> Design doc: `docs/DESIGN-全量合成版.md` (Chinese)
> Red line: we copy **ideas, never code** (Pi / Kosong / OpenHands / Letta / Muse Sentinel / DSH / LangGraph / OpenAI Agents SDK)

---

## The Six-Layer Architecture at a Glance

```
You (the boss, on your phone)
 │  issue goals · steer mid-run · approve/deny · read briefings
 ▼
┌─────────────────────────────────────────────────────────────────┐
│ L5 cockpit/  Command Layer                                       │
│  dashboard.py  Task board: entity status/running tasks/          │
│                approval queue/org pulse → one markdown file      │
│                your phone reads directly                         │
│  remote.py     Four remote verbs: steer / approve / deny /       │
│                cancel (every action logged to remote_audit.jsonl)│
│  briefing.py   Scheduled briefings: bus seq cursor deltas +      │
│                actions/numbers/pitfalls three-part format        │
├─────────────────────────────────────────────────────────────────┤
│ L4 org/ + bus/  Organization Layer (globally unique dimension)   │
│  registry.py   Multi-form entity registry (A-resident/B-team/    │
│                C-endpoint/D-service) + T0 registration law +     │
│                statutory proxy resolution (sector→principal)     │
│  locks.py      Write-lock mutual exclusion + stale deadlock GC   │
│  proxy.py      Statutory proxy scope: locks/errors/external      │
│                collab executed on behalf, fully audited          │
│  events_bus.py Topic pub/sub + JSONL append-only + fanout        │
├─────────────────────────────────────────────────────────────────┤
│ L3 orchestrate/  Orchestration Layer                             │
│  graph.py      Pregel-style StateGraph: super-step barrier +     │
│                per-step checkpoint + time-travel (re-run from    │
│                any checkpoint)                                   │
│  interrupts.py Graph-level human-in-the-loop:                    │
│                pause/inspect/edit/resume                         │
│  modes.py      Handoffs (full transfer) vs Agents-as-tools       │
│                (subtask delegation)                              │
│  parallel.py   Send dynamic parallelism: independent             │
│                trajectories + failure isolation (6,400/s)        │
├─────────────────────────────────────────────────────────────────┤
│ L2 session/ + core/  Runtime                                     │
│  jsonl_session.py  JSONL branching sessions: fork/rollback/      │
│                    subsession                                    │
│  compaction.py     Lossless Compaction Protocol: compression =   │
│                    zero deletion, only add 📎 anchors — full     │
│                    snapshot + anchor index + sampled verify      │
│                    (the only lossless scheme we know of)         │
│  core/loop.py      gather→act→verify minimal kernel (Kosong      │
│                    mechanism/policy separation)                  │
│  core/events.py    Typed Action/Observation event chain,         │
│                    append-only                                   │
│  core/agent.py     Declarative AgentSpec + EchoBackend (offline  │
│                    deterministic)                                │
│  core/tools.py     Typed tool registry + 4 real builtin tools    │
├─────────────────────────────────────────────────────────────────┤
│ L1 Ecosystem Integration (B-path, 0.2.x)                         │
│  mcptools/     MCP tool pool: declarative server_registry.yaml   │
│                stdio (npx/uvx subprocess JSON-RPC) +             │
│                streamable HTTP                                   │
│                Loading ≠ authorization: MCP tools pass the same  │
│                guard three-tier gate                             │
│  browser/      Playwright browser sub-agent: read-only           │
│                (navigate/screenshot/read_dom/read_text) +        │
│                take-over (click/type/press) dual modes;          │
│                selector-injection filtering; every action gated  │
│  sandbox_docker/ Docker sandbox trust boundary: cpus/mem/pids    │
│                limits + network off + non-root + destroy on      │
│                exit; honest Process fallback when docker absent  │
├─────────────────────────────────────────────────────────────────┤
│ L0 memory/  Long-Term Memory Engine                              │
│  tiers.py      Four-tier ladder blocks→files→rag→archival +      │
│                cross-tier promotion                              │
│  memfs.py      Git-ified memory: content-addressed blobs +       │
│                commit history + diff + revert                    │
│                history never shrinks + dual-write backup         │
├─────────────────────────────────────────────────────────────────┤
│ Cross-cutting guard/  Gatekeeper Layer (Muse Sentinel,           │
│                        open-sourced)                             │
│  Proposal ≠ authorization: the agent proposes, an independent  │
│  gatekeeper decides allow/deny/ask                               │
│  Three permission tiers + shell-injection defense + path-escape  │
│  checks + approval cards + audit trail                           │
├─────────────────────────────────────────────────────────────────┤
│ Cross-cutting observe/  Observability Layer                      │
│  tracing.py  trace+span two levels (OpenAI SDK standard)         │
│  replay.py   Trajectory replay/step/fork/compare (DSH ideas)     │
├─────────────────────────────────────────────────────────────────┤
│ interfaces/  Interface Layer five-piece (C-path, 0.2.x)          │
│  acp_server    ACP server: stdio JSON-RPC (agent-client-         │
│                protocol) initialize/session/new/load/prompt +    │
│                update event stream → JetBrains/Zed direct        │
│  wire.py       Wire protocol: soul↔UI event stream (Kimi Wire    │
│                idea); print (human) / json (JSONL) modes +       │
│                seq-cursor replay                                 │
│  multimodal    Image input: base64/path→ImageBlock→message flow; │
│                vision via providers; deterministic placeholder   │
│                fallback without API                              │
│  bundles.py    Bundle→Profile→Patch→Overlay four-level merge     │
│                (DSH idea); plugin=apply(ctx) registering         │
│                tools/skills/AgentSpec; auditable merging         │
│  web_server    Zero-dependency Web UI (http.server :8901):       │
│                board/task/approval pages + JSON API + four verbs │
│  cli.py        eh serve/run/dashboard/install-bundle (pip entry) │
│ Cross-cutting bench/  Benchmark Layer                            │
│  Four hard benchmarks: concurrent sessions / 100k event chain / │
│  50-node graph / 1000-message lossless compaction                │
│  A framework must not become a second black box — performance   │
│  must be measurable too                                          │
├─────────────────────────────────────────────────────────────────┤
│ workload/  Real workload: Writing Crew, 7 agents (L3+L4 joint    │
│            validation SOP)                                       │
│ providers/  Real LLM backends: Zhipu / DeepSeek / OpenAI-        │
│            compatible layer                                      │
└─────────────────────────────────────────────────────────────────┘
```

## Capability Matrix

| Layer | Module | Core claim | Smoke |
|---|---|---|---|
| L5 Command | `cockpit/` | Boss one-screen overview + four-verb remote + scheduled briefings | #16 |
| L4 Organization | `org/` `bus/` | Multi-form entity registry + write locks + statutory proxy + event bus | #13 #14 #15 |
| L3 Orchestration | `orchestrate/` | Checkpoint graph + time-travel + dual orchestration modes + Send parallel | #9 #10 #11 |
| L2 Runtime | `session/` `core/` | Branching sessions + **lossless compaction** + minimal kernel | #2 #4 #5 |
| L0 Memory | `memory/` | Four-tier ladder + git-ified MemFS + dual-write backup | #6 #7 |
| Gatekeeper | `guard/` | Proposal ≠ authorization + three tiers + approval cards | #3 #8 |
| Observability | `observe/` | trace/span + trajectory replay & fork | #12 |
| Benchmarks | `bench/` | Four hard numbers, no black box | #17 |

## Requirements

| Item | Requirement | Notes |
|---|---|---|
| Python | >= 3.10 | The only hard requirement |
| OS | macOS / Linux / Windows / HarmonyOS PC* | Pure Python, identical behavior everywhere |
| Packages | pyyaml, pydantic | Pure Python, no C extensions, pip-installable on all platforms |

**Optional enhancements** (graceful degradation when missing; core is 100% functional without them):
- **Node.js + npx** — stdio MCP servers (e.g. the official filesystem server)
- **uvx** — fetch-type MCP servers
- **Docker** — container sandbox execution (falls back to local Process sandbox with honest `degraded=True` flag)
- **Playwright + Chromium** — browser sub-agent

**Windows note:** use PowerShell or WSL; all path handling uses `pathlib`/`tempfile`, no Unix-only hardcoding.

**HarmonyOS:** HarmonyOS PCs (with a Python 3.10+ runtime) install directly (pending on-device verification; ARM64 pure-Python compatibility is extremely high). HarmonyOS phones/tablets use **server mode** — EH runs in the cloud or on a PC, and the device connects remotely via the Web UI (:8901) or the ACP protocol (natively supported).

## Quickstart

```bash
cd einstein-harness (this repo)
python3 smoke.py                   # 28+ smoke checks, all green = healthy (<60s)
python3 -m bench.bench             # standard benchmarks, emits a markdown report
python3 -m bench.bench --quick     # quick tier (same as embedded in smoke)
python3 -m pytest tests/ -q        # 43 unit tests
python3 workload/run_crew_demo.py  # run the Writing Crew on real LLMs (needs API key)
```

Or install from source:

```bash
pip install -e .
eh run "outline the launch event" --echo   # offline deterministic demo
eh dashboard --tasks tasks.jsonl           # markdown task board
```

### MCP Tool Pool: two-minute integration (ecosystem B-path)

```bash
mkdir -p /tmp/einstein-mcp-ws && echo hello > /tmp/einstein-mcp-ws/a.txt
cd einstein-harness (this repo)
python3 -m mcptools.client list --registry mcptools/server_registry.yaml
# → filesystem: 16 tools -> read_file, read_text_file, … (npx actually launches the official server)
python3 -m mcptools.client call --registry mcptools/server_registry.yaml \
    filesystem read_text_file '{"path": "/tmp/einstein-mcp-ws/a.txt"}'
# → hello
# Discipline: loading ≠ authorization — every mcp__* tool carries a danger flag
# and goes through the same guard three-tier gate
```

### Browser Sub-agent / Docker Sandbox (ecosystem B-path)

```python
import sys; sys.path.insert(0, ".")
from core.tools import Toolbox
from browser import BrowserAgent
from sandbox_docker import create_sandbox

box = Toolbox()
with BrowserAgent(box, artifacts_dir="/tmp/shots", mode="take_over") as ba:  # drop take_over for read-only
    box.call("navigate", {"url": "https://example.com"})
    print(box.call("screenshot", {"label": "demo"}).content)   # PNG on disk, path returned

prov, real, why = create_sandbox()      # honest degradation (real=False) if docker is unavailable
h = prov.start(image="alpine:latest", cpus=0.5, memory_mb=128)
print(prov.exec(h, "echo hi && id -u").stdout)   # non-root, no network, destroyable
prov.stop(h)
```

### 30 lines: task → gatekeeper ASK → boss approves → board + briefing

```python
import sys; sys.path.insert(0, ".")
from core.agent import Agent, AgentSpec, EchoBackend
from core.loop import AgentLoop
from core.tools import default_toolbox
from core.events import EventLog
from guard.permissions import PermissionPolicy
from guard.gatekeeper import PolicyGatekeeper
from cockpit.dashboard import TaskBoard, TaskRecord, CockpitDashboard
from cockpit.remote import RemoteControl

tasks = TaskBoard("/tmp/demo/runs.jsonl")
tasks.upsert(TaskRecord(task_id="t-1", title="write final draft", status="running"))
gate = PolicyGatekeeper(PermissionPolicy.read_only(), audit_path="/tmp/demo/audit.jsonl")
agent = Agent(spec=AgentSpec(name="wenxin", instructions="write", include_tools=("write_file",)),
              backend=EchoBackend([{"tool_calls": [{"name": "write_file",
                  "arguments": {"path": "/tmp/demo/final.md", "content": "final"}}]}]),
              toolbox=default_toolbox(), workspace="/tmp/demo")
loop = AgentLoop(agent, EventLog("/tmp/demo/t.jsonl"), gate=gate)
r = loop.run("deliver the final draft")   # → paused_ask (gatekeeper intercepts)
tasks.upsert(TaskRecord(task_id="t-1", title="write final draft", status="paused_ask",
                        pending_action_id=r.pending_action_id, pending_reason="write needs approval"))
print(CockpitDashboard(tasks).render_board())   # the boss sees the approval card on their phone
remote = RemoteControl(tasks, audit_path="/tmp/demo/remote_audit.jsonl", loops={"t-1": loop})
remote.approve("t-1")                      # the boss taps "approve" on their phone
loop.resume()                              # the action executes, the file lands
tasks.upsert(TaskRecord(task_id="t-1", title="write final draft", status="done", detail="delivered"))
```

## Benchmarks (2026-12-02 · macOS arm64 · CPython 3.15.2 · standard tier)

| Benchmark | Scale | Result | Takeaway |
|---|---|---|---|
| B1 Concurrent sessions | 10 sessions running full loops simultaneously | **0.009s** total, **1,140 sessions/s**, all results correct | Scheduling overhead negligible; the bottleneck is the model, not the harness |
| B2 Event-chain throughput | 100,000 append-only event writes | Write **25,826 events/s**, replay **313,365 events/s**, 17.67MB log | Full-trajectory audit costs ≈ **39µs/event** |
| B3 Large graph execution | 50-node serial graph × 5 rounds | **17,323 super-steps/s**, checkpoint amplification only **1.04×**, 0.058ms/step | Per-step checkpointing is nearly free |
| B4 Lossless compaction | 1,000 messages | Compaction **786k messages/s**, anchor-index ratio **0.263**, 10 sampled anchors **zero mismatches**, byte conservation ✅ | The lossless claim scales: 26% index size buys 100% recoverability |

> The quick tier (embedded in smoke #17) passes all four as well. Full report: `bench/压测报告-20261202.md` (Chinese).
> Single-machine reference values; the orders of magnitude and ratios are the point.

## How It Compares (why we say "globally unique")

| Dimension | LangGraph | OpenAI Agents SDK | DSH (Coze) | Letta | Manus | **Einstein-Harness** |
|---|---|---|---|---|---|---|
| Compaction | lossy summary | server-side lossy | lossy pipeline | lossy | lossy compact | **zero deletion + 📎 anchors (only lossless)** |
| Organization | none | none | multi-agent canvas | monolithic memory | project spaces | **multi-form entity registry + statutory proxy + write locks** |
| Gatekeeping | none built-in | parallel guardrails | permission templates | none | externalized engineering | **Sentinel proposal≠authorization + approval cards** |
| Memory | none built-in | memory tool | variable slots | four-tier ladder (cloud) | filesystem | **four-tier ladder + git-ified local MemFS + dual-write** |
| Human control | interrupts | none | approval nodes | none | manual takeover | **L5 four-verb phone remote + briefings** |
| Audit | checkpoints | tracing | trajectory replay | internal state | task replay | **append-only event chain + lossless compaction = fully recoverable trajectories** |
| License | MIT | MIT | proprietary | proprietary cloud | proprietary | **MIT** |

## Core Invariants (design philosophy, engineering-ized)

1. **Append-only event chains** — no record is ever modified or deleted; audit/replay/fork come for free.
2. **Lossless compaction** — full snapshot first, context replaced by 📎 anchors only; one hop recovers the original text; sampled verification is machine-executed.
3. **Proposal ≠ authorization** — the agent proposes actions, an independent gatekeeper decides allow/deny/ask; ASK lands on an approval card, the boss decides from their phone.
4. **Zero memory loss** — four-tier promotion never rewrites history; MemFS revert adds a new commit; dual-write backup as the bottom line.
5. **Mechanism/policy separation** — the loop contains no business policy; gatekeeping, permissions, orchestration strategies are all hot-swappable.
6. **The boss stays in the loop** — the L5 board is a read-only projection; the four verbs are the only write path; every intervention is audited.

## Real-World Validation

These aren't demos — they're production runs documented in [docs/CASE-STUDIES.md](CASE-STUDIES.md):

1. **Writing Crew (7 agents):** serial main chain + targeted repair loops + a final-gate veto. Two evenings, a 20-chapter 33,184-character novel, **zero hits on AI-content detectors**.
2. **Compliance copilot:** Sentinel gate + three permission tiers + approval cards. **12 red-team attacks (6 P0 + 2 P1 classes), all locked out.**
3. **Lossless compaction at scale:** 1,000-message anchor index at **26% size, 100% recoverable**, verified by seven stress scenarios.

## Directory Structure

```
einstein-harness/
├── core/            # L2 kernel: loop/events/agent/tools
├── session/         # L2 runtime: branching sessions + lossless compaction
├── memory/          # L0 memory: four-tier ladder + MemFS
├── guard/           # cross-cutting gatekeeper: policy gate + LLM gate + approval cards
├── orchestrate/     # L3 orchestration: graph + interrupts + dual modes + parallel
├── observe/         # cross-cutting observability: tracing + trajectory replay
├── org/ + bus/      # L4 organization: registry/locks/proxy + event bus
├── cockpit/         # L5 command: board + four-verb remote + briefings
├── bench/           # benchmarks: four hard numbers + report generator
├── workload/        # real workload: Writing Crew, 7 agents
├── mcptools/        # L1 ecosystem: MCP tool pool (stdio + streamable HTTP, loading≠authorization)
├── browser/         # L1 ecosystem: Playwright browser sub-agent (read-only/take-over)
├── sandbox_docker/  # L1 ecosystem: Docker sandbox trust boundary (honest Process fallback)
├── providers/       # real LLM backends (Zhipu/DeepSeek/OpenAI-compatible)
├── interfaces/      # interface layer: ACP server/Wire/multimodal/bundles/WebUI/CLI
├── tests/           # pytest unit tests (43, incl. red-team regression suite)
├── smoke.py         # 31 smoke checks (exit 0 = all green)
└── DESIGN.md        # design decision records (ADR-style)
```

## Roadmap

- ✅ D2–D3: L2 runtime + L0 memory v0 (round 1)
- ✅ D4–D5: cross-cutting gatekeeper + observability + L3 orchestration (round 2)
- ✅ D6–D7: L4 organization + Writing Crew real workload (round 3)
- ✅ Round 4: L5 command layer + hard benchmarks + documentation
- ✅ 0.2.0 (C-path): interface five-piece — ACP server / Wire protocol / multimodal / Bundle four-level merge / WebUI + pip packaging (eh CLI)
- ✅ 0.2.1 (B-path): ecosystem three-piece — mcptools MCP pool (stdio+streamable HTTP) / browser Playwright sub-agent / sandbox_docker Docker sandbox (honest degradation)
- ✅ 0.2.2: scheduler hardening + Send parallel + CodeAct (AST-whitelist) + red-team regression suite
- ⏭ Next: scheduler+parallel pool consolidation, A2A remote entities, OTel export, Scheduled Dreaming

## Contributing

Issues and PRs welcome — see [CONTRIBUTING.md](../CONTRIBUTING.md). For security vulnerabilities, please follow [SECURITY.md](../SECURITY.md) (do not open public issues for exploitable findings).

## License

MIT — see [LICENSE](../LICENSE).
