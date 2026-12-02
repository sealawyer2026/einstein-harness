# Contributing to Einstein-Harness / 参与贡献

> 语言：中文为主，英文说明在每节末尾。Language: Chinese-first, English summary at the end of each section.

感谢关注 Einstein-Harness（EH）。这是一个 7 天内从零到开源的新框架——架构主张是认真的，工程成熟度还在幼儿期，所以你们的 issue 和 PR 比什么都珍贵。

## 开发环境 / Setup

```bash
git clone https://github.com/sealawyer2026/einstein-harness.git
cd einstein-harness
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
python3 smoke.py          # 33 项冒烟，<90s，exit 0 = 全绿（必须）
python3 -m pytest tests/ -q   # 66 项单元测试（必须）
```

**唯一硬性依赖：Python ≥ 3.10**。可选增强（npx/uvx/Docker/Playwright）缺失时框架诚实降级——你的测试环境没有它们完全不影响贡献核心代码。

## 不可协商的core不变量 / Non-negotiable invariants

任何 PR 若与以下不变量冲突，需要先开 issue 讨论并附 ADR，否则会被拒绝：

1. **事件链 append-only**——任何记录不修改不删除。
2. **压缩无损**——零删除，只加 📎 锚点；全量快照先行。
3. **提议 ≠ 放行**——守门独立于执行回路，审批不能覆盖硬 DENY。
4. **记忆零丢失**——历史只增不减；revert 也是新增提交。
5. **机制/策略分离**——内核不含业务策略。
6. **诚实降级**——可选依赖缺失必须显式声明（`real=False` / SKIP-DEGRADED），绝不静默变绿。

## 提交规范 / Commit conventions

格式：`<type>: <subject>`，中文 subject 可。

- `feat:` 新功能（须带冒烟或 pytest 覆盖）
- `fix:` 缺陷修复（若源于漏洞，请同时加红队回归测试）
- `test:` 只动测试
- `docs:` 文档
- `refactor:` 重构（不改行为，冒烟全绿是验收线）
- `bench:` 压测/性能

一个 PR 一个主题。大重构拆系列 PR。

## 安全漏洞 / Security issues

**不要开公开 issue。** 见 [SECURITY.md](SECURITY.md)。

## PR 验收线 / What we check

1. `python3 smoke.py` 33/33 全绿
2. `python3 -m pytest tests/ -q` 66+ 全过
3. 新功能有测试；修 bug 的 PR 必须先有"能复现 bug 的失败测试"
4. append-only 纪律：不出现任何"修改历史记录"的代码路径
5. 主张落测试：README 里的每个数字，bench 里要有对应产出

## 红队贡献特别通道 / Red-team contributions

我们尤其欢迎攻击性测试贡献：如果你在守门层（`guard/`）、沙箱（`sandbox_docker/`）、MCP 工具池（`mcptools/`）、浏览器子代理（`browser/`）里打穿了任何边界：

1. 不要公开可利用细节（走 SECURITY.md）
2. 修复合并后，欢迎提交"脱敏后的攻击手法 + 回归测试"——参考 `tests/test_guard_redteam.py` 的 P0-1~P0-6/P1-1~P1-2 格式

你的 GitHub ID 会出现在贡献者列表和案例集里。

## English summary

- **Setup:** Python ≥ 3.10, `pip install -e .`, `python3 smoke.py` (33 checks) + `pytest` (66 tests) must pass.
- **Invariants:** append-only events, lossless compaction, proposal≠authorization, zero memory loss, mechanism/policy separation, honest degradation. PRs violating these need an ADR discussion first.
- **Commits:** `<type>: <subject>` (feat/fix/test/docs/refactor/bench), one topic per PR.
- **Security:** never open public issues for vulnerabilities — see SECURITY.md. After a fix lands, sanitized exploit write-ups + regression tests are very welcome (see tests/test_guard_redteam.py for the format).
- **Acceptance:** all green smoke + pytest; bug fixes come with a failing-test-first; no code path may modify history records; every README claim maps to a benchmark.
