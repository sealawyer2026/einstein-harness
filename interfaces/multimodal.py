"""interfaces.multimodal — 图像输入：base64/文件路径 → ImageBlock → 消息流。

三级策略（设计文档 v1.4 优雅降级红线）：
    1. vision API —— providers.openai_compat（OpenAI 兼容 image_url 格式）可用时走真描述；
    2. 本地降级占位 —— 无 API/无 key 时输出确定性占位描述（尺寸/哈希/格式元数据），
       图像数据本身不丢（base64 保底嵌引用），多模态信息不静默蒸发；
    3. 结构校验失败 —— 明确报错而非臆造描述。

零 SDK 依赖：base64/路径/尺寸全部标准库；vision 调用复用现有 providers 通道。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional


class MultimodalError(ValueError):
    """图像块结构错误（无法构造合法 ImageBlock）。"""


class VisionUnavailable(RuntimeError):
    """vision 后端不可用（无 key/网络失败/不支持）——触发降级占位。"""


def describe_image(source: str, question: str = "", *, provider: str = "zai",
                   model: str = "glm-4.6v", api_key: str = "", base_url: str = "",
                   max_tokens: int = 512) -> dict[str, Any]:
    """图像理解一步直达（0.4.0 新增）：真调 vision API，返回结构化诚实结果。

    走 providers.openai_compat 的 OpenAI 兼容 image_url 协议（复用既有通道，
    不新增 HTTP 客户端）；失败/无 key 时返回 degraded 结果，绝不臆造描述。

    Returns:
        {"ok": bool, "description": str, "mode": "vision"|"placeholder",
         "provider", "model", "degraded_reason", "image": ImageBlock.to_dict()}
    """
    img = image_from_source(source)
    img.load_bytes()                      # 结构校验先行：坏图立刻报错
    composer = MultimodalComposer(
        provider=provider, model=model,
        vision_fn=_wire_vision_fn(provider, model, api_key=api_key, base_url=base_url,
                                  max_tokens=max_tokens),
    )
    note = composer.compose_note([img], question or "描述这张图像。")
    out: dict[str, Any] = {
        "ok": composer.last_mode == "vision",
        "description": note,
        "mode": composer.last_mode,
        "provider": provider, "model": model,
        "image": img.to_dict(),
    }
    if composer.last_mode != "vision":
        out["degraded"] = True
        out["degraded_reason"] = note.split("(降级原因: ")[-1].rstrip(")") \
            if "(降级原因: " in note else "vision unavailable"
    return out


def _wire_vision_fn(provider: str, model: str, *, api_key: str = "",
                    base_url: str = "", max_tokens: int = 512):
    """构造带显式 key/url 覆盖的 vision 调用闭包（复用 _default_vision_fn 通道）。"""
    composer_tpl = MultimodalComposer(provider=provider, model=model)
    base_fn = composer_tpl._default_vision_fn(provider, model)   # noqa: SLF001 — 同模块复用
    if not (api_key or base_url):
        return base_fn

    def _fn(images, question):
        from providers.openai_compat import OpenAICompatBackend, resolve_config, BackendError
        try:
            cfg = resolve_config(provider, model, api_key=api_key or None,
                                 base_url=base_url or None)
        except BackendError as exc:
            raise VisionUnavailable(str(exc)) from exc
        backend = OpenAICompatBackend(cfg)
        content = [{"type": "text", "text": question or "描述这张图像。"}]
        for img in images:
            content.append({"type": "image_url", "image_url": {"url": img.data_url()}})
        payload = {"model": cfg.model, "messages": [{"role": "user", "content": content}],
                   "max_tokens": max_tokens, "thinking": {"type": "disabled"}}
        try:
            data = backend._post(payload)  # noqa: SLF001 — 复用同一 HTTP 通道
        except Exception as exc:
            raise VisionUnavailable(f"vision request failed: {exc}") from exc
        choices = data.get("choices") or []
        if not choices:
            raise VisionUnavailable("vision response had no choices")
        out_text = str(choices[0].get("message", {}).get("content") or "").strip()
        if not out_text:
            raise VisionUnavailable("vision returned empty content")
        return out_text

    return _fn


#: 支持的 MIME（超集做白名单，防任意文件当图注入）
SUPPORTED_MIME = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp"})


def sniff_mime(data: bytes) -> str:
    """魔数嗅探图像格式（不信任声明，信任字节）。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return ""


