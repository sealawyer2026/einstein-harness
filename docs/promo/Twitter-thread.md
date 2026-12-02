# Twitter/X 英文推文 5 条（短稿）

> 发布建议：①③④可连发成 thread；②⑤独立发，间隔 2h+。每条 ≤280 字符（已校）。
> 数字全部来自 docs/CASE-STUDIES.md，不虚报。

---

## 推文 1（主钩子：无损压缩）

> Every agent framework compacts context the same way: model writes a summary, details die.
>
> We built the opposite: compaction = zero deletion, only add pointers 📎
>
> 1,000 messages → 26% index size, 100% recoverable, byte-verified.
>
> MIT, pure Python: github.com/sealawyer2026/einstein-harness

## 推文 2（钩子：红队自查）

> Before open-sourcing our agent runtime, we red-teamed our own gatekeeper. Got through 8 times:
>
> • newline smuggling under read-only
> • sibling-prefix path escapes ("/ws" vs "/ws-secret/")
> • silent degrade to write-anywhere
> • approval replay
>
> All frozen as regression tests. 12 probes, 0 get through today.

## 推文 3（钩子：组织化是缺的维度）

> Multi-agent frameworks give you individuals. Real orgs need: registration law, write locks, statutory proxies.
>
> In Einstein-Harness, an unregistered entity is rejected at construction. Cross-entity collab requires both parties in the registry. Every proxy action is audited.
>
> The missing dimension.

## 推文 4（钩子：真实产出）

> Proof over benchmarks: a 7-agent pipeline (serial chain + targeted repair loops + an independent final-gate VETO) wrote a 20-chapter, 33k-character novel in two evenings.
>
> AI-content detectors: 0 hits across the book. Plot consistency: 59 storylines, 0 defects.
>
> Orchestration open-sourced under workload/.

## 推文 5（钩子：可验证性邀请）

> "31 smoke checks, 43 unit tests, 4 hard benchmarks, all green in 60 seconds" — we're tired of agent frameworks you can't verify.
>
> Run `python3 smoke.py` yourself. Exit 0 = healthy. No API key needed (deterministic offline backend).
>
> github.com/sealawyer2026/einstein-harness — MIT. Come break it.

---

## 发布纪律（自己看，不发）

- 不买量不互推；被质疑优先回复带数据的原推
- 推文 2 的红队细节最易引发技术讨论，适合 hacker news 发帖后 2h 跟进
- 任何推文被指出数据错误：立即核实，错了就 correction 置顶，不删推
- repo 链接统一用 github.com/sealawyer2026/einstein-harness（不带 utm，HN 文化反感 tracking）
