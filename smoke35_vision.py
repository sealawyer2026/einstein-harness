"""smoke 35 — multimodal 真vision（glm-4.6v 真调用 + 降级诚实标注）。

环境自适应：有 zai key（providers.json 通道）→ 真 vision 调用验到内容级；
无 key → 显式 VisionUnavailable 降级断言。两种环境都全绿，不出假数据。
"""

import base64
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _red_png(w: int = 8, h: int = 6) -> bytes:
    """确定性测试图：纯红 RGB PNG（标准库生成，零依赖）。"""
    def chunk(t: bytes, d: bytes) -> bytes:
        c = t + d
        return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes((228, 60, 90)) * w for _ in range(h))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def t_vision_real() -> None:
    import tempfile
    from interfaces.multimodal import (ImageBlock, MultimodalComposer,
                                       MultimodalError, VisionUnavailable,
                                       describe_image, image_from_source)

    tmp = Path(tempfile.mkdtemp())
    img_path = tmp / "red.png"
    img_path.write_bytes(_red_png())

    # --- 35a. 结构校验：坏输入显式报错（不臆造）
    image_from_source(str(img_path)).load_bytes()       # 合法 PNG 必须能加载
    bogus = tmp / "bogus.png"
    bogus.write_bytes(b"not-an-image")
    try:
        image_from_source(str(bogus)).load_bytes()
        raise AssertionError("non-image bytes must be rejected")
    except MultimodalError:
        pass
    try:
        ImageBlock(data="!!!not-base64!!!").load_bytes()
        raise AssertionError("bad base64 must be rejected")
    except MultimodalError:
        pass

    # --- 35b. 真 vision 调用（glm-4.6v，OpenAI 兼容 image_url 协议）
    has_key = True
    try:
        from providers.openai_compat import resolve_config, BackendError
        resolve_config("zai", "glm-4.6v")
    except BackendError:
        has_key = False

    r = describe_image(str(img_path), "这张图的主色是什么？不超过8个字。", provider="zai", model="glm-4.6v")
    if has_key:
        assert r["mode"] == "vision" and r["ok"], r
        assert "vision API zai/glm-4.6v" in r["description"]
        # 内容级 sanity：红色图 → 描述里应出现红系词（模型自由度大，宽松匹配）
        red_words = ("红", "rose", "pink", "玫", "crimson", "magenta", "赤", "朱")
        assert any(w in r["description"].lower() for w in red_words), r["description"]
    else:
        assert r["mode"] == "placeholder" and r.get("degraded")

    # --- 35c. 降级诚实标注：坏端点 → placeholder + 真实原因（重试后的真实网络错误）
    r2 = describe_image(str(img_path), "这是什么", provider="zai",
                        base_url="http://127.0.0.1:1/v1", api_key="smoke")
    assert r2["mode"] == "placeholder" and r2.get("degraded") is True
    assert r2["degraded_reason"], "degraded reason must be real"
    # 占位描述仍带确定性元数据（图像数据本身不丢）
    assert "image/png" in r2["description"] and "sha256:" in r2["description"]

    # --- 35d. composer 直接用法：vision_fn=None → 占位；块级元数据完整
    c = MultimodalComposer()
    note = c.compose_note([image_from_source(str(img_path))], "q")
    assert c.last_mode == "placeholder" and "占位描述" in note
    block = image_from_source(str(img_path))
    block.load_bytes()
    assert block.width == 8 and block.height == 6 and block.mime_type == "image/png"


if __name__ == "__main__":
    t_vision_real()
    print("smoke35 vision: OK")
