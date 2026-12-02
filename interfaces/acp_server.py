"""interfaces.acp_server — ACP 服务端：stdio JSON-RPC（agent-client-protocol）。

对齐 JetBrains/Zed 的 Agent Client Protocol 形态（吸收协议思想，零框架代码）：
    initialize     → 能力握手（agentCapabilities）
    session/new    → 新会话（cwd + 工具/后端注入）→ sessionId
    session/load   → 载入既有会话（JSONL 会话层天然支持：重放不重算）
    session/prompt → 一轮对话；期间以 ``session/update`` 通知推事件流，
                     终结返回 {stopReason: end_turn | max_steps | ...}
    session/set_mode → 守门档位切换（read_only / workspace_write / danger）

传输：换行分隔 JSON-RPC 2.0（ndjson；每行一消息）。stdio 顺序处理，
通知（session/update）在 prompt 处理期间实时写 stdout。
机制/策略分离依旧：后端可注入 EchoBackend（离线确定性）或 providers 真模型。
"""

from __future__ import annotations

import json
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, IO, Optional

from core.agent import Agent, AgentSpec
from core.loop import AgentLoop, allow_all_gate
from core.tools import Toolbox, default_toolbox
from interfaces.multimodal import ImageBlock, MultimodalComposer
from interfaces.wire import WireStream
from session.jsonl_session import Session, SessionStore


class AcpError(Exception):
    """JSON-RPC error object 载体（code/message/data 三段）。"""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def to_rpc(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.data is not None:
            err["data"] = self.data
        return err


# JSON-RPC / ACP 错误码（沿 JSON-RPC 2.0 保留段 + 应用段）
ERR_PARSE = -32700
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603
ERR_SESSION_NOT_FOUND = -32001


@dataclass
class AcpCapabilities:
    """服务端能力声明（握手回包）。"""

    protocol_version: str = "1"
    agent_name: str = "einstein-harness"
    agent_version: str = "0.2.0"
    load_sessions: bool = True
    prompt_capabilities: dict[str, Any] = field(default_factory=lambda: {
        "text": True, "image": True, "audio": False, "embeddedContext": False,
    })

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocolVersion": self.protocol_version,
            "agentInfo": {"name": self.agent_name, "version": self.agent_version},
            "agentCapabilities": {
                "loadSession": self.load_sessions,
                "promptCapabilities": self.prompt_capabilities,
            },
            "authMethod": None,
        }


@dataclass
class AcpSessionContext:
    """一个 ACP 会话的运行时绑定（session 文件 + wire 流 + loop 工厂）。"""

    session_id: str
    session: Session
    wire: WireStream
    agent_factory: Callable[[], Agent]
    mode: str = "workspace_write"


