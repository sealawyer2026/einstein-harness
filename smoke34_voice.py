"""smoke 34 — voice 语音链路（真实环境验证：ffmpeg 在位 / edge-tts 真出音频）。

诚实降级口径：本地无 whisper → STT 走降级标注（如实打印）；
edge-tts 可用 → 真合成 mp3 并校验非空；降级与真实现两条路径都验证。
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def t_voice() -> None:
    from channels.base import ChannelConfig, ChannelManager
    from voice.audio import (AudioPipeline, EdgeTTS, FeishuVoiceCodec,
                             PlaceholderSTT, PlaceholderTTS, WhisperSTT)
    from voice.feishu_voice import FeishuVoiceError, FeishuVoiceHandler
    from core.loop import GateDecision

    tmp = Path(tempfile.mkdtemp())

    # --- 34a. 转码：合成 opus（ffmpeg sine）→ wav PCM，时长解析正确
    codec = FeishuVoiceCodec(workdir=tmp / "vc")
    import subprocess
    src = tmp / "tone.opus"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                    "-c:a", "libopus", str(src)], check=True, capture_output=True)
    wav = codec.to_wav(src)
    dur = FeishuVoiceCodec.wav_duration_seconds(wav)
    assert 0.9 <= dur <= 1.2, dur                       # 1 秒正弦波
    raw = src.read_bytes()
    codec.save_inbound(raw, suffix=".opus")             # 落地接口
    codec.close()

    # --- 34b. STT 诚实降级：本地无 whisper → degraded=True + 明确原因
    stt = WhisperSTT()
    pipe = AudioPipeline(stt=stt, tts=EdgeTTS(), workdir=tmp / "p1")
    tr = pipe.transcribe_bytes(raw, suffix=".opus")
    if stt.available():
        assert tr.ok and tr.backend == "whisper"        # 装了 whisper 的环境走真转写
    else:
        assert not tr.ok and tr.degraded
        assert "whisper" in tr.degraded_reason          # 原因如实标注
    full = pipe.handle_voice_message(raw, lambda txt: f"收到:{txt}", suffix=".opus")
    assert full["reply_text"] and full["reply_mode"] in ("voice", "text")
    pipe.close()

    # --- 34c. PlaceholderSTT/TTS 协议降级（永远不可用的诚实表达）
    p2 = AudioPipeline(stt=PlaceholderSTT(), tts=PlaceholderTTS(), workdir=tmp / "p2")
    tr2 = p2.transcribe_bytes(raw, suffix=".opus")
    assert not tr2.ok and tr2.degraded and "unavailable" in tr2.degraded_reason
    sp2 = p2.synthesize_reply("降级兜底文本")
    assert not sp2.ok and sp2.degraded and sp2.fallback_text == "降级兜底文本"
    p2.close()

    # --- 34d. edge-tts 真合成（在线依赖：失败则如实标注降级，不伪报）
    tts = EdgeTTS()
    p3 = AudioPipeline(stt=PlaceholderSTT(), tts=tts, workdir=tmp / "p3")
    sp = p3.synthesize_reply("Einstein-Harness 语音回复测试。")
    if tts.available():
        assert Path(sp.audio_path).stat().st_size > 1000, sp     # 真音频非空
        assert sp.audio_format == "mp3" and sp.backend == "edge-tts"
    else:
        assert sp.degraded and sp.fallback_text
    p3.close()

    # --- 34e. 飞书语音事件接入：audio 事件 → 下载(fake) → 管道 → 守门外发 → 回复形态
    from channels.base import InboundMessage, TransportResult

    sent: list[tuple[str, dict]] = []

    def _tr(url, payload):
        sent.append((url, payload))
        return TransportResult(ok=True, status=200, body="{}", url=url)

    mgr = ChannelManager(transports={"feishu": _tr},
                         gate=lambda a, g, c: GateDecision(verdict="allow", reason="smoke"),
                         audit_path=tmp / "voice_audit.jsonl")
    cfg = ChannelConfig(name="feishu", webhook_url_env="EH_VOICE_SMOKE_URL")
    import os
    os.environ["EH_VOICE_SMOKE_URL"] = "https://hook.example/voice"
    downloads: list[str] = []

    def fake_download(file_key: str) -> bytes:
        downloads.append(file_key)
        return raw

    handler = FeishuVoiceHandler(p3, mgr, cfg,
                                 responder=lambda msg: f"语音答:{msg.text}",
                                 downloader=fake_download,
                                 sender=lambda path: {"uploaded": True})   # 语音上传注入点

    def audio_event(event_id, file_key, duration_ms=1000):
        return {"header": {"event_type": "im.message.receive_v1", "event_id": event_id, "token": ""},
                "event": {"sender": {"sender_id": {"open_id": "ou_v1"}},
                          "message": {"chat_type": "p2p", "chat_id": "oc_v", "msg_type": "audio",
                                      "content": json.dumps({"file_key": file_key, "duration": duration_ms})}}}

    r = handler.handle_callback(audio_event("v1", "fk-1"))
    assert downloads == ["fk-1"]                        # 下载器被调（fake，不出网）
    voice = r["voice"]
    assert voice["audio_key"] == "fk-1" and voice["duration_ms"] == 1000
    assert voice["reply_text"].startswith("语音答:") or "没听清" in voice["reply_text"]
    assert voice["reply_mode"] in ("voice", "text", "error")
    assert (tmp / "voice_audit.jsonl").exists()          # 外发过守门审计
    assert sent and sent[0][1]["text"]                   # 文本外发走 ChannelManager

    # 幂等：同 event_id 重推不重复处理
    n_down = len(downloads)
    r2 = handler.handle_callback(audio_event("v1", "fk-1"))
    assert r2.get("duplicate") is True and len(downloads) == n_down

    # 非音频事件显式报错（不静默吞）
    try:
        text_event = audio_event("v9", "fk-x")
        text_event["event"]["message"] = {"chat_type": "p2p", "msg_type": "text",
                                          "content": json.dumps({"text": "纯文本"})}
        handler.handle_callback(text_event)
        raise AssertionError("text message must be redirected to FeishuChannel")
    except FeishuVoiceError as exc:
        assert "not an audio" in str(exc)

    # 下载失败诚实降级：错误回复 + 审计，不崩
    def bad_download(file_key: str) -> bytes:
        raise RuntimeError("network down")

    handler_bad = FeishuVoiceHandler(p3, mgr, cfg,
                                     responder=lambda msg: "x", downloader=bad_download)
    r3 = handler_bad.handle_callback(audio_event("v2", "fk-2"))
    assert r3["voice"]["reply_mode"] == "error" and "download failed" in r3["voice"]["degraded_reason"]

    # 无 file_key 事件：诚实报缺
    nokey_event = audio_event("v3", "fk-3")
    nokey_event["event"]["message"]["content"] = json.dumps({"duration": 500})
    r4 = handler_bad.handle_callback(nokey_event)
    assert "missing file_key" in r4["voice"]["degraded_reason"]
    os.environ.pop("EH_VOICE_SMOKE_URL", None)


if __name__ == "__main__":
    t_voice()
    print("smoke34 voice: OK")