def png_dimensions(data: bytes) -> tuple[int, int]:
    """PNG IHDR 尺寸；非 PNG 返回 (0,0)。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) > 24:
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h)
    return 0, 0


@dataclass
class ImageBlock:
    """一块图像输入（Pydantic 风格 typed block，标准库 dataclass 实现）。"""

    data: str = ""                    # base64（source=base64 时必填）
    path: Optional[str] = None        # 文件路径（source=path 时必填）
    mime_type: str = "image/png"
    source: str = "base64"            # base64 | path
    width: int = 0
    height: int = 0
    bytes_len: int = 0
    sha256: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def load_bytes(self) -> bytes:
        """解析出真实字节：base64 解码或文件读取（含魔数校验）。"""
        if self.source == "path":
            if not self.path or not Path(self.path).exists():
                raise MultimodalError(f"image file not found: {self.path}")
            raw = Path(self.path).read_bytes()
        else:
            if not self.data:
                raise MultimodalError("image block has no data (base64 empty)")
            try:
                raw = base64.b64decode(self.data, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise MultimodalError(f"invalid base64 image data: {exc}") from exc
        mime = sniff_mime(raw)
        if not mime:
            raise MultimodalError(f"unrecognized image bytes (magic mismatch): {len(raw)} bytes")
        if mime not in SUPPORTED_MIME:
            raise MultimodalError(f"unsupported image mime: {mime}")
        if mime and mime != self.mime_type:
            self.mime_type = mime  # 以字节为准
        w, h = png_dimensions(raw)
        if w:
            self.width, self.height = w, h
        self.bytes_len = len(raw)
        self.sha256 = hashlib.sha256(raw).hexdigest()[:16]
        return raw

    def data_url(self) -> str:
        """OpenAI vision 的 image_url 形态（data URL）。"""
        raw = self.load_bytes()
        b64 = self.data if self.source == "base64" else base64.b64encode(raw).decode("ascii")
        return f"data:{self.mime_type};base64,{b64}"

    def placeholder_description(self) -> str:
        """降级占位：确定性元数据描述（无 vision API 时的诚实表达）。"""
        size = f"{self.width}x{self.height}" if self.width else "尺寸未知"
        return (f"[图像占位描述] {self.mime_type} · {size} · {self.bytes_len} bytes "
                f"· sha256:{self.sha256}（本地无 vision API，内容未解析）")

    def to_dict(self) -> dict[str, Any]:
        return {"type": "image", "mime_type": self.mime_type, "source": self.source,
                "path": self.path, "width": self.width, "height": self.height,
                "bytes": self.bytes_len, "sha256": self.sha256, "meta": self.meta}


@dataclass
class MessageContent:
    """多模态消息：文本 + 图像块序列（进 loop 消息流前的中间形态）。"""

    text: str = ""
    images: list[ImageBlock] = field(default_factory=list)

    def to_chat_message(self) -> dict[str, Any]:
        """OpenAI 兼容多模态 message：content = [text, image_url...]。"""
        parts: list[dict[str, Any]] = [{"type": "text", "text": self.text}]
        for img in self.images:
            parts.append({"type": "image_url", "image_url": {"url": img.data_url()}})
        return {"role": "user", "content": parts}


def image_from_source(source: str) -> ImageBlock:
    """便捷构造：base64 或文件路径自动判型（data: URL 也认）。"""
    if source.startswith("data:"):
        head, _, b64 = source.partition(",")
        mime = head[5:].split(";")[0] or "image/png"
        return ImageBlock(data=b64, mime_type=mime, source="base64")
    p = Path(source)
    if p.exists():
        return ImageBlock(path=str(p), source="path", mime_type=_mime_by_suffix(p.suffix))
    return ImageBlock(data=source, source="base64")


def _mime_by_suffix(suffix: str) -> str:
    return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp"}.get(suffix.lower(), "image/png")


# ---------------------------------------------------------------- 编排器

class MultimodalComposer:
    """把图像块变成「消息流里的一段诚实文本」。

    vision_fn 注入（providers 侧适配）→ 真 API 描述；
    vision_fn=None 或调用抛 VisionUnavailable → 本地占位降级（绝不臆造内容）。
    """

    def __init__(
        self,
        vision_fn: Optional[Callable[[list[ImageBlock], str], str]] = None,
        provider: str = "",
        model: str = "",
        max_images: int = 4,
    ) -> None:
        self.vision_fn = vision_fn
        self.provider = provider
        self.model = model
        self.max_images = max_images
        self.last_mode = ""            # vision | placeholder | error —— 观测用

    # ------------------------------------------------------------ 降级链
    def _try_vision(self, images: list[ImageBlock], question: str) -> str:
        if self.vision_fn is None:
            raise VisionUnavailable("no vision_fn wired")
        return self.vision_fn(images, question)

    def _default_vision_fn(self, provider: str, model: str) -> Callable[[list[ImageBlock], str], str]:
        """用现有 providers.openai_compat 发一次 vision 请求（OpenAI image_url 格式）。"""
        def _fn(images: list[ImageBlock], question: str) -> str:
            from providers.openai_compat import OpenAICompatBackend, resolve_config, BackendError
            try:
                cfg = resolve_config(provider or "zai", model or "glm-4.6v")
            except BackendError as exc:
                raise VisionUnavailable(str(exc)) from exc
            backend = OpenAICompatBackend(cfg)
            content = [{"type": "text", "text": question or "描述这张图像。"}]
            for img in images:
                content.append({"type": "image_url", "image_url": {"url": img.data_url()}})
            payload = {"model": cfg.model, "messages": [{"role": "user", "content": content}],
                       "max_tokens": 512, "thinking": {"type": "disabled"}}
            try:
                data = backend._post(payload)  # noqa: SLF001 — 复用同一 HTTP 通道
            except Exception as exc:  # noqa: BLE001
                raise VisionUnavailable(f"vision request failed: {exc}") from exc
            choices = data.get("choices") or []
            if not choices:
                raise VisionUnavailable("vision response had no choices")
            out_text = str(choices[0].get("message", {}).get("content") or "").strip()
            if not out_text:
                raise VisionUnavailable("vision returned empty content")
            return out_text
        return _fn

    def compose_note(self, images: list[ImageBlock], question: str = "") -> str:
        """图像块 → 消息流附注：vision 可用走真描述，否则占位降级。"""
        if not images:
            return ""
        if len(images) > self.max_images:
            raise MultimodalError(f"too many images: {len(images)} > {self.max_images}")
        for img in images:
            img.load_bytes()  # 结构校验先行：坏图立刻报错，不进降级
        if self.vision_fn is None and self.provider:
            self.vision_fn = self._default_vision_fn(self.provider, self.model)
        try:
            note = self._try_vision(images, question)
            self.last_mode = "vision"
            return f"[图像描述 · vision API {self.provider}/{self.model}]\n{note}"
        except VisionUnavailable as exc:
            self.last_mode = "placeholder"
            lines = [img.placeholder_description() for img in images]
            return "\n".join(lines) + f"\n(降级原因: {exc})"
        except MultimodalError:
            raise
        except Exception as exc:  # noqa: BLE001 — 其他后端异常同样降级不崩
            self.last_mode = "error"
            lines = [img.placeholder_description() for img in images]
            return "\n".join(lines) + f"\n(降级原因: {type(exc).__name__}: {exc})"

    def compose_message(self, text: str, images: list[ImageBlock]) -> MessageContent:
        """完整多模态消息（文本 + 已校验图像块）。"""
        for img in images:
            img.load_bytes()
        return MessageContent(text=text, images=images)
