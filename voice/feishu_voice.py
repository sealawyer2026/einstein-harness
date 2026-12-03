"""voice.feishu_voice — 飞书语音消息接入层（0.4.0）：语音进 → STT → EH loop → TTS 回复。

对接既有 channels 层（不动其核心逻辑）：
- 入站复用 ``channels.feishu_channel.FeishuChannel`` 的事件解析（im.message.receive_v1），
  本层新增：识别 ``message.msg_type == "audio"`` 的语音事件，下载/接收音频字节，
  经 ``voice.audio.AudioPipeline`` 转写后交给 responder（EH loop）；
- 出站复用 ``channels.base.ChannelManager``（守门外发不变）；语音回复形态由
  ``reply_mode`` 表达（voice=已合成语音 / text=TTS 降级文本兜底），发送器注入以便测试。

诚实降级：下载失败/STT 不可用/TTS 不可用都在结果里标注，绝不臆造转写或吞消息。
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from channels.base import ChannelConfig, ChannelManager, InboundMessage
from .audio import AudioPipeline


class FeishuVoiceError(RuntimeError):
    """飞书语音消息处理错误（协议/配置）。"""


@dataclass
class VoiceInteraction:
    """一次语音交互的统一视图（审计/观测友好）。"""

    event_id: str = ""
    chat_id: str = ""
    sender_id: str = ""
    audio_key: str = ""
    duration_ms: int = 0
    stt_text: str = ""
    stt_ok: bool = False
    reply_text: str = ""
    reply_mode: str = ""            # voice | text | error
    audio_path: str = ""
    degraded_reason: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


class FeishuVoiceHandler:
    """飞书语音消息处理器：挂在既有 FeishuChannel 的消息解析之上（增量叠加）。

    用法（生产）：
        handler = FeishuVoiceHandler(pipeline, manager, feishu_cfg, responder=loop_reply)
        # HTTP 壳里：body 是飞书回调 JSON
        result = handler.handle_callback(body)
    用法（测试）：
        downloader 注入 fake（不发网络）；sender 注入 recorder（不出网）。

    responder 契约与 channels 层一致：InboundMessage → 回复文本（EH loop 落点）。
    """

    def __init__(
        self,
        pipeline: AudioPipeline,
        manager: ChannelManager,
        cfg: ChannelConfig,
        responder: Callable[[InboundMessage], str],
        *,
        downloader: Optional[Callable[[str], bytes]] = None,
        sender: Optional[Callable[[str], dict[str, Any]]] = None,
        msg_type_getter: Optional[Callable[[dict[str, Any]], str]] = None,
    ) -> None:
        self.pipeline = pipeline
        self.manager = manager
        self.cfg = cfg
        self.responder = responder
        # 生产默认：飞书开放平台下载接口（需要 tenant_access_token，v0 由运维侧配置代理或
        # 预下载后走 handle_voice_bytes 直送；此处默认实现仅在有 token 环境变量时启用）
        self.downloader = downloader or self._default_download
        self.sender = sender or self._default_send
        self.msg_type_getter = msg_type_getter or (lambda m: str((m or {}).get("msg_type") or ""))
        self._seen_event_ids: set[str] = set()

    # ============================================================ 入站总入口
    def handle_callback(self, body: dict[str, Any]) -> dict[str, Any]:
        """飞书回调 body → 处理结果（URL 验证沿用既有协议，文本消息转交文本 responder）。"""
        payload = body
        header = payload.get("header") or {}
        event_type = str(payload.get("type") or header.get("event_type") or "")
        if event_type == "url_verification":
            return {"challenge": str(payload.get("challenge", ""))}   # 握手（与既有协议一致）
        if event_type != "im.message.receive_v1":
            raise FeishuVoiceError(f"unknown feishu callback type: {event_type!r}")

        event_id = str(header.get("event_id") or "")
        if event_id and event_id in self._seen_event_ids:
            return {"ok": True, "duplicate": True}                    # 幂等（与既有语义一致）
        if event_id:
            self._seen_event_ids.add(event_id)

        message = (payload.get("event") or {}).get("message") or {}
        sender = ((payload.get("event") or {}).get("sender") or {}).get("sender_id") or {}
        msg_type = self.msg_type_getter(message)

        if msg_type == "audio":
            return self._handle_audio_event(message, sender, event_id)
        # 文本消息：走标准文本 responder（本处理器不接管，回注给通道层协议）
        raise FeishuVoiceError("not an audio message; use channels.FeishuChannel for text")

    # ============================================================ 语音事件
    def _handle_audio_event(self, message: dict[str, Any], sender: dict[str, Any],
                            event_id: str) -> dict[str, Any]:
        content = {}
        try:
            content = json.loads(message.get("content") or "{}")
        except json.JSONDecodeError:
            content = {}
        audio_key = str(content.get("file_key") or "")
        duration_ms = int(content.get("duration") or 0)

        inbound = InboundMessage(
            channel="feishu",
            sender_id=str(sender.get("open_id") or sender.get("user_id") or ""),
            chat_id=str(message.get("chat_id") or ""),
            chat_type="private" if str(message.get("chat_type")) == "p2p" else "group",
            text="",                             # 语音先无文本；转写后回填
            event_id=event_id,
            raw={"message": message, "voice": True},
        )

        audio_bytes = b""
        download_degraded = ""
        if audio_key:
            try:
                audio_bytes = self.downloader(audio_key)
            except Exception as exc:  # noqa: BLE001 — 下载失败如实降级
                download_degraded = f"audio download failed: {type(exc).__name__}: {exc}"
        else:
            download_degraded = "audio event missing file_key"

        if not audio_bytes:
            reply_text = "语音下载失败，请改用文字。" + (f"（{download_degraded}）" if download_degraded else "")
            self._send_reply(inbound, reply_text, mode="error", degraded=download_degraded)
            return {"ok": True, "voice": VoiceInteraction(
                event_id=event_id, chat_id=inbound.chat_id, sender_id=inbound.sender_id,
                audio_key=audio_key, duration_ms=duration_ms,
                reply_text=reply_text, reply_mode="error",
                degraded_reason=download_degraded).to_dict()}

        result = self.pipeline.handle_voice_message(
            audio_bytes, responder=lambda txt: self.responder(
                InboundMessage(**{**inbound.__dict__, "text": txt})))
        tr = result["stt"]
        speech = result["speech"]
        mode = result["reply_mode"]
        self._send_reply(inbound, result["reply_text"], mode=mode,
                         degraded=speech.degraded_reason or (tr.degraded_reason if not tr.ok else ""))
        interaction = VoiceInteraction(
            event_id=event_id, chat_id=inbound.chat_id, sender_id=inbound.sender_id,
            audio_key=audio_key, duration_ms=duration_ms,
            stt_text=tr.text, stt_ok=tr.ok,
            reply_text=result["reply_text"], reply_mode=mode,
            audio_path=speech.audio_path,
            degraded_reason=speech.degraded_reason or (tr.degraded_reason if not tr.ok else ""),
        )
        return {"ok": True, "voice": interaction.to_dict()}

    # ============================================================ 出站
    def _send_reply(self, inbound: InboundMessage, text: str, *, mode: str,
                    degraded: str = "") -> None:
        """回复经守门外发（与 channels 层同一 ChannelManager 审计），语音形态由 sender 决定。"""
        self.manager.send(self.cfg, text, inbound=inbound)
        # sender 是语音形态发送器（上传音频文件→飞书）；文本模式无需额外动作。
        if mode == "voice" and self.sender is not None:
            # 最后一次 TTS 产物在 pipeline.codec.workdir 下；sender 拿到的是文本+音频路径
            speech = self.pipeline.synthesize_reply(text)
            if speech.ok:
                self.sender(speech.audio_path)

    # ============================================================ 生产默认实现
    @staticmethod
    def _default_download(file_key: str) -> bytes:
        """飞书消息资源下载（需要 tenant_access_token；无 token 时显式报错降级）。"""
        import os
        token = os.environ.get("EH_FEISHU_TENANT_ACCESS_TOKEN", "")
        if not token:
            raise FeishuVoiceError(
                "EH_FEISHU_TENANT_ACCESS_TOKEN not set（生产部署需配置；测试请注入 fake downloader）")
        url = ("https://open.feishu.cn/open-apis/im/v1/messages/-/resources/"
               f"{file_key}?type=file")
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read()

    @staticmethod
    def _default_send(audio_path: str) -> dict[str, Any]:
        """语音文件上传/发送（v0 预留注入点：飞书文件上传接口由部署侧接入）。"""
        raise FeishuVoiceError(
            "voice upload sender not configured（注入 sender=Callable[[audio_path], dict] 启用语音回复）")
