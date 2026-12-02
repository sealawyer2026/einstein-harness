"""channels.feishu_channel — 飞书通道（开放平台事件订阅 webhook 模式，独立于 OpenClaw）。

协议事实（飞书开放平台官方文档口径）：

入站（事件订阅 v2，回调 URL POST JSON）：
- URL 验证：body = {"type": "url_verification", "challenge": "...", "token": "..."}，
  原样回 {"challenge": "<challenge>"}；配了 encrypt_key 时 body = {"encrypt": "<b64>"}，
  解密后同上（AES-256-CBC，key=sha256(encrypt_key)，iv=密文前 16 字节）。
- 消息事件：header.event_type = "im.message.receive_v1"；header.token 需校验；
  event.message.chat_type = "p2p"（私聊直答）| "group"（群聊被 @ 才答）。
- event_id 幂等：飞书会重推事件，同一 event_id 已处理过则直接回 200 不再进 loop。

出站（自定义机器人 webhook，或开放平台 im/v1/messages；v0 走 webhook 通道）：
- POST https://open.feishu.cn/open-apis/bot/v2/hook/<token>
- body = {"msg_type": "text", "content": {"text": "..."}}
- 开了「签名校验」时附加 timestamp + sign：
  sign = base64(hmac_sha256(key=f"{timestamp}\\n{secret}", msg=b""))

守门：所有外发经 ChannelManager（workspace_write 级审计），本模块不做旁路。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Callable, Optional

from .base import ChannelConfig, ChannelError, InboundMessage

FEISHU_URL_VERIFICATION = "url_verification"
FEISHU_MESSAGE_EVENT = "im.message.receive_v1"


# ---------------------------------------------------------------- 签名/加解密

def feishu_bot_sign(secret: str, timestamp: int) -> str:
    """自定义机器人「签名校验」算法（官方口径：key=ts\\nsecret，msg 为空）。"""
    if not secret:
        raise ChannelError("feishu sign requires secret (set EH_FEISHU_SECRET)")
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


def _require_crypto():
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.padding import PKCS7
        return Cipher, algorithms, modes, PKCS7
    except ImportError as exc:  # pragma: no cover - 环境差异
        raise ChannelError(
            "feishu encrypted events need the 'cryptography' package "
            "(pip install cryptography) — 诚实降级：不静默走明文"
        ) from exc


def feishu_event_decrypt(encrypt_key: str, encrypted_b64: str) -> dict[str, Any]:
    """飞书 v2 事件解密：AES-256-CBC，key=sha256(encrypt_key)，iv=密文前16字节。"""
    Cipher, algorithms, modes, PKCS7 = _require_crypto()
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    data = base64.b64decode(encrypted_b64)
    if len(data) < 32:
        raise ChannelError("feishu encrypted payload too short")
    iv, body = data[:16], data[16:]
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    plain = decryptor.update(body) + decryptor.finalize()
    unpadder = PKCS7(128).unpadder()
    plain = unpadder.update(plain) + unpadder.finalize()
    return json.loads(plain.decode("utf-8"))


def _encrypt_for_selftest(encrypt_key: str, plain: dict[str, Any]) -> str:
    """自测辅助：按同一算法加密（生产只用于 round-trip 校验）。"""
    Cipher, algorithms, modes, PKCS7 = _require_crypto()
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    iv = b"0123456789abcdef"
    padder = PKCS7(128).padder()
    padded = padder.update(json.dumps(plain, ensure_ascii=False).encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    body = iv + encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(body).decode("utf-8")


# ---------------------------------------------------------------- 回调入站

class FeishuChannel:
    """飞书事件订阅回调处理 + 自定义机器人外发（全部守门经 ChannelManager）。"""

    def __init__(self, cfg: ChannelConfig, manager: Any,
                 responder: Callable[[InboundMessage], str],
                 clock: Callable[[], float] = time.time) -> None:
        self.cfg = cfg
        self.manager = manager
        self.responder = responder          # InboundMessage -> 回复文本（EH loop 的落点）
        self.clock = clock
        self._seen_event_ids: set[str] = set()   # event_id 幂等（进程内；JSONL 审计留全量）

    # ------------------------------------------------------------ 入站总入口
    def handle_callback(self, body: dict[str, Any]) -> dict[str, Any]:
        """HTTP POST /feishu/callback 的 body → 协议应答（dict，由 HTTP 壳转 JSON）。"""
        payload = self._unwrap_encrypted(body)
        ptype = str(payload.get("type") or (payload.get("header") or {}).get("event_type") or "")

        # ① URL 验证握手（challenge 原样回）
        if ptype == FEISHU_URL_VERIFICATION:
            if self.cfg.verification_token_env:
                expected = self.cfg.verification_token()
                got = str(payload.get("token") or "")
                if expected and got != expected:
                    raise ChannelError("feishu url_verification token mismatch")
            return {"challenge": str(payload.get("challenge", ""))}

        # ② 事件消息
        if ptype == FEISHU_MESSAGE_EVENT:
            header = payload.get("header") or {}
            self._verify_token(str(header.get("token") or ""))
            event_id = str(header.get("event_id") or "")
            if event_id and event_id in self._seen_event_ids:
                return {"ok": True, "duplicate": True}   # 重推幂等：不重复进 loop
            if event_id:
                self._seen_event_ids.add(event_id)
            msg = self._parse_message(payload.get("event") or {}, event_id=event_id)
            if msg is None:
                return {"ok": True, "ignored": "not-for-bot"}
            reply = self.responder(msg)
            return {"ok": True, "reply": self.manager.send(self.cfg, reply, inbound=msg)}

        raise ChannelError(f"unknown feishu callback type: {ptype!r}")

    # ------------------------------------------------------------ helpers
    def _unwrap_encrypted(self, body: dict[str, Any]) -> dict[str, Any]:
        if "encrypt" in body:
            key = self.cfg.encrypt_key()
            if not key:
                raise ChannelError("encrypted feishu callback but encrypt_key not configured")
            return feishu_event_decrypt(key, str(body["encrypt"]))
        return body

    def _verify_token(self, got: str) -> None:
        expected = self.cfg.verification_token()
        if expected and got != expected:
            raise ChannelError("feishu event token mismatch")

    def _parse_message(self, event: dict[str, Any], *, event_id: str) -> Optional[InboundMessage]:
        message = event.get("message") or {}
        sender = (event.get("sender") or {}).get("sender_id") or {}
        chat_type = str(message.get("chat_type") or "")
        text = _extract_text(message.get("content") or {})
        mentions = list(message.get("mentions") or [])

        if chat_type == "p2p":
            return InboundMessage(channel="feishu", sender_id=str(sender.get("open_id") or sender.get("user_id") or ""),
                                  chat_id=str(message.get("chat_id") or ""), chat_type="private",
                                  text=text, mentions=mentions, event_id=event_id, raw=event)
        if chat_type == "group":
            if self.cfg.group_trigger != "always" and not self._bot_mentioned(mentions):
                return None      # 群聊未被 @ → 不触发（协议纪律）
            return InboundMessage(channel="feishu", sender_id=str(sender.get("open_id") or sender.get("user_id") or ""),
                                  chat_id=str(message.get("chat_id") or ""), chat_type="group",
                                  text=text, mentions=mentions, event_id=event_id, raw=event)
        return None   # 未知会话类型忽略

    def _bot_mentioned(self, mentions: list[dict[str, Any]]) -> bool:
        bot_id = self.cfg.bot_id()
        if not bot_id:
            return bool(mentions)   # 未配 bot_id：任意 mention 即触发
        return any(str(m.get("id", {}).get("open_id") or m.get("id") or "") == bot_id for m in mentions)

    # ------------------------------------------------------------ 出站
    def send_webhook_payload(self, text: str) -> dict[str, Any]:
        """自定义机器人出站 body（签名配置时附加 timestamp+sign）。"""
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
        secret = self.cfg.secret()
        if secret:
            ts = int(self.clock())
            payload["timestamp"] = str(ts)
            payload["sign"] = feishu_bot_sign(secret, ts)
        return payload


def _extract_text(content: dict[str, Any]) -> str:
    """飞书 message.content JSON → 纯文本（text 元素；@ 段剥成空格）。"""
    if not isinstance(content, dict):
        return ""
    raw = str(content.get("text") or "")
    # mentions 以 @xxx 占位出现在 text 里，剥掉后交给 loop（群内触发已单独校验）
    out_lines = []
    for line in raw.splitlines():
        if line.strip().startswith("@"):
            line = line.strip()[len(line.strip().split()[0]):].strip() if line.strip() else ""
        out_lines.append(line)
    return "\n".join(out_lines).strip()
