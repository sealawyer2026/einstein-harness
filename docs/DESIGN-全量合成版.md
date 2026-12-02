# Einstein-Harness 设计文档 v1.4（全量合成版）

> 定位：全球首个「组织化」AI 智能体运行框架——集全世界最能打框架的全部优点 + Einstein-OS 独有四件套。
> 老板令（2026-12-02 [permanent]）：集所有优点打造，不做阉割版；48 小时第一要务。
> 研究基础：15+ 框架官方文档/源码级深挖（见研究报告-01~04），零删除全收录。

## 0. 设计哲学（五条铁律）
1. **框架对输出的影响与模型本身不相上下，甚至更大**（Pi/OpenCode/Hermes/OpenClaw 图解结论）——框架值得自研。
2. **Harness = 约束 + 验证 + 组织**（蚂蚁 AiWork 实证：40 万行 Rust 项目缺陷率 20%+ → 个位数）。
3. **模型已是黑盒，框架不能再当第二个黑盒**（DSH 金句）——全轨迹透明可审计。
4. **Agent In The Loop / Human On The Loop**：Agent 进主流程执行，人管目标/规则/监督/验收。
5. **组织化 = 独有维度**：不只管一个 Agent，而是管一个「多部门 Agent 组织的「数字城市」」——全球无对应物。

## 1. 全量优点收录表（20+ 来源 → 特性 → 采纳落点）

### 1.1 运行时与内核
| 来源 | 特性 | 采纳 |
|---|---|---|
| Pi | JSONL 分支会话、184k 压缩、edit 定点、运行中转向、极简核+按需扩展 | L2 会话层全量；内核极简哲学 |
| Kimi | Kosong 机制/策略分离（核心 loop 400 行）、Wire 事件流协议、YAML agent 规格（extend/exclude_tools）、LaborMarket 子代理注册表、实例持久化 resume、本地 hooks | L1 内核机制/策略分离；Wire 协议；agent YAML 规格 |
| OpenCode | HTTP 服务器层、Code Mode、Plan Mode 拦 edit | L2 服务化；编排约束 |
| OpenClaw | 多通道网关、会话即路由坐标、lane 串行化、heartbeat+cron 双时间层、node 三角色+设备配对 | ✅底座直接用（验证正确） |

### 1.2 上下文工程（五家合体 → 无损上下文协议 2.0）
| 来源 | 特性 | 采纳 |
|---|---|---|
| Claude SDK | server-side compaction（150K 触发）、tool-result clearing（keep 3）、memory 工具 | 三级管理与无损协议融合 |
| Manus | Recitation 复诵（todo.md 常驻尾部抗注意力漂移）、文件系统=终极上下文（落盘留路径）、错误现场保留 | Recitation 机制；指针化引用（与📎协议同源）；错误不盲试 |
| WorkBuddy | 分级压缩（micro/full）、Memory 五分类 | 分级压缩策略；记忆五分类标准 |
| QwenWork | compression_pipeline、ToolLoopTracker、steer 中途干预 | 压缩流水线；工具循环追踪 |
| DSH | compaction-basic + tool-result-pruner + spill-local | 三件套对照实现 |
| **OS 独有** | **无损上下文协议 v1.0：压缩=零删除只加指针📎** | **核心差异化：全压缩方案中唯一无损** |

### 1.3 记忆系统（亿忆引擎）
| 来源 | 特性 | 采纳 |
|---|---|---|
| Letta/MemGPT | 自编辑记忆（memory_replace/insert/rethink）、四级抽象阶梯（Blocks<50k→Files→Archival→RAG）、MemFS git-backed 记忆文件系统、Sleep-Time Compute | 四级阶梯=亿忆分层标准；MemFS git 化（与双写备份合体）；Sleep-time=Scheduled Dreaming |
| Mem0 | 记忆写入决策器（ADD/UPDATE/DELETE/NOOP） | 写入决策层 |
| Zep | 时序知识图谱 | 事实时间线（写作天团 facts_index 同款思想） |
| OpenClaw | Scheduled Dreaming 三阶段睡眠、混合 RAG（BM25+embedding+30天衰减+MMR） | ✅已有，升级为亿忆检索层 |
| WorkBuddy | Memory 五分类（稳定事实/知识背景/行为信号/表达偏好/会话延续） | 分类标准 |
| **OS 独有** | **亿忆四层（工作/情景/语义/程序）+ 双写备份 + 蜜罐校验** | **独有增量** |