class AcpAgentServer:
    """ACP 协议核心：方法分发 + 会话表 + 事件通知收集。

    传输无关：``handle_request`` 吃 (method, params) 吐 (result, error)，
    ``pending_notifications`` 收集本请求期间应推给客户端的通知。
    StdioAcpServer 负责真正的 stdio 读写循环。
    """

    def __init__(
        self,
        store_root: str | Path,
        agent_factory: Optional[Callable[[], Agent]] = None,
        toolbox: Optional[Toolbox] = None,
        gate: Optional[Any] = None,
        capabilities: Optional[AcpCapabilities] = None,
    ) -> None:
        self.store = SessionStore(store_root)
        self.agent_factory = agent_factory or (lambda: Agent(
            spec=AgentSpec(name="acp-agent", instructions="You are Einstein-Harness."),
            backend=_offline_backend_factory(),
            toolbox=toolbox or default_toolbox(),
        ))
        self.gate = gate
        self.capabilities = capabilities or AcpCapabilities()
        self.sessions: dict[str, AcpSessionContext] = {}
        self.initialized = False
        #: 最近一次 handle 产生的通知（session/update 等），stdio 循环实时外发
        self.pending_notifications: list[dict[str, Any]] = []
        self.multimodal = MultimodalComposer()

    # ---------------------------------------------------------------- 基础
    def _notify(self, method: str, params: dict[str, Any]) -> None:
        self.pending_notifications.append({"method": method, "params": params})

    def handle_request(self, method: str, params: dict[str, Any]) -> Any:
        """分发一个请求；返回 result 或抛 AcpError。"""
        params = params or {}
        handlers = {
            "initialize": self._h_initialize,
            "session/new": self._h_session_new,
            "session/load": self._h_session_load,
            "session/prompt": self._h_session_prompt,
            "session/set_mode": self._h_session_set_mode,
        }
        fn = handlers.get(method)
        if fn is None:
            raise AcpError(ERR_METHOD_NOT_FOUND, f"method not found: {method}")
        try:
            return fn(params)
        except AcpError:
            raise
        except Exception as exc:  # noqa: BLE001 — 协议层兜底转 JSON-RPC error
            raise AcpError(ERR_INTERNAL, f"{type(exc).__name__}: {exc}") from exc

    def _h_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        self.initialized = True
        return self.capabilities.to_dict()

    # ---------------------------------------------------------------- 会话
    def _h_session_new(self, params: dict[str, Any]) -> dict[str, Any]:
        cwd = params.get("cwd") or "."
        sess = self.store.new_main(label=f"acp:{cwd}")
        ctx = AcpSessionContext(
            session_id=sess.meta.session_id, session=sess,
            wire=WireStream(stream_id=sess.meta.session_id),
            agent_factory=self.agent_factory,
            mode=str(params.get("mode") or "workspace_write"),
        )
        self.sessions[ctx.session_id] = ctx
        return {"sessionId": ctx.session_id}

    def _h_session_load(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionId") or "")
        if not sid:
            raise AcpError(ERR_INVALID_PARAMS, "sessionId required")
        try:
            sess = Session.open(self.store.root, sid)
        except FileNotFoundError:
            raise AcpError(ERR_SESSION_NOT_FOUND, f"session not found: {sid}")
        ctx = AcpSessionContext(
            session_id=sid, session=sess,
            wire=WireStream(stream_id=sid),
            agent_factory=self.agent_factory,
        )
        self.sessions[sid] = ctx
        # 载入即重放（ACP 语义：load 后客户端应收到既有对话的 update 流）
        replayed = 0
        for ev in sess.events():
            wev_ctx = {"sessionId": sid}
            wev = ctx.wire.emit_from_record(ev)
            if wev is not None:
                self._notify("session/update", {
                    "sessionId": sid, "update": {
                        "sessionUpdate": _ACP_UPDATE_TYPE.get(wev.type, "agent_message_chunk"),
                        **wev.payload,
                    }
                })
                replayed += 1
        return {"sessionId": sid, "replayed": replayed}

    # ---------------------------------------------------------------- 对话
    def _extract_blocks(self, prompt: Any) -> tuple[str, list[ImageBlock]]:
        """ACP content blocks → (文本, 图像块列表)。缺文本且有图时给占位文本。"""
        texts: list[str] = []
        images: list[ImageBlock] = []
        blocks = prompt if isinstance(prompt, list) else [prompt]
        for b in blocks:
            if isinstance(b, str):
                texts.append(b)
                continue
            btype = (b.get("type") or "").lower() if isinstance(b, dict) else ""
            if btype == "text":
                texts.append(str(b.get("text", "")))
            elif btype == "image":
                images.append(ImageBlock(
                    data=str(b.get("data", "")),
                    mime_type=str(b.get("mimeType") or b.get("mime_type") or "image/png"),
                    source=("path" if b.get("path") else "base64"),
                    path=str(b.get("path")) if b.get("path") else None,
                ))
        return "\n".join(t for t in texts if t), images

    def _h_session_prompt(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionId") or "")
        ctx = self.sessions.get(sid)
        if ctx is None:
            raise AcpError(ERR_SESSION_NOT_FOUND, f"session not found: {sid}")
        text, images = self._extract_blocks(params.get("prompt") or [])
        if images and not text:
            text = "（请分析随附图像）"
        # 多模态：图像块先经 composer（vision API 或降级占位），拼进用户文本
        mm_note = self.multimodal.compose_note(images) if images else ""
        user_text = text + (f"\n\n[图像输入]\n{mm_note}" if mm_note else "")

        ctx.wire.emit("user_message", {"text": user_text})
        agent = ctx.agent_factory()
        loop = AgentLoop(agent, ctx.session.log, gate=self.gate or allow_all_gate)
        result = loop.run(user_text)
        # loop 产出的事件全部投影上 wire（去重：以事件 seq 为准）
        for ev in ctx.session.events():
            ctx.wire.emit_from_record(ev)
        ctx.wire.close_turn(result.final_text)
        for wev in ctx.wire.iter_from(-1):
            self._notify("session/update", {
                "sessionId": sid,
                "update": {"sessionUpdate": _ACP_UPDATE_TYPE.get(wev.type, "agent_message_chunk"),
                           **wev.payload},
            })
        return {"stopReason": _STOP_REASON.get(result.stopped_reason, "end_turn"),
                "finalText": result.final_text}

    def _h_session_set_mode(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = str(params.get("sessionId") or "")
        ctx = self.sessions.get(sid)
        if ctx is None:
            raise AcpError(ERR_SESSION_NOT_FOUND, f"session not found: {sid}")
        ctx.mode = str(params.get("mode") or ctx.mode)
        return {"sessionId": sid, "mode": ctx.mode}


_ACP_UPDATE_TYPE = {
    "user_message": "user_message_chunk",
    "agent_message": "agent_message_chunk",
    "tool_start": "tool_call",
    "tool_end": "tool_call_update",
    "steer": "agent_thought_chunk",
    "error": "error",
    "done": "agent_message_chunk",
    "note": "agent_thought_chunk",
}

_STOP_REASON = {"": "end_turn", "max_steps": "max_turn_requests", "paused_ask": "refusal",
                "gate_denied": "refusal"}


def _offline_backend_factory() -> Any:
    """默认离线后端：无 LLM 时确定性应答（优雅降级，不冒充智能）。"""
    from core.agent import EchoBackend
    return EchoBackend([{"text": "[offline backend] ACP 会话已建立（未配置 LLM 后端，回声应答）。"}])


# ---------------------------------------------------------------- stdio 传输

class StdioAcpServer:
    """stdio 传输循环：换行分隔 JSON-RPC 2.0。

    每行一个消息；请求（带 id）→ 处理并回包 + 排空通知；通知/批量忽略不崩。
    stdin 关闭即退出。进程化运行：``python3 -m interfaces.acp_server``。
    """

    def __init__(self, server: AcpAgentServer, stdin: Optional[IO] = None, stdout: Optional[IO] = None) -> None:
        self.server = server
        self.stdin = stdin or sys.stdin
        self.stdout = stdout or sys.stdout
        self.served = 0

    def _send(self, payload: dict[str, Any]) -> None:
        self.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.stdout.flush()

    def serve_forever(self) -> int:
        for line in self.stdin:
            line = line.strip()
            if not line:
                continue
            self.served += 1
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                self._send({"jsonrpc": "2.0", "id": None,
                            "error": {"code": ERR_PARSE, "message": f"parse error: {exc}"}})
                continue
            if not isinstance(msg, dict):
                continue
            msg_id = msg.get("id")
            method = msg.get("method", "")
            params = msg.get("params") or {}
            if msg_id is None:
                continue  # 纯通知：客户端单向下发，忽略不崩
            self.server.pending_notifications = []
            try:
                result = self.server.handle_request(method, params)
                self._send({"jsonrpc": "2.0", "id": msg_id, "result": result})
            except AcpError as exc:
                self._send({"jsonrpc": "2.0", "id": msg_id, "error": exc.to_rpc()})
                continue
            except Exception as exc:  # noqa: BLE001
                self._send({"jsonrpc": "2.0", "id": msg_id,
                            "error": {"code": ERR_INTERNAL, "message": f"{type(exc).__name__}: {exc}"}})
                continue
            for note in self.server.pending_notifications:
                self._send({"jsonrpc": "2.0", "method": note["method"], "params": note["params"]})
            self.server.pending_notifications = []
        return 0

    def serve_lines(self, lines: list[str]) -> list[dict[str, Any]]:
        """离线喂行测试：返回全部外发消息（请求回包 + 通知，按序）。"""
        out: list[dict[str, Any]] = []
        orig_send = self._send
        self._send = lambda payload: out.append(payload)  # type: ignore[method-assign]
        try:
            import io as _io
            self.stdin = _io.StringIO("\n".join(lines) + "\n")
            self.serve_forever()
        finally:
            self._send = orig_send  # type: ignore[method-assign]
        return out


def main(argv: Optional[list[str]] = None) -> int:
    """``python3 -m interfaces.acp_server [--root DIR]`` — stdio 服务入口。"""
    argv = list(argv or [])
    root = "."
    i = 0
    while i < len(argv):
        if argv[i] == "--root" and i + 1 < len(argv):
            root = argv[i + 1]
            i += 2
        else:
            i += 1
    srv = AcpAgentServer(store_root=Path(root) / "acp_sessions")
    return StdioAcpServer(srv).serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
