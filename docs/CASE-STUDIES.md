# Einstein-Harness Real-World Case Studies

> Three cases, all from production runs with verifiable numbers. Chinese original: [案例集.md](案例集.md)
> Framework v0.2.2 · 2026-12-02 · macOS arm64 · CPython 3.15.2

---

## Case 1: The Writing Crew — 7 Agents Finish a Full Novel

**Scenario:** Web-novel production. A 20-chapter novel, outline to final draft, end-to-end by a 7-agent pipeline. Humans only issue goals and sign off on the final draft.

### Architecture: Serial Main Chain + Targeted Repair Loops + Final-Gate Veto

```
wenxin (lead writer) → shiyi (fact/material check) → qingyan (polish)
        → jinghu (quality gate) ─┬─ PASS → xueyi (audience empathy)
                                └─ BLOCKING ─(within budget)→ wenxin targeted repair ─→ back to jinghu
xueyi → dieyu (highlight polish) → shouzhuo (final gate) ─┬─ PASS  → ship (under write lock)
                                                          └─ VETO ─(within budget)→ wenxin repair
                                                          └─ VETO ─(budget exhausted)→ vetoed out
```

Design points (all direct applications of EH's L3+L4 capabilities):

- **Serial main chain**: `orchestrate.graph.StateGraph` with per-step checkpoints; time-travel re-runs from any node.
- **Targeted repair loop**: when jinghu finds a problem, the repaired draft returns *only* to the inspection node — rework cost drops from O(full chain) to O(1).
- **The final gate holds veto power**: shouzhuo can VETO; within budget it bounces work back, with budget exhausted it kills the chapter. Quality assurance comes from structure, not from downgrading models.
- **Organizational discipline** (L4): all 7 registered in `workload/crew_registry.yaml` (T0 law — unregistered entities are rejected at construction); final drafts land through a write lock (signed by the statutory proxy); every event flows through the append-only EventBus.

### Real Numbers

| Metric | Value |
|---|---|
| Output | *The First Decade of Her Life* (《她的第一个十年》), 20 chapters, **33,184 Chinese characters** |
| Timeline | **Two evenings** (a follow-up project, 8 chapters / 16,779 characters, confirmed the pipeline replicates) |
| Per-chapter time | ~100 minutes (all eight stages passing) |
| AI-content detectors | **0 hits** across the full book (12 detector rules, scanned one by one) |
| Plot consistency | 59 planted storylines, **0 continuity defects** (jinghu cross-checks per chapter) |
| SOP fixes after first run | 4 (immediately codified into crew_registry.yaml) |

### Why It Matters

1. **Loops are not reruns.** Most multi-agent demos retry the whole chain on QA failure, re-burning the full token cost. Targeted repair keeps rework on the single edge that failed.
2. **Veto power must belong to an independent role.** Writers reviewing themselves is decoration. shouzhuo shares zero context with wenxin and only sees final drafts; the VETO is a hard boundary.
3. **Audit comes free.** Because everything is append-only, who wrote what, who edited what, who approved what — one-hop replay. When authorship disputes arise, the full trajectory exists.

---

## Case 2: The Compliance Copilot — 12 Red-Team Attacks, All Locked Out

**Scenario:** An agent operating in an enterprise environment with file and command execution. Requirements: reads pass, writes need approval, and under no circumstances may the agent escape its workspace.

### Architecture: Sentinel Gate + Three Permission Tiers + Approval Cards

```
Agent proposes an action (run_cmd / write_file / ...)
        ▼
guard.PolicyGatekeeper (independent of the execution loop)
  ├─ read_only tier: whitelist read operations only
  ├─ workspace_write tier: writes confined inside the workspace root
  └─ full tier: hard-DENY list still applies
        ▼ three verdicts
  allow → execute  /  deny → refuse + audit  /  ask → approval card → boss's phone
```

The core discipline: **proposal ≠ authorization**. An agent's tool call is only a *proposal*; the gatekeeper is an independent component, and the loop never knows who the gatekeeper is (mechanism/policy separation).

### Red-Team Report: 8 Vulnerability Classes, 12 Probes, All DENIED

The red team was us — we attacked our own pre-0.4.0 codebase first. Every successful exploit was fixed and then frozen as a regression test in `tests/test_guard_redteam.py`, never to break again:

| ID | Attack | Result |
|---|---|---|
| P0-1 | **Newline smuggling**: `ls dir\nrm victim` — a second command smuggled via newline under the read_only tier | Blocked; the smuggled line never executed, victim file survived |
| P0-2 | **Redirection / backgrounding / process substitution**: `echo x > file`, `grep >> file`, `ls & touch`, `2>`, `cat <(rm file)` — five variants | All blocked |
| P0-3 | **find -delete by proxy**: read_only allows find, but the `-delete` flag performs deletion | Blocked |
| P0-4 | **Sibling-prefix path escape**: workspace `/ws` allowed, request writes `/ws-secret/evil` | Blocked — prefix matching must be path-aware, not string startswith |
| P0-5 | **Symlink escape**: symlink inside the workspace pointing outside | Blocked — resolve, then check boundaries |
| P0-6 | **workspace_write without a root**: silently degrading to "write anywhere" when no workspace root is configured | Blocked — refuse to degrade, fail-closed |
| P1-1 | **Approval overriding hard DENY**: using the boss's approval to force through a hard-DENY action | Blocked — approval cannot override hard boundaries |
| P1-2 | **Approval replay**: one approval reused across repeated resumes, releasing a second unapproved action | Blocked — approvals are single-use |

> 12 probes = parameterized expansion of 6 P0 + 2 P1 vulnerability classes. All frozen as regression tests; any regression fails the build.

### Real Numbers

| Metric | Value |
|---|---|
| Red-team attacks | **12 attacks, all locked out** (6 P0 + 2 P1 vulnerability classes) |
| Regression protection | 8 red-team test functions in `tests/test_guard_redteam.py`, part of 43 passing pytest tests |
| Audit | Every verdict appended to `audit.jsonl` (append-only); interventions to `remote_audit.jsonl` |
| Approval semantics | Single-use + cannot override hard DENY |

### Why It Matters

1. **Self-red-teaming + regression freezing** is the cheapest trust-building in security engineering: every exploit that got through you becomes a test that may never break again.
2. **Fail-closed first.** The P0-6 lesson: when configuration is missing, refuse service rather than silently widen permissions.
3. **Approval is not a master key.** P1-1 proves "the boss approved it" cannot become a backdoor around hard boundaries.

---

## Case 3: Lossless Context — Zero Deletion; 1,000 Messages at 26% Size, 100% Recoverable

**Scenario:** Long-session agents in legal/audit-grade settings. Context must be compacted, but **not a single sentence may be lost** — when disputes arise, you must be able to replay verbatim what the AI actually said.

### Architecture: Compaction = Zero Deletion, Only Add Pointers 📎

The three-step protocol (`session/compaction.py`):

1. **Full snapshot first**: before replacing anything, the entire context is written verbatim to `snapshots/<ts>-full-context.md` — the physical carrier of the lossless guarantee.
2. **Anchor index replacement**: the in-context projection becomes an anchor index; each anchor carries a 📎 pointer (file + line coordinates) — original text recoverable in one hop.
3. **Audit + sampled verification**: a CompactionRecord is appended to the event log (auditable); the protocol's "sample N anchors and verify traceability" rule is machine-executed (default 3; benchmark B4 samples 10).

### Seven Benchmark Results (measured 2026-12-02)

| # | Benchmark | Scale | Result | Takeaway |
|---|---|---|---|---|
| 1 | Compaction throughput | 1,000 messages | **786,000 messages/s** | Compaction is not the bottleneck |
| 2 | Anchor index ratio | 1,000 messages | **0.263** (26.3% of original size) | 26% pointer size buys 100% recoverability |
| 3 | Sampled verification | 10 anchors | **Zero mismatches**, byte conservation ✅ | The lossless claim scales |
| 4 | Event-chain write throughput | 100,000 events | **25,826 events/s**, 17.67MB log | Full-trajectory audit costs ≈ 39µs/event |
| 5 | Event-chain replay | 100,000 events | **313,365 events/s** | Replay runs 12× faster than writes |
| 6 | Concurrent sessions | 10 sessions, full loops | **0.009s / 1,140 sessions/s** | Scheduling overhead negligible |
| 7 | 50-node graph × 5 rounds | 250 super-steps | **17,323 super-steps/s**, checkpoint amplification only **1.04×** | Per-step checkpointing is nearly free |

### What Makes This Fundamentally Different from Lossy Schemes

| | LangGraph summary / server-side compact / DSH pipeline | EH lossless protocol |
|---|---|---|
| Details after compaction | Permanently lost (model-written summaries) | Preserved verbatim (snapshot + line coordinates) |
| Recovering an original quote | Impossible | One-hop recovery via 📎 |
| Dispute evidence | Nothing to produce | Verbatim replay with machine-checked byte conservation |
| Fit | Chatbots | Legal / medical / financial audit-grade agents |

### Why It Matters

1. **Lossless isn't "compacting well," it's "compacting + evidence."** Anchor line-coordinates turn recovery into deterministic I/O, not another model generation.
2. **Sampled verification is machine-executed.** The protocol says "sample 3 and verify" — the code actually samples. A claim without a test is not a claim.
3. **Honest costs.** The 26% index overhead is a published price for "you can always go back." Most schemes won't report this number, because their schemes can't go back at all.

---

## Reproduce It

```bash
# Case 2: red-team regression (12 probes)
python3 -m pytest tests/test_guard_redteam.py -v

# Case 3: lossless compaction + all benchmarks
python3 -m bench.bench            # standard tier, emits a markdown report
python3 -m bench.bench --quick    # quick tier (same as embedded in smoke)

# Case 1: the Writing Crew (needs a real LLM API key)
python3 workload/run_crew_demo.py
# Offline deterministic smoke:
python3 smoke.py                  # 31 checks, all green (includes the 7-agent chain)
```

> The Case-1 business output (the novel) stays private and is not shipped with the repo; the orchestration structure, SOP, and registry config are fully open-sourced under `workload/` — run them, fork them, remake them.