### 1.4 编排与多智能体
| 来源 | 特性 | 采纳 |
|---|---|---|
| LangGraph | checkpoint 持久化（super-step 快照+time travel）、Send API orchestrator-worker、子图持久化三模式、evaluator-optimizer、human-in-the-loop interrupts | L3 编排核心：checkpoint+三模式+中断 |
| OpenAI Agents SDK | Handoffs vs Agents-as-tools 双编排、Guardrails 并行校验 fail-fast、Sessions、tracing（trace+span 两级）、Sandbox agents | 双编排模式；guardrail 层；tracing 标准 |
| AutoGen v0.4 | 异步事件驱动 actor、GroupChat Manager 选人算法（round-robin/LLM selector+防垄断）、OpenTelemetry、任务保存恢复 | 跨部门会议模式；OTel 观测 |
| Google ADK 2.0 | Workflow 四种（Graph/Dynamic/Collaborative/Template）、A2A RemoteA2aAgent、Artifact 管理、Callbacks | A2A 远程即服务；工件管理；钩子体系 |
| 扣子 | 多 Agent 画布（开始节点分发+适用场景移交）、全局跳转条件（≤5 优先级最高）、异步工作流（24h）、多端云盘同步 | 跳转条件；异步工作流；多端同步 |
| CrewAI | 角色分工+顺序/层级流程 | ✅已有对应物（写作天团 SOP） |
| **OS 独有** | **多部门组织化（实体注册表/写锁互斥/事件总线/救援接力）** | **全球唯一组织层** |

### 1.5 执行与沙箱
| 来源 | 特性 | 采纳 |
|---|---|---|
| OpenHands | 五层架构、EventStream 类型化事件（Action/Observation Pydantic append-only）、Sandbox 三 provider（Docker/Process/Remote）=信任边界、warm pod 预热、Condensation 事件 | 类型化事实链；沙箱信任边界；预热池 |
| OpenAI SDK | Sandbox agents（manifest 文件+隔离工作区+可恢复会话） | 沙箱可恢复会话 |
| Muse | Hatch 在专用 VM systemd-nspawn 隔离仓、推理在 VM 外约束路径 | 双边界隔离 |
| Manus | Temporary Sandbox/My Computer/Cloud Computer 三环境 | 环境分层标准 |

### 1.6 安全与治理（Sentinel 模型）
| 来源 | 特性 | 采纳 |
|---|---|---|
| Muse | **Sentinel 双智能体**（agent 提议/独立权威放行）、凭据外部服务、污点追踪（干净进程白名单/污染失权）、审批卡片会话外固定 UI（防伪造）、一次性支付卡 | 守门智能体层；凭据外部化；污点追踪；审批卡片 |
| DSH | 三档权限预设（read-only/workspace-write/danger-full-access）、Trajectory 全轨迹重放/分叉/审计、Bundle→Profile→Patch→Overlay 四级叠加、Capability Seam | 权限三档；轨迹审计；四级叠加配置体系 |
| WorkBuddy | 权限/审批/校验/审计全在模型外部工程层（「System Prompt 只能引导不能强制」） | 外置治理原则 |
| OpenHands | 「系统必须知道 agent 做了什么/为什么/哪里/如何恢复解释」 | 产品化审计标准 |
| **OS 独有** | **业务质检终审否决权+ 无损审计（零删除）** | **已有雏形，升级为守门 agent 层** |

### 1.7 可观测性
| 来源 | 特性 | 采纳 |
|---|---|---|
| OpenAI SDK | trace+span 两级 dashboard | tracing 模型 |
| AutoGen/OpenHands | OpenTelemetry 标准 | OTel 接入 |
| DSH | Trajectory 视图（可重放/分叉/审计） | 轨迹回放器 |
| WorkBuddy | 可观测中心（Token 用在哪/哪些场景有价值/哪环节耗时） | 成本归因 |

### 1.8 时间层与主动性
| 来源 | 特性 | 采纳 |
|---|---|---|
| OpenClaw | heartbeat（约 30 分钟级巡检）+ cron（精确时刻）双层 | ✅已有 |
| Muse | Cron/Hooks 触发 + Goals 保留目的 + Feed/Ideas 读取建议（三职责分离） | 目的/进度/建议三分离 |
| Manus | Scheduled Tasks 2.0（上下文而不只是时间） | 定时任务带上下文 |
| 扣子 | 触发器定时+事件双轨 | ✅ |

### 1.9 技能自进化
| 来源 | 特性 | 采纳 |
|---|---|---|
| Hermes | 审查智能体（工具超限自动反思+重复操作自动沉淀技能） | ✅已有，强化 |
| Manus | Mono 工程库+ADR（架构决策记录，agent 带前人推理开工） | ADR 库进 OS 知识层 |
| WorkBuddy | 验证过的方法→Skill 沉淀 | ✅同构 |

