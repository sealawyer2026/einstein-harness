"""Einstein-Harness — 组织化 AI 智能体运行框架。

版本规范（老板 2026-12-02 定）：
- 0.x.y 阶段：0.0.x = MVP 内核轮次，0.1.x = 生态补全（MCP/浏览器/沙箱/调度…），0.2.x = 接口层（ACP/多模态/Bundle/WebUI）
- 1.0.0 = 商业化发布门槛（全部冒烟+红队回归+压测达标+对外文档齐）
- 每次功能合并 minor+1；修 bug patch+1；破坏性变更须经老板批
"""

__version__ = "0.4.3"

VERSION_HISTORY = [
    ("0.0.1", "2026-12-02", "MVP R1：内核/分支会话/无损压缩/亿忆/守门（8项冒烟）"),
    ("0.0.2", "2026-12-02", "MVP R2：编排/观测/真实LLM后端（12项冒烟）"),
    ("0.0.3", "2026-12-02", "MVP R3：L4组织层/事件总线/写作天团真实负载（15项冒烟）"),
    ("0.0.4", "2026-12-02", "MVP R4：L5指挥层/硬压测/文档化（17项冒烟）"),
    ("0.0.5", "2026-12-02", "红队核查：P0x2+P1x3+P2修复，红队回归12项锁死"),
    ("0.0.6", "2026-12-02", "拍板①③：graph guard钩子+README许可措辞"),
    ("0.1.0", "2026-12-02", "生态补全启动：MCP工具加载/浏览器子代理/Docker沙箱/调度器/并行池/CodeMode"),
    ("0.2.1", "2026-12-02", "接口层五大件（C路）：ACP服务端/Wire协议/多模态/Bundle四级叠加/WebUI + pip打包(eh CLI) + 冒烟扩到24项"),
    ("0.2.1", "2026-12-02", "生态接入三大件（B路补全）：mcptools MCP工具池(stdio+streamable HTTP, 守门三档覆盖)+browser Playwright子代理(只读/接管双模式)+sandbox_docker(provider接口+诚实降级)；冒烟扩到28项全绿"),
    ("0.2.2", "2026-12-02", "时间层与主动性三大件（B路 0.1.x）：schedule三层调度器(heartbeat30min可配+cron JSONL持久恢复+bus触发器，每层动作过守门) + orchestrate.parallel Send动态并行(运行时N worker+独立EventLog+append汇聚+失败隔离+预算上限) + core.code_mode CodeAct(AST白名单禁import os/sys/subprocess/eval/exec/open+受限执行器+代码执行过守门双审计)；冒烟扩到31项全绿 + B5/B6/B7压测"),
    ("0.3.0", "2026-12-02", "通讯通道层 + 生态兼容层：channels/ 飞书(事件订阅webhook+AES加密回调+群聊@触发/私聊直答+event_id幂等)+钉钉(加签验签+时间戳新鲜度)双通道同构(webhook_registry.yaml声明式配置，密钥只从环境变量读，外发=workspace_write级过守门+ASK审批闭环+append-only审计) + compat/dsh_converter DSH cordis.patch.yml→EH bundle骨架转换器(声明层可装可resolve可apply，TS逻辑external标注+MCP桥接建议，!!js容错不执行) + PyPI 0.3.0发包就绪(metadata完整化/MIT对齐) + 冒烟扩到33项全绿"),
    ("0.4.3", "2026-12-09", "拷问·提案首单findings修复：cachewarm接真实计费(DeepSeek cache-hit 0.5/miss 2.0, provider可配置)+authz ALWAYS_ALLOW 30天TTL过期回退(legacy迁移+ttl<=0拒绝永久放行)；冒烟42->43项全绿"),
    ("0.4.2", "2026-12-09", "五项加固机制全部落地：guard.keyguard(9模式密钥剥离,审计无泄漏)+guard.authz(三档授权持久化)+orchestrate.resume(崩溃台账+checkpoint续跑不重跑)+schedule.cachewarm(保温成本决策)+channels.hotplug(热插拔+滚动升级排水协议)；冒烟36->42项全绿"),
    ("0.4.1", "2026-12-09", "From Hermes 1.0 炼化（OLYMPUS）：①Sentinel 三档授权(every-time/always/deny)+API-key剥离(远程/子代理执行命令时自动剥离凭据) ②子代理checkpoint-resume(事件链重放=架构本支持,显式化) ③缓存保温成本决策器(只在省钱时保温,调度器量化) ④agent快照导出(单文件=可审计/可继承,法律场景特化) ⑤通道热插拔+滚动升级(升级等工作做完再重启) —— 五项机制全部落地:keyguard+authz+resume+cachewarm+ehsnap.v1,冒烟扩到41项全绿; spec=docs/spec/hermes1.0-refining.md"),
    ("0.4.0", "2026-12-03", "语音通道+多模态深化+轨迹可视化+云备份+第二轮压测：voice/ 语音链路(飞书audio事件→ffmpeg opus→wav→whisper类STT(本地无whisper诚实降级)→EH loop→edge-tts真合成/降级文本兜底，语音回复过ChannelManager守门) + interfaces/multimodal.describe_image 图像理解真接入(glm-4.6v vision API 真调用验证+坏输入显式报错+无key/网络失败诚实降级占位) + observe/replay_html 纯前端零依赖轨迹可视化页(EventLog JSONL全kind渲染+span树(复用tracing latest投影口径)+checkpoint标记+密钥打码+过滤/全文展开) + memory/memfs.push_backup 云备份(显式remote或EH_MEMFS_REMOTE→git真推；无remote/失败降级bundle导出，clone一键恢复验证) + bench/round2 第二轮压测(万级会话并发+心跳/10万checkpoint写入+time-travel/万消息无损压缩三查) + 冒烟扩到36项全绿"),
]
