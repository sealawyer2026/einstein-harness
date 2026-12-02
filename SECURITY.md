# Security Policy / 安全策略

> 语言：中文为主，English below。

## 支持的版本 / Supported versions

| 版本 | 支持状态 |
|---|---|
| 0.2.x | ✅ 支持（安全修复只发最新 minor） |
| < 0.2.0 | ❌ 不支持，请升级 |

## 如何报告漏洞 / How to report a vulnerability

**不要开公开 issue。不要在讨论区描述可利用细节。**

请发送邮件至：**security@einstein-os.example**（占位邮箱，正式域名邮箱待接通——占位符会在域名配置完成后替换）

邮件请包含：

1. 受影响组件与版本（commit hash 更佳）
2. 漏洞类别与影响的守门不变量（如：路径逃逸 / 提议≠放行被绕过 / append-only 被修改）
3. 复现步骤或 PoC（可脱敏）
4. 影响评估

**响应承诺：**
- 48 小时内确认收到
- 7 天内给出初步评估（接受 / 不接受 / 需更多信息）
- 修复发布后在 SECURITY-ACKNOWLEDGEMENTS 中致谢（除非你要求匿名）

## 已知安全设计 / Security design overview

EH 的安全模型建立在以下不变量上（详见 DESIGN.md）：

1. **提议 ≠ 放行**：agent 工具调用只是提议，`guard.PolicyGatekeeper` 独立裁决 allow/deny/ask；审批不能覆盖硬 DENY，审批单次有效。
2. **fail-closed**：配置缺失/环境缺失一律拒绝服务，绝不静默放大权限（P0-6 教训）。
3. **append-only**：审计轨迹（audit.jsonl / remote_audit.jsonl / 事件链）只追加不修改——事后无法篡改现场。
4. **沙箱信任边界**：Docker 沙箱非 root(65534) + 无网络 + 资源限额 + 任务结束销毁；缺失时降级 Process 并显式标注 `real=False`。
5. **路径安全**：所有路径判断 resolve 后逐段比对，拒绝兄弟前缀（/ws vs /ws-secret）与 symlink 逃逸。

红队回归测试：`tests/test_guard_redteam.py`（12 条探针，6 P0 + 2 P1 漏洞类别，永远不许再破）。

## 历史致谢 / Acknowledgements

（暂无外部报告。首个合法披露的漏洞报告将在此致谢。）

---

## English

**Please do NOT open public issues for security vulnerabilities.**

Email: **security@einstein-os.example** (placeholder — will be replaced once the domain mailbox is provisioned)

Include: affected component & version (commit hash preferred), vulnerability class & which invariant it breaks, repro steps or sanitized PoC, impact assessment.

**Response targets:** ack within 48h; initial assessment within 7 days; public credit in SECURITY-ACKNOWLEDGEMENTS after the fix ships (unless you prefer anonymity).

**Security model in one paragraph:** tool calls are proposals, an independent gatekeeper decides (proposal ≠ authorization; approvals are single-use and cannot override hard DENY); fail-closed on any missing config; append-only audit trails make tampering detectable; Docker sandboxes run non-root without network and are destroyed on exit (honest `real=False` fallback); all path checks resolve-then-compare per segment, rejecting sibling-prefix and symlink escapes. Red-team regression suite: `tests/test_guard_redteam.py` (12 probes — 6 P0 + 2 P1 classes — must stay blocked forever).
