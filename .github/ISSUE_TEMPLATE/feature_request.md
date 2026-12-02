---
name: ✨ Feature Request / 功能建议
about: Suggest an idea for Einstein-Harness / 为 Einstein-Harness 提出改进建议
title: "[Feature] "
labels: enhancement
assignees: ''

---

<!-- English below / 中文在下方 -->

## English

**Problem to solve**
What are you trying to do? Which layer (L0 memory / L1 ecosystem / L2 runtime / L3 orchestration / L4 organization / L5 command / guard / observe / interfaces) does it concern?

**Proposed solution**
What should happen, concretely?

**Alternatives considered**
Other frameworks, workarounds, or configs you tried.

**Design-fit check (important):**
EH has non-negotiable invariants — does your proposal conflict with any?
- [ ] Append-only event chains (nothing is modified or deleted)
- [ ] Lossless compaction (zero deletion, anchors only)
- [ ] Proposal ≠ authorization (independent gatekeeper)
- [ ] Mechanism/policy separation (no business policy in the kernel)
- [ ] Honest degradation (missing optional deps are declared, never silently skipped)

If it conflicts, explain why the invariant should evolve (ADR required) or expect a polite no.

**Willingness to contribute:**
- [ ] I can submit a PR / 我可以提交 PR
- [ ] I can help test / 我可以帮忙测试

---

## 中文

**要解决的问题**
你想完成什么？涉及哪一层（L0 记忆 / L1 生态 / L2 运行时 / L3 编排 / L4 组织 / L5 指挥 / 守门 / 观测 / 接口层）？

**建议方案**
具体期望的行为是什么？

**已考虑的替代方案**
试过的其他框架、变通方法或配置。

**设计契合度自检（重要）：**
EH 有不可协商的核心不变量——你的提案是否与之冲突？
- [ ] 事件链 append-only（任何记录不修改不删除）
- [ ] 压缩无损（零删除，只加锚点）
- [ ] 提议 ≠ 放行（独立守门）
- [ ] 机制/策略分离（内核不含业务策略）
- [ ] 诚实降级（可选依赖缺失必须显式声明，绝不静默跳过）

如与不变量冲突，请说明该不变量为何应当演进（需要 ADR），否则大概率会被礼貌拒绝。

**贡献意愿：**
- [ ] 我可以提交 PR
- [ ] 我可以帮忙测试
