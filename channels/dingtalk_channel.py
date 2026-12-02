"""channels.dingtalk_channel — 钉钉企业机器人 webhook 通道（与飞书同构，独立于 OpenClaw）。

协议事实（钉钉开放平台官方口径）：

入站（企业内部机器人回调，HTTP POST，参数在 query）：
- query: timestamp=<ms>&sign=<urlencoded>；校验 sign：
  sign = urlquote(base64(hmac_sha256(key=secret, msg=f"{timestamp}\\n{secret}")))
- 时间戳与服务器偏差 > 1 小时拒绝（重放保护）；本通道实现为可配 max_age。
- body = {"msgtype": "text", "text": {"content": "..."}, "senderStaffId": ...,
          "conversationId": ..., "conversationType": "1"(私聊)|"2"(群聊),
          "sessionWebhook": "..."} —— 群聊被 @ 才答（isAtInList / text @ 段）。
- 回复 v0 走 ChannelManager 统一守门外发（机器人 webhook 或 sessionWebhook）。

出站（自定义机器人 webhook）：
- POST https://oapi.dingtalk.com/robot/send?access_token=<token>&timestamp=<ms>&sign=<sign>
- body = {"msgtype": "text", "text": {"content": "..."}}

守门：所有外发经 ChannelManager（workspace_write 级审计），本模块不做旁路。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.parse
from typing import Any, Callable, Optional

from .base import ChannelConfig, ChannelError, InboundMessage

DINGTALK_CONVERSATION_PRIVATE = "1"
DINGTALK_CONVERSATION_GROUP = "2"


def dingtalk_sign(secret: str, timestamp_ms: int) -> str:
    """加签算法（官方口径）：hmac_sha256(key=secret, msg=f"{ts}\\n{secret}") → b64 → urlencode。"""
    if not secret:
        raise ChannelError("dingtalk sign requires secret (set EH_DINGTALK_SECRET)")
    string_to_sign = f"{timestamp_ms}\n{secret}"
    hmac_code = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"),
                         digestmod=hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(hmac_code))


def verify_callback_sign(secret: str, timestamp_ms: int, sign: str,
                         max_age_seconds: int = 3600,
                         clock: Optional[Callable[[], float]] = None) -> None:
    """回调验签 + 新鲜度检查（重放保护；偏差超限显式拒绝）。"""
    now_ms = int((clock or (lambda: __import__("time").time))() * 1000)
    if abs(now_ms - int(timestamp_ms)) > max_age_seconds * 1000:
        raise ChannelError(f"dingtalk callback timestamp stale: {timestamp_ms} vs {now_ms}")
    expect = dingtalk_sign(secret, int(timestamp_ms))
    if not hmac.compare_digest(expect, str(sign)):
        raise ChannelError("dingtalk callback sign mismatch")


class DingtalkChannel:
    """钉钉企业机器人回调处理 + 自定义机器人外发（全部守门经 ChannelManager）。"""

    def __init__(self, cfg: ChannelConfig, manager: Any,
                 responder: Callable[[InboundMessage], str],
                 clock: Callable[[], float] = lambda: __import__("time").time()) -> None:
        self.cfg = cfg
        self.manager = manager
        self.responder = responder          # InboundMessage -> 回复文本（EH loop 的落点）
        self.clock = clock

    # ------------------------------------------------------------ 入站总入口
    def handle_callback(self, body: dict[str, Any], *, timestamp: str = "", sign: str = "") -> dict[str, Any]:
        """HTTP POST /dingtalk/callback?timestamp=..&sign=.. 的处理（query 由 HTTP 壳拆好传入）。"""
        secret = self.cfg.secret()
        if secret:
            verify_callback_sign(secret, int(timestamp), sign,
                                 max_age_seconds=self.cfg.signature_max_age_seconds,
                                 clock=self.clock)
        msg = self._parse_message(body)
        if msg is None:
            return {"ok": True, "ignored": "not-for-bot"}
        reply = self.responder(msg)
        return {"ok": True, "reply": self.manager.send(self.cfg, reply, inbound=msg)}

    # ------------------------------------------------------------ helpers
    def _parse_message(self, body: dict[str, Any]) -> Optional[InboundMessage]:
        ctype = str(body.get("conversationType") or "")
        text = str((body.get("text") or {}).get("content") or "").strip()
        sender = str(body.get("senderStaffId") or body.get("senderUserId") or "")
        chat_id = str(body.get("conversationId") or "")
        if ctype == DINGTALK_CONVERSATION_PRIVATE:
            return InboundMessage(channel="dingtalk", sender_id=sender, chat_id=chat_id,
                                  chat_type="private", text=text,
                                  event_id=str(body.get("messageId") or ""), raw=body)
        if ctype == DINGTALK_CONVERSATION_GROUP:
            if self.cfg.group_trigger != "always" and not self._bot_at_in_group(body, text):
                return None      # 群聊未被 @ → 不触发
            return InboundMessage(channel="dingtalk", sender_id=sender, chat_id=chat_id,
                                  chat_type="group", text=_strip_at_prefix(text),
                                  event_id=str(body.get("messageId") or ""), raw=body)
        return None

    def _bot_at_in_group(self, body: dict[str, Any], text: str) -> bool:
        # 官方字段 isAtInList（新旧版本键名不同都认）；兜底：文本以 @ 开头视为被 @
        if body.get("isAtInList") is True or body.get("isAdmin") is True:
            return True
        at_users = body.get("atUsers") or body.get("atDingtalkIds") or []
        if at_users:
            return True
        return text.strip().startswith("@")

    # ------------------------------------------------------------ 出站
    def send_webhook_url(self, base_url: str) -> str:
        """自定义机器人出站 URL（加签模式附加 timestamp+sign query）。"""
        secret = self.cfg.secret()
        if not secret:
            return base_url
        ts = int(self.clock() * 1000)
        sep = "&" if "?" in base_url else "?"
        return f"{base_url}{sep}timestamp={ts}&sign={dingtalk_sign(secret, ts)}"

    def send_webhook_payload(self, text: str) -> dict[str, Any]:
        return {"msgtype": "text", "text": {"content": text}}


def _strip_at_prefix(text: str) -> str:
    """剥掉群消息开头的 @机器人 段，正文交给 loop。"""
    t = text.strip()
    while t.startswith("@"):
        parts = t.split(None, 1)
        t = parts[1].strip() if len(parts) > 1 else ""
    return t
