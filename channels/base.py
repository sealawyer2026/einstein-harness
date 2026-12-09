"""channels.base — 通道层公共骨架：配置 / 入站消息 / 守门外发 / 回环传输注入。

设计要点（零框架代码复制，思想与 guard/web_server 一致）：
- **配置与密钥分离**：webhook_registry.yaml 只存环境变量 *名字*，真实密钥运行时
  从环境读取（os.environ）。配置文件可提交，密钥永不落盘。
- **传输可注入**：transport 是 ``Callable[[url, payload_dict], TransportResult]``。
  生产默认走 urllib POST；测试注入 recorder（mock），协议逻辑离线可验证。
- **外发过守门**：任何回复/推送在真正出网前先过 ``Gate``（默认 workspace_write 档
  PolicyGatekeeper），决策落 append-only 审计 JSONL——通道不做守门旁路。
- **ASK 闭环**：守门 ASK 时发送挂起（pending），人类 approve 后由 manager 放行
  （与 core.loop 审批语义同构：审批合法化 ASK，永不覆盖硬 DENY）。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from core.loop import GateDecision, ALLOW, DENY, ASK

TransportFn = Callable[[str, dict[str, Any]], "TransportResult"]


class ChannelError(RuntimeError):
    """通道配置/协议/守门错误（显式报错，不静默降级）。"""


class PendingApproval(ChannelError):
    """外发动作被守门挂起（ASK）——审批后经 ChannelManager.approve 放行。"""


@dataclass
class TransportResult:
    """一次外发传输的结果（mock 与真实 urllib 同形）。"""

    ok: bool
    status: int = 0
    body: str = ""
    url: str = ""
    error: str = ""


@dataclass
class InboundMessage:
    """通道收到的入站消息（协议差异归一化后的统一视图）。"""

    channel: str                       # "feishu" | "dingtalk" | ...
    sender_id: str = ""
    chat_id: str = ""
    chat_type: str = ""                # "private" | "group"
    text: str = ""
    mentions: list[dict[str, Any]] = field(default_factory=list)
    event_id: str = ""                 # 协议侧去重键
    raw: dict[str, Any] = field(default_factory=dict)   # 原始 payload（审计/排障用）


@dataclass
class ChannelConfig:
    """一个通道的声明式配置（值=环境变量名；secret/token 永不入库）。"""

    name: str
    transport: str = "webhook"
    webhook_url_env: str = ""
    secret_env: str = ""               # 加签密钥（出站 sign / 入站校验）
    encrypt_key_env: str = ""          # 事件加密密钥（飞书 v2 / 钉钉回调）
    verification_token_env: str = ""   # 事件订阅 verification token
    bot_id_env: str = ""               # 群聊 @ 触发比对（可空=任意 mention 触发）
    group_trigger: str = "mention"     # mention（群内被@才答）| always
    signature_max_age_seconds: int = 300   # 时间戳新鲜度（重放保护）
    reply_gate_tier: str = "workspace_write"

    # ---- 密钥读取（只在运行时走环境） ----
    def _env(self, key: str) -> str:
        if not key:
            return ""
        return os.environ.get(key, "")

    def webhook_url(self) -> str:
        return self._env(self.webhook_url_env)

    def secret(self) -> str:
        return self._env(self.secret_env)

    def encrypt_key(self) -> str:
        return self._env(self.encrypt_key_env)

    def verification_token(self) -> str:
        return self._env(self.verification_token_env_env()) if False else self._env(self.verification_token_env)

    def bot_id(self) -> str:
        return self._env(self.bot_id_env)

    def to_public_dict(self) -> dict[str, Any]:
        """可审计的配置视图：只有环境变量名，绝无密钥值。"""
        return {
            "name": self.name, "transport": self.transport,
            "webhook_url_env": self.webhook_url_env, "secret_env": self.secret_env,
            "encrypt_key_env": self.encrypt_key_env,
            "verification_token_env": self.verification_token_env,
            "bot_id_env": self.bot_id_env, "group_trigger": self.group_trigger,
            "signature_max_age_seconds": self.signature_max_age_seconds,
            "reply_gate_tier": self.reply_gate_tier,
        }


def load_channel_registry(path: str | Path) -> dict[str, Any]:
    """解析 webhook_registry.yaml → {"version", "defaults", "channels": {name: ChannelConfig}}.

    校验：transport 必须 webhook；同名通道去重报错；未知触发模式报错。
    """
    p = Path(path)
    if not p.exists():
        raise ChannelError(f"channel registry not found: {p}")
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    defaults = dict(data.get("defaults") or {})
    channels: dict[str, ChannelConfig] = {}
    for name, raw in (data.get("channels") or {}).items():
        raw = dict(raw or {})
        cfg = ChannelConfig(
            name=str(name),
            transport=str(raw.get("transport", defaults.get("transport", "webhook"))),
            webhook_url_env=str(raw.get("webhook_url_env", "")),
            secret_env=str(raw.get("secret_env", "")),
            encrypt_key_env=str(raw.get("encrypt_key_env", "")),
            verification_token_env=str(raw.get("verification_token_env", "")),
            bot_id_env=str(raw.get("bot_id_env", "")),
            group_trigger=str(raw.get("group_trigger", defaults.get("group_trigger", "mention"))),
            signature_max_age_seconds=int(raw.get(
                "signature_max_age_seconds", defaults.get("signature_max_age_seconds", 300))),
            reply_gate_tier=str(raw.get("reply_gate_tier", defaults.get("reply_gate_tier", "workspace_write"))),
        )
        if cfg.transport != "webhook":
            raise ChannelError(f"channel '{name}': unsupported transport {cfg.transport!r} (webhook only in v0)")
        if cfg.group_trigger not in ("mention", "always"):
            raise ChannelError(f"channel '{name}': unknown group_trigger {cfg.group_trigger!r}")
        if name in channels:
            raise ChannelError(f"duplicate channel: {name}")
        channels[str(name)] = cfg
    return {"version": int(data.get("version", 1)), "defaults": defaults, "channels": channels}


# ---------------------------------------------------------------------------
# 守门外发（外发消息 = workspace_write 级动作：提议 ≠ 放行，决策落审计）
# ---------------------------------------------------------------------------

class _GateAuditTrail:
    """与 guard.gatekeeper.AuditTrail 同形的 append-only JSONL（通道侧独立落点）。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, rec: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def tail(self, n: int = 10) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = [ln for ln in self.path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [json.loads(ln) for ln in lines[-n:]]


@dataclass
class OutboundAction:
    """待外发动作的 duck-typed Action（与 core.events.Action/Gate 协议同形）。"""

    id: str
    tool: str                          # "send_feishu" / "send_dingtalk"
    arguments: dict[str, Any]


class _SendGate:
    """通道外发守门：复用 guard 三档语义，审计带通道名与接收方预览（无密钥）。"""

    def __init__(self, gate: Callable[[OutboundAction, Any, dict], GateDecision],
                 audit_path: str | Path) -> None:
        self.gate = gate
        self.audit = _GateAuditTrail(audit_path)

    def decide(self, action: OutboundAction, ctx: dict[str, Any]) -> GateDecision:
        d = self.gate(action, None, ctx)   # gate 契约只读 action/ctx；agent 传 None
        self.audit.record({
            "ts": time.time(),
            "decision_id": uuid.uuid4().hex[:10],
            "action_id": action.id,
            "tool": action.tool,
            "arguments_preview": json.dumps(action.arguments, ensure_ascii=False)[:300],
            "verdict": d.verdict,
            "reason": d.reason,
        })
        return d


class ChannelManager:
    """通道编排：入站 → responder（EH loop）→ 守门外发 → 审计。

    responder 注入保持机制/策略分离：测试用 EchoBackend loop，生产用真模型 loop；
    通道层不知道也不关心回答是谁生成的。
    """

    def __init__(
        self,
        transports: Optional[dict[str, TransportFn]] = None,
        gate: Optional[Callable[[OutboundAction, Any, dict], GateDecision]] = None,
        audit_path: str | Path = "channels/channel_audit.jsonl",
        clock: Callable[[], float] = time.time,
    ) -> None:
        #: channel name → 传输函数（默认真实 urllib，测试注入 recorder）
        self.transports: dict[str, TransportFn] = dict(transports or {})
        self.gate = _SendGate(gate or _default_send_gate, audit_path)
        self.clock = clock
        #: pending_id → (channel_cfg, text, inbound)——ASK 审批闭环的挂起队列
        self._pending: dict[str, dict[str, Any]] = {}
        #: 升级闸（hotplug 注入）：返回 False 则 send 直接拒绝（升级排水期不收新工作）
        self.upgrade_gate: Optional[Callable[[], bool]] = None

    # ------------------------------------------------------------ transport
    def register_transport(self, channel: str, fn: TransportFn) -> None:
        self.transports[channel] = fn

    def _transport(self, channel: str) -> TransportFn:
        if channel in self.transports:
            return self.transports[channel]
        return _urllib_transport          # 默认真实传输（生产路径）

    # ------------------------------------------------------------ 发送
    def send(self, cfg: ChannelConfig, text: str, inbound: Optional[InboundMessage] = None,
             *, url_override: str = "") -> dict[str, Any]:
        """外发文本：先守门（workspace_write 级审计），allow 才真正出网。"""
        url = url_override or cfg.webhook_url()
        if not url:
            raise ChannelError(f"channel '{cfg.name}': no webhook url (set {cfg.webhook_url_env})")
        if self.upgrade_gate is not None and not self.upgrade_gate():
            raise ChannelError(f"channel '{cfg.name}': upgrade drain in progress (no new work)")
        action = OutboundAction(
            id=uuid.uuid4().hex[:10],
            tool=f"send_{cfg.name}",
            arguments={"text": text[:500], "channel": cfg.name,
                       "chat_id": (inbound.chat_id if inbound else "")},
        )
        d = self.gate.decide(action, {"channel": cfg.name, "stage": "reply"})
        if d.verdict == DENY:
            return {"ok": False, "verdict": "deny", "reason": d.reason}
        if d.verdict == ASK:
            pid = uuid.uuid4().hex[:10]
            self._pending[pid] = {"cfg": cfg, "text": text, "inbound": inbound,
                                  "url": url, "action_id": action.id}
            return {"ok": False, "verdict": "ask", "pending_id": pid, "reason": d.reason}
        return self._do_send(cfg, text, inbound, url=url)

    def approve(self, pending_id: str) -> dict[str, Any]:
        """人类放行挂起的外发（审批合法化 ASK；pending 一次性消费）。"""
        item = self._pending.pop(pending_id, None)
        if item is None:
            raise ChannelError(f"unknown or already-spent pending_id: {pending_id}")
        return self._do_send(item["cfg"], item["text"], item["inbound"], url=item["url"],
                             approved_pending=pending_id)

    def pending(self) -> list[str]:
        return sorted(self._pending)

    def _do_send(self, cfg: ChannelConfig, text: str, inbound: Optional[InboundMessage],
                 *, url: str, approved_pending: str = "") -> dict[str, Any]:
        fn = self._transport(cfg.name)
        try:
            res = fn(url, {"text": text, "chat_id": inbound.chat_id if inbound else ""})
        except Exception as exc:  # noqa: BLE001 — 传输失败如实上报，不崩通道
            return {"ok": False, "verdict": "allow", "sent": False,
                    "error": f"{type(exc).__name__}: {exc}", "approved_pending": approved_pending}
        return {"ok": res.ok, "verdict": "allow", "sent": res.ok, "status": res.status,
                "body": res.body[:500], "approved_pending": approved_pending}


def _default_send_gate(action: OutboundAction, agent: Any, ctx: dict[str, Any]) -> GateDecision:
    """无守门时的默认闸门：外发一律 ASK（fail-closed，与 LLMGatekeeper 同哲学）。

    生产应注入 PolicyGatekeeper(workspace_write)——allow+审计；这里默认最严档。
    """
    return GateDecision(verdict=ASK, reason=f"default fail-closed gate for {action.tool}")


def _urllib_transport(url: str, payload: dict[str, Any]) -> TransportResult:
    """真实出网传输（标准库 urllib；生产默认）。"""
    import urllib.request
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return TransportResult(ok=True, status=resp.status, body=resp.read().decode("utf-8", "replace"), url=url)
    except Exception as exc:  # noqa: BLE001 — 网络/HTTP 错误如实包装
        code = getattr(exc, "code", 0)
        return TransportResult(ok=False, status=code, url=url, error=f"{type(exc).__name__}: {exc}")
