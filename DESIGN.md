# Einstein-Harness 设计决策记录（ADR 式）

> 记录「为什么这么设计」——每个 ADR：背景 → 决策 → 备选方案 → 后果。
> 设计总纲：`docs/DESIGN-全量合成版.md`
> 状态标记：✅ 已实施 · 🔄 已修订 · 💡 提议中

---

## ADR-001 ✅ 自研 harness，而不是在现有框架上二次开发

**背景**：LangGraph/OpenAI SDK/CrewAI 等框架成熟，理论上可以组合使用。
老板令：集所有优点打造，不做阉割版。

**决策**：自研内核，吸收 15+ 框架的思想（零代码复制，红线）。

**备选**：(a) LangGraph 为主骨架挂自定义层；(b) OpenAI Agents SDK + guardrails 包装。
**否决理由**：组织层（L4）是全球无对应物的独有维度，任何现有框架都没有「多形态实体注册表 + 法定代理 + 写锁互斥」的概念位；塞进去都是 hack。压缩无损主张也需要在会话层有 root 权限，外挂无法保证快照先行。

**后果**：自由度高、学习成本在自己身上；好处是每一层都可测量（bench/ 就是证明）。代码量 MVP 四轮 ~5000 行，可控。

---

## ADR-002 ✅ 一切皆 append-only JSONL（事件链/会话/checkpoint/审计/总线）

**背景**：全轨迹透明是设计铁律 3（「框架不能再当第二个黑盒」）。DSH Trajectory、OpenHands EventStream 都指向同一方向。

**决策**：全框架六个子系统统一用「一行一条 JSON、只追加、永不改写」的存储格式。事件链、分支会话、checkpoint、守门审计、总线、干预审计全部同风格。

**备选**：SQLite（结构化查询强）、每事件一文件（git 友好）。
**否决理由**：SQLite 引入 schema 迁移负担；一事件一文件在 10 万事件时 inode 爆炸。

**后果**：重放/分叉/审计几乎零代码（读文件即重放）。代价是点查询要全扫——实测 10 万事件重放 0.32s（31 万事件/s），可接受；点查询需求出现时再加索引层（💡 ADR 提议：B2 复合索引）。

---

## ADR-003 ✅ 无损压缩协议：压缩 = 零删除，只加指针📎

**背景**：所有竞品的压缩都有损（Claude summary、Manus compact、lean tail 均丢信息）。OS 的无损上下文协议 v1.0（2026-11-26 老板定调）是核心差异化。

**决策**：压缩分三步——①全量快照逐字落盘（唯一事实源）；②上下文替换为锚点索引（每锚点带 📎 文件+行号坐标）；③CompactionRecord 落事件链（可审计）+ 抽样校验（协议「抽 3 条验证」的机器执行）。

**备选**：分级压缩（WorkBuddy micro/full）、tool-result clearing（Claude keep-3）。
**否决理由**：都有损。无损是法务/审计级场景的独一份卖点，不放弃。

**后果**：B4 压测证明规模化成立——1000 条消息锚点索引只占原文 26.3% 体积，抽样 10 锚点零失配、字节守恒。锚点恢复 O(1)（按行号直读）。超大上下文（百万行）时快照单文件会大，💡 提议按天分片。

---

## ADR-004 ✅ 提议 ≠ 放行：守门是独立权威（Muse Sentinel 开源化）

**背景**：Muse 的 Sentinel 模型（agent 提议/独立权威放行/审批卡片）闭源；WorkBuddy 铁律「权限必须在模型外部工程层」。

**决策**：`Gate` 是 loop 唯一的动作闸门（机制/策略分离）；守门实体（PolicyGatekeeper 确定性规则 / LLMGatekeeper 模型复审）实现同一协议。ASK 暂停 loop，审批卡片是会话外 UI 记录，人按 card_id 决策。LLM 守门 fail-closed（reviewer 挂了 = deny，绝不 fail-open）。

**后果**：守门策略可热插拔；loop 永远不知道守门者是谁。审计轨迹 append-only，每决策一条。

---

## ADR-005 ✅ L4 组织层：collab-v2 注册表是唯一事实源，harness 只读对接

**背景**：OS 已有 collab-v2 协议（实体注册表 / 写锁 / 事件总线 / 救援接力）在生产运行。

**决策**：`EntityRegistry.load()` 只读加载 `examples/registry/` 三份 YAML（示例；生产可 EH_REGISTRY_DIR 指向自有注册表），归一化为四形态统一视图；harness 侧不写回、不另立注册表。子域（如写作天团）可用单文件注册表，但 `delegated_by` 指向的主实体自动从主注册表并入。

**备选**：harness 自建注册表、双写同步。
**否决理由**：两份事实源必然漂移；「唯一事实源」是 collab-v2 的根纪律。

**后果**：T0 校验（未注册不许写共享资源）在 harness 侧免费获得；协议升级（新增形态）只需改 loader。

---

## ADR-006 ✅ 法定代理：sector Agent 永远不直接持锁/对外

