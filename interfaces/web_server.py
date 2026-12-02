"""interfaces.web_server — Web UI：http.server 零依赖轻量服务（端口 8901 默认）。

L5 指挥层的浏览器入口：三页面 + JSON API，全部只读投影 cockpit 既有事实源
（TaskBoard / CockpitDashboard / RemoteControl / EntityRegistry / EventBus）。
  /            看板页 —— dashboard.render_board() 渲染 + 组织脉搏
  /tasks       任务页 —— TaskBoard 全量任务卡 + 状态分布
  /approvals   审批页 —— paused_ask 队列 + 守门 audit 尾部 + 四动词干预表单
  /api/*       JSON API —— board / tasks / approvals / stats / intervene(POST)
零第三方依赖：http.server + 标准库 HTML 字符串模板；数据缺失分区降级不崩页。
"""

from __future__ import annotations

import html
import json
import time
import uuid
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from cockpit.dashboard import CockpitDashboard, TaskBoard
from cockpit.remote import RemoteControl, RemoteControlError

DEFAULT_PORT = 8901


# ---------------------------------------------------------------- 页面模板

_PAGE_TMPL = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Einstein-Harness</title>
<style>
  body {{ font-family: -apple-system, "PingFang SC", sans-serif; margin: 0; background: #f5f6f8; color: #1a1a2e; }}
  nav {{ background: #16213e; padding: 10px 20px; }}
  nav a {{ color: #e0e0e0; text-decoration: none; margin-right: 18px; font-weight: 600; }}
  nav a:hover {{ color: #4fc3f7; }}
  nav .brand {{ color: #4fc3f7; margin-right: 30px; }}
  main {{ max-width: 860px; margin: 24px auto; padding: 0 16px; }}
  h1 {{ font-size: 22px; }} h2 {{ font-size: 17px; border-left: 4px solid #4fc3f7; padding-left: 8px; }}
  pre {{ background: #fff; padding: 14px; border-radius: 8px; white-space: pre-wrap; box-shadow: 0 1px 3px rgba(0,0,0,.08); font-size: 13px; }}
  .card {{ background: #fff; border-radius: 8px; padding: 12px 16px; margin: 10px 0; box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  .pill {{ display: inline-block; padding: 2px 10px; border-radius: 10px; font-size: 12px; color: #fff; }}
  .p-running {{ background: #2e7d32; }} .p-paused_ask {{ background: #f9a825; color: #333; }}
  .p-done {{ background: #455a64; }} .p-denied {{ background: #c62828; }} .p-cancelled {{ background: #616161; }}
  .p-interrupted {{ background: #ef6c00; }}
  form.inline {{ display: inline; }}
  button {{ cursor: pointer; border: none; border-radius: 6px; padding: 6px 14px; margin: 2px; font-size: 13px; }}
  .b-approve {{ background: #2e7d32; color: #fff; }} .b-deny {{ background: #c62828; color: #fff; }}
  .b-cancel {{ background: #616161; color: #fff; }} .b-steer {{ background: #1565c0; color: #fff; }}
  .muted {{ color: #777; font-size: 12px; }}
  input[type=text] {{ width: 320px; padding: 6px; border: 1px solid #ccc; border-radius: 6px; }}
</style>
</head>
<body>
<nav><span class="brand">🧭 Einstein-Harness</span><a href="/">看板</a><a href="/tasks">任务</a><a href="/approvals">审批</a></nav>
<main>{body}</main>
</body></html>"""


def _page(title: str, body: str) -> str:
    return _PAGE_TMPL.format(title=html.escape(title), body=body)


# ---------------------------------------------------------------- 服务核心

class WebUiState:
    """Web UI 聚合状态：仪表盘 + 遥控器 + 审计（web 侧干预走 RemoteControl 同一事实源）。"""

    def __init__(
        self,
        tasks: TaskBoard,
        remote: Optional[RemoteControl] = None,
        dashboard: Optional[CockpitDashboard] = None,
        title: str = "🧭 Einstein-Harness 指挥看板",
    ) -> None:
        self.tasks = tasks
        self.remote = remote or RemoteControl(tasks, audit_path="web_audit.jsonl")
        self.dashboard = dashboard or CockpitDashboard(tasks, title=title)
        self.title = title
        self.started = time.time()
        self.interventions = 0

    # ---- 数据视图 ----
    def data_board(self) -> dict[str, Any]:
        return {"title": self.title, "board_md": self.dashboard.render_board(),
                "active": [r.__dict__ for r in self.tasks.active()],
                "finished": [r.__dict__ for r in self.tasks.finished(10)],
                "pulse_ok": True}

    def data_tasks(self) -> dict[str, Any]:
        latest = self.tasks.latest_by_task()
        dist: dict[str, int] = {}
        for r in latest.values():
            dist[r.status] = dist.get(r.status, 0) + 1
        return {"total": len(latest), "dist": dist,
                "tasks": [r.__dict__ for r in sorted(latest.values(), key=lambda x: -x.updated_ts)],
                "audit_tail": self.remote.audit_tail(10)}

    def data_approvals(self) -> dict[str, Any]:
        asks = [r.__dict__ for r in self.tasks.latest_by_task().values() if r.status == "paused_ask"]
        audit = self.remote.audit_tail(20)
        return {"pending": asks, "recent_audit": audit}

    def data_stats(self) -> dict[str, Any]:
        latest = self.tasks.latest_by_task()
        return {"uptime_s": int(time.time() - self.started), "tasks_total": len(latest),
                "interventions": self.interventions,
                "dist": {s: sum(1 for r in latest.values() if r.status == s) for s in
                         ("running", "paused_ask", "interrupted", "done", "denied", "cancelled")}}

    # ---- 干预（POST /api/intervene）----
    def intervene(self, verb: str, task_id: str, text: str = "", reason: str = "") -> dict[str, Any]:
        rec = self.remote.dispatch(verb, task_id, text=text, reason=reason)
        self.interventions += 1
        return {"ok": True, "verb": verb, "task_id": task_id, "status": rec.status,
                "detail": rec.detail}


class WebUiHandler(BaseHTTPRequestHandler):
    """路由 + 渲染；state 挂在 server 上（ThreadingHTTPServer 并发安全靠只读投影）。"""

    server: "ThreadingHTTPServer"

    # ---- 基础设施 ----
    def log_message(self, fmt: str, *args: Any) -> None:  # 静默访问日志
        pass

    def _send(self, status: int, body: str, ctype: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _state(self) -> WebUiState:
        return self.server.ui_state  # type: ignore[attr-defined]

    # ---- GET 路由 ----
    def do_GET(self) -> None:  # noqa: N802 — http.server 命名
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)
        st = self._state()
        try:
            if route == "/":
                self._send(200, _page("看板", self._render_board_page(st)))
            elif route == "/tasks":
                self._send(200, _page("任务", self._render_tasks_page(st)))
            elif route == "/approvals":
                self._send(200, _page("审批", self._render_approvals_page(st)))
            elif route == "/api/board":
                self._json(st.data_board())
            elif route == "/api/tasks":
                self._json(st.data_tasks())
            elif route == "/api/approvals":
                self._json(st.data_approvals())
            elif route == "/api/stats":
                self._json(st.data_stats())
            elif route == "/health":
                self._json({"ok": True, "ts": time.time()})
            elif route == "/api/task_detail":
                tid = (qs.get("task_id") or [""])[0]
                rec = st.tasks.latest_by_task().get(tid)
                if rec is None:
                    self._json({"ok": False, "error": f"unknown task {tid}"}, status=404)
                else:
                    self._json({"ok": True, "task": rec.__dict__})
            else:
                self._send(404, _page("404", "<h1>404 · 页面不存在</h1>"))
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001 — 页面级错误不崩服务
            self._send(500, _page("错误", f"<h1>500</h1><pre>{html.escape(str(exc))}</pre>"))

    # ---- POST 路由 ----
    def do_POST(self) -> None:  # noqa: N802
        route = urlparse(self.path).path.rstrip("/")
        st = self._state()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            payload: dict[str, Any] = {}
            if raw.strip():
                payload = json.loads(raw)
            if route == "/api/intervene":
                verb = str(payload.get("verb", ""))
                tid = str(payload.get("task_id", ""))
                if not tid:
                    self._json({"ok": False, "error": "task_id required"}, status=400)
                    return
                try:
                    self._json(st.intervene(verb, tid, text=str(payload.get("text", "")),
                                            reason=str(payload.get("reason", ""))))
                except RemoteControlError as exc:
                    self._json({"ok": False, "error": str(exc)}, status=409)
            elif route == "/api/steer_form":
                # 审批页表单提交（application/x-www-form-urlencoded）→ 302 回审批页
                fields = {k: v[0] for k, v in parse_qs(raw).items()}
                try:
                    st.intervene(str(fields.get("verb", "")), str(fields.get("task_id", "")),
                                 text=str(fields.get("text", "")), reason=str(fields.get("reason", "")))
                except RemoteControlError as exc:
                    self._send(200, _page("干预失败", f"<h1>干预失败</h1><pre>{html.escape(str(exc))}</pre>"
                                                   '<p><a href="/approvals">返回审批页</a></p>'))
                    return
                self.send_response(302)
                self.send_header("Location", "/approvals")
                self.end_headers()
            else:
                self._json({"ok": False, "error": "unknown route"}, status=404)
        except json.JSONDecodeError as exc:
            self._json({"ok": False, "error": f"bad json: {exc}"}, status=400)
        except Exception as exc:  # noqa: BLE001
            self._json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=500)

    def _json(self, obj: Any, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False, indent=2), "application/json; charset=utf-8")

    # ---- 页面渲染 ----
    def _render_board_page(self, st: WebUiState) -> str:
        try:
            board = st.dashboard.render_board()
        except Exception as exc:  # noqa: BLE001
            board = f"(看板渲染降级: {exc})"
        stats = st.data_stats()
        return (f"<h1>{html.escape(st.title)}</h1>"
                f"<p class='muted'>uptime {stats['uptime_s']}s · 任务 {stats['tasks_total']} · "
                f"干预 {stats['interventions']} 次</p>"
                f"<pre>{html.escape(board)}</pre>")

    def _render_tasks_page(self, st: WebUiState) -> str:
        data = st.data_tasks()
        parts = [f"<h1>任务页 · 共 {data['total']} 个任务</h1>"]
        if not data["tasks"]:
            parts.append("<div class='card'>暂无任务 ✅</div>")
        for t in data["tasks"]:
            parts.append(
                f"<div class='card'><b>{html.escape(t['task_id'])}</b> "
                f"{html.escape(t['title'])} "
                f"<span class='pill p-{html.escape(t['status'])}'>{html.escape(t['status'])}</span>"
                f"<div class='muted'>{html.escape(t['detail'] or '—')} · 实体 {html.escape(t['entity'] or '—')}</div>"
                f"<form class='inline' method='post' action='/api/steer_form'>"
                f"<input type='hidden' name='task_id' value='{html.escape(t['task_id'])}'>"
                f"<input type='hidden' name='verb' value='steer'>"
                f"<input type='text' name='text' placeholder='运行中转向插话…'>"
                f"<button class='b-steer' type='submit'>🧭 steer</button></form> "
                f"<form class='inline' method='post' action='/api/steer_form'>"
                f"<input type='hidden' name='task_id' value='{html.escape(t['task_id'])}'>"
                f"<input type='hidden' name='verb' value='cancel'>"
                f"<input type='hidden' name='reason' value='网页叫停'>"
                f"<button class='b-cancel' type='submit'>⚫ cancel</button></form>"
                f"</div>")
        parts.append(f"<h2>状态分布</h2><pre>{html.escape(json.dumps(data['dist'], ensure_ascii=False))}</pre>")
        return "".join(parts)

    def _render_approvals_page(self, st: WebUiState) -> str:
        data = st.data_approvals()
        parts = ["<h1>审批页 · 守门待决</h1>"]
        if not data["pending"]:
            parts.append("<div class='card'>队列清空，无需老板决策 ✅</div>")
        for t in data["pending"]:
            parts.append(
                f"<div class='card'><b>{html.escape(t['task_id'])}</b> {html.escape(t['title'])}"
                f"<div class='muted'>待批动作 {html.escape(t.get('pending_action_id') or '—')} · "
                f"{html.escape(t.get('pending_reason') or '')}</div>"
                f"<form class='inline' method='post' action='/api/steer_form'>"
                f"<input type='hidden' name='task_id' value='{html.escape(t['task_id'])}'>"
                f"<input type='hidden' name='verb' value='approve'>"
                f"<button class='b-approve' type='submit'>✅ approve</button></form>"
                f"<form class='inline' method='post' action='/api/steer_form'>"
                f"<input type='hidden' name='task_id' value='{html.escape(t['task_id'])}'>"
                f"<input type='hidden' name='verb' value='deny'>"
                f"<input type='hidden' name='reason' value='网页驳回'>"
                f"<button class='b-deny' type='submit'>⛔ deny</button></form>"
                f"</div>")
        parts.append("<h2>近期干预审计</h2><pre>" +
                     html.escape(json.dumps(data["recent_audit"], ensure_ascii=False, indent=1)) +
                     "</pre>")
        return "".join(parts)


class HarnessWebServer:
    """可编程启停的 Web UI（测试用随机端口；生产用 8901）。"""

    def __init__(self, state: WebUiState, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> None:
        self.state = state
        self.host = host
        self.port = port
        self._httpd: Optional[ThreadingHTTPServer] = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/"

    def start(self) -> str:
        handler = type("BoundHandler", (WebUiHandler,), {})
        self._httpd = ThreadingHTTPServer((self.host, self.port), handler)
        self._httpd.ui_state = self.state  # type: ignore[attr-defined]
        self.port = self._httpd.server_address[1]
        import threading
        t = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        t.start()
        return self.url

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def serve(port: int = DEFAULT_PORT, host: str = "0.0.0.0", open_browser: bool = False,
          tasks_path: str | Path = "runs/tasks.jsonl") -> None:
    """阻塞式启动（eh serve 的落点）：Ctrl-C 退出。"""
    board = TaskBoard(tasks_path)
    state = WebUiState(board)
    httpd = ThreadingHTTPServer((host, port), WebUiHandler)
    httpd.ui_state = state  # type: ignore[attr-defined]
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"🧭 Einstein-Harness Web UI → {url}  (Ctrl-C 退出)")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n再见 👋")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Einstein-Harness Web UI")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--open", action="store_true")
    ap.add_argument("--tasks", default="runs/tasks.jsonl")
    args = ap.parse_args()
    serve(port=args.port, host=args.host, open_browser=args.open, tasks_path=args.tasks)
