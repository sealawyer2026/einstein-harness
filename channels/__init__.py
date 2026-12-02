# Einstein-Harness channels — 通讯通道层（0.3.0 · 飞书/钉钉 webhook 双通道）
#
# 通道层把 IM 消息接进 EH loop：接收 -> loop -> 回复。纪律与本仓全局一致：
#
# - 独立运行：飞书开放平台事件订阅 webhook 模式 + 钉钉企业机器人 webhook 同构，不依赖 OpenClaw。
# - 提议 ≠ 放行：外发消息 = workspace_write 级动作，走 guard 三档守门 + append-only 审计。
# - 密钥零硬编码：配置文件只存环境变量名，真实值运行时从环境读取（EH_FEISHU_* / EH_DINGTALK_*）。
# - 诚实降级：加密回调需要 cryptography 库，缺失时显式报错（不静默明文回退）。

from .base import (
    ChannelConfig,
    ChannelError,
    ChannelManager,
    InboundMessage,
    OutboundAction,
    PendingApproval,
    TransportFn,
    TransportResult,
    load_channel_registry,
)

__all__ = [
    "ChannelConfig", "ChannelError", "ChannelManager", "InboundMessage",
    "OutboundAction", "PendingApproval", "TransportFn", "TransportResult",
    "load_channel_registry",
]
