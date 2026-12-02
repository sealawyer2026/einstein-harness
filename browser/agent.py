"""browser.agent — Playwright-driven browser sub-agent for Einstein-Harness.

Design doc v1.4 → L1 工具与执行层:「浏览器子代理」(Manus/WorkBuddy 思想吸收,
零代码复制)。

Modes:
    read_only   — navigate / screenshot / read_dom / read_text only. The
                  default, and the only mode whose tools carry danger=read_only.
    take_over   — click / type / press become available (danger=workspace_write:
                  it mutates *the page*, not the local filesystem — so the
                  three-tier gate treats it as a workspace-scope mutation and
                  read_only tier will escalate it to the approval card).

纪律:
- 每次动作都是一次普通 Tool 调用 → 全部过 guard 守门（提议≠放行,三档权限）。
- 截图/结果落盘到显式 artifacts 目录（文件系统=终极上下文,留路径）。
- 每个动作在 EventLog 里有 Action/Observation 对（全轨迹可审计）。
- Playwright 缺失或 chromium 未装时: raise BrowserUnavailable,由上层优雅降级
  （绝不虚报可用）。
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from core.tools import Tool, Toolbox

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    PLAYWRIGHT_AVAILABLE = True
except Exception:  # pragma: no cover — environment without playwright
    PLAYWRIGHT_AVAILABLE = False

    class PlaywrightError(Exception):  # type: ignore[no-redef]
        pass


class BrowserUnavailable(RuntimeError):
    """Raised when playwright/chromium cannot be used — callers degrade honestly."""


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------

@dataclass
class BrowserSession:
    """One headless chromium context owned by a BrowserAgent instance."""

    artifacts_dir: Path
    headless: bool = True
    _pw: Any = field(default=None, repr=False)
    _browser: Any = field(default=None, repr=False)
    _page: Any = field(default=None, repr=False)
    current_url: str = ""
    navigation_count: int = 0

    def open(self) -> "BrowserSession":
        if not PLAYWRIGHT_AVAILABLE:
            raise BrowserUnavailable("playwright python package not installed")
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=self.headless)
            self._page = self._browser.new_page()
        except Exception as exc:  # noqa: BLE001 — surface as unavailable
            self.close()
            raise BrowserUnavailable(f"chromium launch failed: {exc}") from exc
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        return self

    def close(self) -> None:
        for attr in ("_page", "_browser"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
            setattr(self, attr, None)
        pw, self._pw = self._pw, None
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass

    def __enter__(self) -> "BrowserSession":
        return self.open()

    def __exit__(self, *exc) -> None:
        self.close()

    # -- raw operations (no policy here — mechanism only) ---------------------
    def navigate(self, url: str, timeout_ms: int = 30_000) -> str:
        resp = self._page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
        self.current_url = self._page.url
        self.navigation_count += 1
        status = resp.status if resp is not None else -1
        return json.dumps({"url": self.current_url, "status": status, "title": self._page.title()},
                          ensure_ascii=False)

    def read_dom(self, max_chars: int = 6000) -> str:
        """Structured element outline: headings/buttons/links/inputs (bounded)."""
        outline = self._page.evaluate(
            """() => {
                const pick = (sel, attr) => Array.from(document.querySelectorAll(sel))
                    .slice(0, 30)
                    .map(el => (el.getAttribute(attr) || el.innerText || '').trim().slice(0, 120))
                    .filter(t => t);
                return {
                    title: document.title,
                    headings: pick('h1,h2,h3', 'innerText'),
                    buttons: pick('button,input[type=submit]', 'innerText'),
                    links: Array.from(document.querySelectorAll('a[href]')).slice(0, 30)
                        .map(a => (a.innerText || '').trim().slice(0, 80) + ' => ' + a.href),
                    inputs: Array.from(document.querySelectorAll('input,textarea')).slice(0, 20)
                        .map(el => el.tagName.toLowerCase() + '#' + (el.id || el.name || '') +
                                   '[' + (el.type || 'text') + ']'),
                    body_chars: (document.body.innerText || '').length,
                };
            }"""
        )
        text = json.dumps(outline, ensure_ascii=False, indent=1)
        return text[:max_chars]

    def read_text(self, max_chars: int = 6000) -> str:
        return (self._page.evaluate("() => document.body ? document.body.innerText : ''") or "")[:max_chars]

    def screenshot(self, label: str = "shot") -> str:
        """PNG screenshot → artifacts dir; returns the path (落盘留路径)."""
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        fname = f"{datetime.now(timezone.utc).strftime('%H%M%S')}-{label}-{uuid.uuid4().hex[:6]}.png"
        path = self.artifacts_dir / fname
        raw = self._page.screenshot(path=str(path), full_page=False)
        return json.dumps({
            "path": str(path),
            "bytes": len(raw) if isinstance(raw, (bytes, bytearray)) else path.stat().st_size,
            "url": self.current_url,
        }, ensure_ascii=False)

    def click(self, selector: str, timeout_ms: int = 10_000) -> str:
        self._page.click(selector, timeout=timeout_ms)
        return json.dumps({"clicked": selector, "url": self._page.url}, ensure_ascii=False)

    def type(self, selector: str, text: str, timeout_ms: int = 10_000) -> str:
        self._page.fill(selector, text, timeout=timeout_ms)
        return json.dumps({"typed_into": selector, "chars": len(text)}, ensure_ascii=False)

    def press(self, key: str) -> str:
        self._page.keyboard.press(key)
        return json.dumps({"pressed": key}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# BrowserAgent — assembles mode-scoped tools into a Toolbox
# ---------------------------------------------------------------------------

_READ_TOOLS = ("navigate", "screenshot", "read_dom", "read_text")
_TAKEOVER_TOOLS = ("click", "type", "press")


def _narrow_selector(selector: str) -> str:
    """Defense-in-depth: playwright selectors are not CSS; still reject the
    obvious injection shapes (xpath fn, frame piercing, eval-ish syntax)."""
    bad = ("xpath=", "//", "javascript:", "eval=", ">>", "internal:")
    if any(b in selector.lower() for b in bad):
        raise ValueError(f"selector rejected by policy filter: {selector[:60]!r}")
    return selector


class BrowserAgent:
    """Owns one BrowserSession; registers mode-appropriate tools into a Toolbox.

    Every tool handler wraps BrowserSession raw ops — the guard layer gates
    them exactly like any other tool (Tool.danger drives the verdict).
    """

    def __init__(
        self,
        toolbox: Toolbox,
        artifacts_dir: str | Path,
        mode: str = "read_only",
        headless: bool = True,
    ) -> None:
        if mode not in ("read_only", "take_over"):
            raise ValueError(f"unknown browser mode: {mode!r}")
        self.mode = mode
        self.toolbox = toolbox
        self.session = BrowserSession(artifacts_dir=Path(artifacts_dir), headless=headless)
        self._register_tools()

    # ------------------------------------------------------------------
    def _register_tools(self) -> None:
        s = self.session

        def guard_open():
            if s._page is None:
                s.open()

        def navigate(url: str, timeout_ms: int = 30_000) -> str:
            guard_open()
            return s.navigate(url, timeout_ms)

        def screenshot(label: str = "shot") -> str:
            guard_open()
            return s.screenshot(label)

        def read_dom(max_chars: int = 6000) -> str:
            guard_open()
            if s.current_url == "":
                raise ValueError("no page loaded — navigate first")
            return s.read_dom(max_chars)

        def read_text(max_chars: int = 6000) -> str:
            guard_open()
            if s.current_url == "":
                raise ValueError("no page loaded — navigate first")
            return s.read_text(max_chars)

        def click(selector: str, timeout_ms: int = 10_000) -> str:
            guard_open()
            return s.click(_narrow_selector(selector), timeout_ms)

        def type_text(selector: str, text: str, timeout_ms: int = 10_000) -> str:
            guard_open()
            return s.type(_narrow_selector(selector), text, timeout_ms)

        def press(key: str) -> str:
            guard_open()
            return s.press(key)

        self.toolbox.register(Tool("navigate", "Open a URL in the headless browser.", "read_only", navigate))
        self.toolbox.register(Tool("screenshot", "Take a PNG screenshot; saved to artifacts dir.", "read_only", screenshot))
        self.toolbox.register(Tool("read_dom", "Read a bounded DOM outline of the current page.", "read_only", read_dom))
        self.toolbox.register(Tool("read_text", "Read visible page text (bounded).", "read_only", read_text))

        if self.mode == "take_over":
            self.toolbox.register(Tool("click", "Click an element by selector (take-over mode).", "workspace_write", click))
            self.toolbox.register(Tool("type_text", "Fill an input by selector (take-over mode).", "workspace_write", type_text))
            self.toolbox.register(Tool("press", "Press a keyboard key (take-over mode).", "workspace_write", press))

    # ------------------------------------------------------------------
    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> "BrowserAgent":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ---------------------------------------------------------------------------
# CLI probe: python3 -m browser.probe <url>
# ---------------------------------------------------------------------------

def _main(argv: list[str]) -> int:
    import sys

    url = argv[0] if argv else "https://example.com"
    out_dir = Path(argv[1]) if len(argv) > 1 else Path(tempfile.gettempdir()) / "einstein-browser-artifacts"
    box = Toolbox()
    try:
        with BrowserAgent(box, artifacts_dir=out_dir) as ba:
            print("navigate:", box.call("navigate", {"url": url}).content)
            print("read_dom:", box.call("read_dom", {}).content[:400])
            print("screenshot:", box.call("screenshot", {"label": "probe"}).content)
        return 0
    except BrowserUnavailable as exc:
        print(f"browser unavailable (honest degrade): {exc}")
        return 3


if __name__ == "__main__":
    import sys

    sys.exit(_main(sys.argv[1:]))