**背景**：collab-v2 B 形态纪律原文「主 Agent 是 sector Agent 的法定代理人：对外协作、错误处理、锁管理全部代行」。

**决策**：`ProxyScope` 上下文管理器实装三件事——锁代行（锁署名=主 Agent）、错误兜底（scope 捕获异常→总线上报→不抛外部）、协作中转（收发件人署名=proxy）。每次代行发 `org.proxy.*` 总线事件留痕。

**后果**：写作天团终稿落盘的锁文件签的是 einstein 而不是 wenxin（冒烟 #15 验证）。组织纪律从「文档约定」变成「运行时强制」。

---

## ADR-007 ✅ 图编排采用 Pregel super-step 而非事件驱动 actor

**背景**：LangGraph（Pregel checkpoint）vs AutoGen v0.4（异步 actor 事件驱动）两条路线。

**决策**：L3 主编排用 Pregel 式 super-step（barrier-read → 并行节点 → barrier-write → checkpoint）；异步事件协作交给 L4 总线。每 super-step 必落 checkpoint（不是可选的）。

**备选**：全 actor 化（AutoGen 式）。
**否决理由**：actor 模型的全局状态不可快照，time-travel 无从谈起；「组织协作」职责已有总线承担，编排层保持确定性可重放更重要。

**后果**：B3 压测 checkpoint 放大系数 1.04×（52 checkpoints / 50 节点图），逐步持久化几乎零代价；time-travel（从任意 checkpoint 分叉重跑）冒烟 #9 验证。

---

## ADR-008 ✅ L5 指挥层：看板是只读投影，四动词是唯一写入口

**背景**：老板实际工作模式——手机飞书插话。设计文档 L5：「目标下达·任务看板·手机远程干预·审批卡片」。

**决策**：看板（dashboard.py）纯只读聚合四类既有事实（注册表/任务档案/守门审计/总线），零侵入运行时；干预（remote.py）收敛为四个动词 steer/approve/deny/cancel，全部落 `remote_audit.jsonl`。任务档案 `TaskBoard` 本身也是 append-only JSONL——指挥层不破坏铁律 2。

**备选**：看板带操作按钮直接改运行时状态、REST API 全开放。
**否决理由**：写路径多=审计噩梦；四动词覆盖了手机场景的全部意图（插话/放行/驳回/叫停），多按钮是 UI 自嗨。

**后果**：数据缺失自动降级（缺哪块标哪块「暂无数据」，看板永不崩）；HTTP 薄壳（下一步 wire 层）只需把 `dispatch()` 暴露出去，无新状态。

---

## ADR-009 ✅ deny 与 cancel 分开：拒动作 ≠ 杀任务

**背景**：审批语义里「这个动作不行」和「这整个任务别做了」是两回事。

**决策**：deny 只拒当前 pending 动作（DENY 观察注入，agent 自行调整路径续跑）；cancel 终结整个任务（状态机置 cancelled，不可逆）。状态机：running → paused_ask → (approved→running | denied 终态) ；任意活态 → cancelled。

**后果**：冒烟 #16 分别验证两路径；战报把 denied/cancelled 归入「踩过的坑」，deny 只计守门统计。

---

## ADR-010 ✅ 压测进冒烟：快速档内嵌，标准档出报告

**背景**：铁律 3「框架不能当第二个黑盒」——性能主张必须可测量、可回归。

**决策**：bench.py 四项（并发会话/事件链 10 万/50 节点大图/千条无损压缩）提供标准档（分钟级，出 markdown 报告）与快速档（<15s，冒烟 #17 内嵌）。冒烟只断言正确性与量级（如 `lossless is True`、checkpoint 放大 <2×），不断言绝对耗时（机器噪声）。

**后果**：每次 `python3 smoke.py` 都附带性能回归网；标准档数据进 README/战报，机器环境随报告落盘。

---

## ADR-011 ✅ 测试金字塔：17 项冒烟（零依赖确定性）+ pytest 单元测试 + 真实 LLM demo 分离

**背景**：CI 要快、要稳；真实模型调用又贵又飘。

**决策**：三层——①`smoke.py` 17 项全部用 EchoBackend/脚本化后端，零网络零 API key，exit 0 = 全绿；②`tests/` pytest 补指挥层边界条件（7 项）；③`workload/run_crew_demo.py` 真实 LLM 端到端，需要 API key，手动跑。

**后果**：冒烟可在任何机器 <30s 跑完；真实 LLM 行为漂移不污染回归网。

---

## ADR-012 💡 提议中：Wire 事件流协议 + HTTP 会话服务（下一步）

**背景**：Kimi Kosong 的 Wire 协议、OpenCode 的 HTTP 服务层尚未吸收；L5 四动词目前是进程内接口。

**提议**：L2 服务化——会话/任务/四动词全部经 HTTP 暴露；cockpit.remote.dispatch() 直接做路由层；事件流用 SSE 推给看板/手机。

**前置条件**：无损压缩的快照文件共享存储方案（本机先用本地盘）；凭据外部化（Sentinel 凭据服务）先行。
