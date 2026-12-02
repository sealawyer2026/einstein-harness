---
name: 🐛 Bug Report / 缺陷报告
about: Report a reproducible problem in Einstein-Harness / 报告 Einstein-Harness 中可复现的问题
title: "[Bug] "
labels: bug
assignees: ''

---

<!-- English below / 中文在下方 -->

## English

**Environment (required):**
- OS: (e.g. macOS 15 arm64 / Ubuntu 22.04)
- Python version: (e.g. 3.11.4)
- Einstein-Harness version: (output of `python3 -c "import einstein_harness; print(einstein_harness.__version__)"` or the commit hash)
- Optional components in use: (npx / uvx / Docker / Playwright — mark N/A if unused)

**What happened?**
A clear and concise description.

**How to reproduce (required):**
Minimal steps or a code snippet. If it involves the gatekeeper, include the permission tier.

```python
# minimal repro
```

**Expected behavior**

**Actual behavior**

**Evidence (required if available):**
- Relevant lines from the append-only event log / `audit.jsonl` (paste, do not upload screenshots of text)
- Smoke result: `python3 smoke.py` — which items passed/failed

**Checklist:**
- [ ] I searched existing issues / 我搜索过已有 issue
- [ ] Reproducible on the latest main / 最新 main 分支可复现
- [ ] No sensitive data in the report / 报告中不含敏感数据

---

## 中文

**环境（必填）：**
- 操作系统：
- Python 版本：
- Einstein-Harness 版本（或 commit hash）：
- 使用到的可选组件：（npx / uvx / Docker / Playwright，未使用填 N/A）

**发生了什么？**
简要描述问题现象。

**如何复现（必填）：**
最小复现步骤或代码片段。涉及守门层时请注明权限档位（read_only / workspace_write / full）。

```python
# 最小复现代码
```

**期望行为**

**实际行为**

**证据（如有请附上）：**
- 事件链 / audit.jsonl 相关行（粘贴文本即可，不要发截图）
- 冒烟结果：`python3 smoke.py` 哪些项通过/失败

**自检清单：**
- [ ] 已搜索过已有 issue
- [ ] 最新 main 分支可复现
- [ ] 报告中不含敏感数据（密钥/客户数据/内部路径）
