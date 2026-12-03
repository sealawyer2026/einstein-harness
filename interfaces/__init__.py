"""Einstein-Harness interfaces — 接口层五大件（C路 0.2.x）。

- wire          Wire 协议：soul↔UI 事件流（Kimi Wire 思想，print/json 双模式）
- acp_server    ACP 服务端：stdio JSON-RPC（agent-client-protocol，接 JetBrains/Zed）
- multimodal    多模态输入：图像 → ImageBlock → 消息流（vision API / 本地降级）
- bundles       Bundle 插件体系：Bundle→Profile→Patch→Overlay 四级叠加（DSH 思想）
- web_server    Web UI：http.server 零依赖（看板页/任务页/审批页 + JSON API）
- packaging/    pip 打包（name=einstein-harness，CLI 入口 eh）
"""

# 版本单一事实源 = 根目录 VERSION / __init__.py；本文件仅同步该值（0.2.1 起）。
__version__ = "0.4.0"  # 与根 VERSION/根 __init__ 单一事实源同步

from interfaces.bundles import Bundle, BundleError, BundleLoader, BundleRegistry, ResolvedConfig
from interfaces.multimodal import ImageBlock, MessageContent, MultimodalComposer, VisionUnavailable
from interfaces.wire import WireEvent, WireStream

__all__ = [
    "__version__",
    "WireEvent", "WireStream",
    "ImageBlock", "MessageContent", "MultimodalComposer", "VisionUnavailable",
    "Bundle", "BundleError", "BundleLoader", "BundleRegistry", "ResolvedConfig",
]
