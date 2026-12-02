"""browser/ — Playwright 浏览器子代理（L1 执行层）.

Public surface:
    BrowserAgent        — mode-scoped tool registration (read_only | take_over)
    BrowserSession      — one headless chromium context (mechanism only)
    BrowserUnavailable  — honest-degrade signal when playwright/chromium missing

纪律：每个动作都是普通 Tool 调用 → 全部过 guard 守门；截图/大纲落盘留路径。
"""

from .agent import (
    BrowserAgent,
    BrowserSession,
    BrowserUnavailable,
    PLAYWRIGHT_AVAILABLE,
)

__all__ = [
    "BrowserAgent",
    "BrowserSession",
    "BrowserUnavailable",
    "PLAYWRIGHT_AVAILABLE",
]