## 2. Einstein-Harness 六层架构（终版）

```
L5 指挥层（老板）
  目标下达 · 任务看板 · 手机远程干预 · 审批卡片 · 运行中转向 · Feed/Ideas
L4 组织层（全球独有）
  多部门实体注册表 · 法定代理 · 写锁/事件总线/救援接力
  · 跨部门 GroupChat（AutoGen 选人算法）· 托管智能体（WorkBuddy Managed Agents 思想）
L3 编排层
  图工作流（LangGraph checkpoint+子图三模式）· Handoffs/Agents-as-tools 双编排
  · Guardrails 并行校验 · A2A 远程即服务 · 异步工作流（24h）· 全局跳转条件
L2 运行时
  JSONL 分支会话（Pi）· 无损上下文协议 2.0（Claude 三级+Manus Recitation+分级压缩合体）
  · steer 中途干预 · checkpoint time-travel · Wire 事件流协议 · HTTP 会话服务
L1 工具与执行层
  MCP 工具池 · edit 定点 · Kosong 机制/策略分离 · Sandbox 三 provider 信任边界
  · warm pod · DSH 四级叠加配置（Bundle→Profile→Patch→Overlay）
L0 记忆层（亿忆引擎）
  Letta 四级阶梯 · MemFS git 化记忆 · Mem0 写入决策 · 混合 RAG · Scheduled Dreaming
  · Memory 五分类 · 双写备份 · 时序知识图谱
横向安全层（Sentinel 模型）
  守门智能体（独立放行权威）· 三档权限 · 凭据外部化 · 污点追踪 · 审批卡片
横向观测层
  类型化 Action/Observation 事实链 · trace+span · OTel · Trajectory 重放 · 成本归因
横向进化层
  审查智能体（技能自进化）· ADR 库 · Skill 沉淀 · 成熟度度量（AGI 指数改造版）
```

## 3. 差异化总结（为什么全球唯一）
1. **无损上下文**：所有竞品压缩皆有损（Claude/Claude Code/OpenClaw lean tail/Manus compact 均丢信息），我们零删除加指针——审计/回溯/法务级场景独一份。
2. **组织化**：竞品最多到「多 Agent 团队」（WorkBuddy 项目空间/扣子多 Agent 画布），我们是「多部门实体注册表+法定代理+写锁互斥」的完整社会组织。
3. **守门 Sentinel**：Muse 闭源，我们开源化+与业务质检终审合体成「安全守门+质量守门」双闸。
4. **亿忆 MemFS**：Letta 云服务私有，我们 git 化本地记忆+双写备份+蜜罐校验全透明。
5. **全轨迹无损重放**：DSH Trajectory 重放事件流，我们 JSONL 分支会话天然兼容+无损压缩保证重放完整。

## 4. 落地路线（修订版）
- **D1（今日）**：设计 v1.4 冻结 ✅（本研究收口即冻结）
- **D2-D3**：MVP 骨架——L2 运行时（分支会话+无损压缩 2.0+steer）+ L0 亿忆 v0（四级阶梯+MemFS）
- **D4-D5**：横向安全层（守门 agent+三档权限+审批卡片）+ 观测层（类型化事实链+Trajectory 重放）
- **D6-D7**：L4 组织层实装（collab-v2 对接）+ L3 编排（LangGraph 式 checkpoint）
- **验证场景**：写作天团全流程（已验证的 SOP 迁移）+ 造化工坊发布全链路 + 跨部门协作演练
- **红线**：不复制任何框架代码（许可证），只吸收思想；OpenClaw 底座不动，增量叠加；升级前风险分析先行。

## 5. 研究档案索引（本项目研究档案，部分随 docs/ 发布）
- 竞品分析-10-AiWork蚂蚁.md
- 研究报告-01-海外四大框架.md（LangGraph/OpenAI/Claude/AutoGen）
- 研究报告-02-DSH扣子Superagent-Letta.md
- 研究报告-03-Kimi-QwenWork-Muse-OpenHands.md
- 研究报告-04-WorkBuddy-Manus-ADK-OpenClaw.md（含 20+ 全覆盖清单）

## 6. 版本历史
- v1.0（01:22）：骨架+九大来源
- v1.1-1.3（01:35-02:20）：战报逐轮吸收
- v1.4（02:40）：15+ 框架全量合成，设计冻结
