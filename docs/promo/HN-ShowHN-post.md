# Show HN: Einstein-Harness – Open-source agent runtime with lossless context compaction and an org layer

> 英文稿（发布版）。提交标题见下，正文即首评（first comment）风格——HN 规矩：作者把补充信息放首评。
> 中文长文版：docs/promo/知乎长文.md

---

## 提交标题（三选一，推荐 A）

**A.** `Show HN: Einstein-Harness – Agent runtime with lossless context compaction (zero deletion)`

**B.** `Show HN: I built an "organizational" agent runtime – lossless compaction, gatekeeper, 7-agent writing crew`

**C.** `Einstein-Harness (MIT): an agent framework where compaction never loses a byte`

> 标题原则：一个硬钩子（lossless / zero deletion）+ 一个身份词（organizational）。不堆形容词。

---

## 首评（正文）

Hi HN! We built Einstein-Harness (EH): a Python agent runtime built on a claim you rarely see — **context compaction with zero deletion**.

**The problem:** Every mainstream framework (LangGraph, OpenAI Agents SDK, Letta, …) compacts context via model-written summaries. Details are permanently gone. Fine for chatbots; disqualifying for legal/medical/financial agents, where "what exactly did the AI say" must be replayable verbatim.

**Our approach — compaction = zero deletion, only add pointers:**

1. Before replacing anything, the full context is snapshotted verbatim to disk (the lossless guarantee)
2. The in-context projection becomes an anchor index — every anchor carries a file + line coordinate (📎), original text recoverable in one hop
3. Sampled verification is machine-executed (sample 3 by default; our benchmark samples 10)

Benchmark (1,000 messages): compaction at 786k msg/s, anchor index at **26% of original size, 100% recoverable**, byte conservation verified. Full report + reproduce commands in the repo.

**The second hook — an organization layer.** Other frameworks treat agents as individuals. EH ships an org layer with:

- A multi-form entity registry (unregistered entities are rejected at construction — a "T0 law")
- Write-lock mutual exclusion with stale-deadlock GC
- Statutory proxying: sector agents act through a principal, fully audited

**The third hook — proposal ≠ authorization.** Tool calls are proposals; an independent gatekeeper decides allow/deny/ask. "ask" lands as an approval card on your phone (four verbs: steer/approve/deny/cancel, all audited). Before open-sourcing we red-teamed our own gatekeeper and got through 8 times — newline smuggling under read-only, sibling-prefix path escapes, silent degradation to write-anywhere, approval replay. All fixed and frozen as regression tests (`tests/test_guard_redteam.py`); 12 probes stay locked today.

**Honest limits:** EH is 7 days old. The architecture is real and benchmarked, but ecosystem maturity is nowhere near LangGraph et al. We're open-sourcing precisely to get beaten up by real users. Don't bet critical workloads on it yet — run `python3 smoke.py` (31 checks, <60s) and decide.

**Also validated in production, not just benchmarks:** a 7-agent "writing crew" (serial chain + targeted repair loops + an independent final-gate veto) finished a 20-chapter, 33k-character novel in two evenings, zero hits on AI-content detectors. The orchestration/SOP/registry are open-sourced under `workload/` (the novel itself is commercial and stays private).

Repo (MIT, pure Python ≥3.10, only pyyaml+pydantic): https://github.com/sealawyer2026/einstein-harness

Case studies with real numbers: docs/CASE-STUDIES.md
Design decisions (ADR-style, includes rejected alternatives): DESIGN.md

Ask us anything — especially about the red-team P0s (newline smuggling is a fun one) or why we think lossy compaction is the industry's silent footgun.

---

## 发布注意（自己看，不发）

- **时间**：周二~周四上午（美东）发，避开周末；Show HN 避开与其他大新闻撞车
- **首评纪律**：发布后 30 分钟内守评论区，回复要带具体数字/代码，不虚
- **自踩预备**：肯定有人问"26% 索引体积是不是浪费"——答：明码标价换 100% 可恢复，有损方案不报这个数是因为根本回不去
- **预备 Q2**："为什么不用 MCP 直接做？"——EH 的 mcptools 就是 MCP 客户端池，加载≠放行，同走守门；EH 是运行时不是协议
- **预备 Q3**："7 天写完是不是 AI 生成代码？"——如实答：AI 辅助开发，全部决策有 ADR 记录，测试 74 项（31 冒烟+43 pytest）全绿可复核
- 不刷票，不互推，被踩就认
