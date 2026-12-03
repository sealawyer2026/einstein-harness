"""voice.audio — 语音链路编排骨架（0.4.0）：接收 → 转码 → STT →（loop 由通道层接）→ TTS。

职责切分（机制/策略分离，同 channels 层哲学）：
- ``FeishuVoiceCodec``  — 飞书语音落地与转码（opus/ogg → wav/PCM），ffmpeg 外部进程；
- ``STTBackend`` 协议   — 语音 → 文本。默认 ``WhisperSTT``（可选依赖 whisper/faster_whisper，
                          未安装时 ``WhisperSTT.available()`` 为 False，管道如实降级）；
- ``TTSBackend`` 协议   — 文本 → 语音文件。默认 ``EdgeTTS``（可选依赖 edge-tts，
                          不可用时降级文本回复——语音天然有「打字兜底」，降级不吞消息）；
- ``AudioPipeline``     — 编排：bytes → 转码 → STT → Transcript（给 loop）；
                          文本 → TTS → 语音文件 + 降级原因（给通道层决定回复形态）。

诚实降级红线：任何一步不可用，结果对象带 ``degraded=True`` 与 ``degraded_reason``，
调用方可以感知并如实告知用户「语音能力当前不可用」，绝不静默吞掉或臆造内容。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Protocol


class VoiceError(RuntimeError):
    """语音链路配置/协议错误（显式报错，不静默降级）。"""


class STTUnavailable(RuntimeError):
    """STT 后端不可用（依赖未装/模型未下载）——触发降级。"""


class TTSUnavailable(RuntimeError):
    """TTS 后端不可用（依赖未装/网络失败）——触发降级。"""


# ============================================================ 飞书语音转码

class FeishuVoiceCodec:
    """飞书语音消息落地与转码（外部进程 ffmpeg，标准库 subprocess）。

    飞书 opus 语音经事件订阅下载后通常是 ogg-opus 容器；统一转 16kHz 单声道
    wav（PCM s16le），是 whisper 类 STT 的标准输入形态。
    """

    def __init__(self, ffmpeg: str = "ffmpeg", workdir: Optional[str | Path] = None,
                 runner: Optional[Callable[..., subprocess.CompletedProcess]] = None) -> None:
        self.ffmpeg = ffmpeg
        self.workdir = Path(workdir) if workdir else None
        self.runner = runner or subprocess.run
        self._tmp: Optional[tempfile.TemporaryDirectory] = None
        if self.workdir is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="eh_voice_")
            self.workdir = Path(self._tmp.name)
        self.workdir.mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        if self._tmp:
            self._tmp.cleanup()
            self._tmp = None

    # ------------------------------------------------------------ 接收落地
    def save_inbound(self, audio_bytes: bytes, suffix: str = ".opus") -> Path:
        """语音字节落盘（飞书下载体 → 本地文件；命名带随机防碰撞）。"""
        if not audio_bytes:
            raise VoiceError("empty audio payload")
        p = self.workdir / f"in_{uuid.uuid4().hex[:8]}{suffix}"
        p.write_bytes(audio_bytes)
        return p

    # ------------------------------------------------------------ 转码
    def to_wav(self, src: Path, *, sample_rate: int = 16000, channels: int = 1,
               timeout: int = 60) -> Path:
        """opus/ogg(任意 ffmpeg 认的音频) → wav(PCM s16le)。ffmpeg 缺失显式报错。"""
        if shutil.which(self.ffmpeg) is None and self.runner is subprocess.run:
            raise VoiceError(f"ffmpeg not found on PATH: {self.ffmpeg}（诚实降级需调用方处理）")
        dst = self.workdir / (src.stem + f"_{uuid.uuid4().hex[:6]}.wav")
        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(src), "-ar", str(sample_rate), "-ac", str(channels),
               "-sample_fmt", "s16", str(dst)]
        proc = self.runner(cmd, capture_output=True, text=True, timeout=timeout)
        if getattr(proc, "returncode", 1) != 0:
            raise VoiceError(f"ffmpeg transcode failed: {getattr(proc, 'stderr', '')[:300]}")
        if not dst.exists() or dst.stat().st_size == 0:
            raise VoiceError("ffmpeg produced empty wav")
        return dst

    @staticmethod
    def wav_duration_seconds(wav_path: Path) -> float:
        """PCM wav 时长（标准库解析 WAV 头；用于时长守门防超长音频轰炸）。"""
        import wave
        with wave.open(str(wav_path), "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
            return frames / float(rate) if rate else 0.0


# ============================================================ STT

class STTBackend(Protocol):
    """语音 → 文本 后端协议（机制/策略分离：换后端不动管道）。"""

    name: str

    def available(self) -> bool: ...

    def transcribe(self, wav_path: Path, language: str = "zh") -> str: ...


class PlaceholderSTT:
    """占位 STT：仅声明协议形态，永远不可用（无外部依赖时管道如实降级）。"""

    name = "placeholder"

    def available(self) -> bool:
        return False

    def transcribe(self, wav_path: Path, language: str = "zh") -> str:
        raise STTUnavailable("placeholder STT has no model (install openai-whisper or faster-whisper)")


class WhisperSTT:
    """whisper 类 STT：优先 faster-whisper（CPU 友好），回退 openai-whisper。

    依赖未安装时 available()=False，由管道如实降级——本类不自带模型、不下载模型。
    """

    name = "whisper"

    def __init__(self, model_size: str = "small", device: str = "auto") -> None:
        self.model_size = model_size
        self.device = device
        self._impl = self._detect_impl()

    def _detect_impl(self) -> str:
        try:
            import faster_whisper  # noqa: F401
            return "faster_whisper"
        except ImportError:
            pass
        try:
            import whisper  # noqa: F401
            return "whisper"
        except ImportError:
            return ""

    def available(self) -> bool:
        return bool(self._impl)

    def transcribe(self, wav_path: Path, language: str = "zh") -> str:
        if not self._impl:
            raise STTUnavailable("no whisper backend (install openai-whisper or faster-whisper)")
        if self._impl == "faster_whisper":
            from faster_whisper import WhisperModel
            model = WhisperModel(self.model_size, device=self.device)
            segments, _info = model.transcribe(str(wav_path), language=language)
            return " ".join(s.text.strip() for s in segments).strip()
        import whisper
        model = whisper.load_model(self.model_size)
        result = model.transcribe(str(wav_path), language=language)
        return str(result.get("text", "")).strip()


# ============================================================ TTS

class TTSBackend(Protocol):
    """文本 → 语音 后端协议。"""

    name: str

    def available(self) -> bool: ...

    def synthesize(self, text: str, out_path: Path, voice: str = "") -> Path: ...


class PlaceholderTTS:
    """占位 TTS：协议形态声明，永远不可用。"""

    name = "placeholder"

    def available(self) -> bool:
        return False

    def synthesize(self, text: str, out_path: Path, voice: str = "") -> Path:
        raise TTSUnavailable("placeholder TTS has no engine (install edge-tts)")


class EdgeTTS:
    """edge-tts 后端（微软 Edge 朗读接口，可选依赖；网络失败如实上抛）。"""

    name = "edge-tts"

    def __init__(self, voice: str = "zh-CN-XiaoxiaoNeural") -> None:
        self.voice = voice

    def available(self) -> bool:
        try:
            import edge_tts  # noqa: F401
            return True
        except ImportError:
            return False

    def synthesize(self, text: str, out_path: Path, voice: str = "") -> Path:
        try:
            import edge_tts
        except ImportError as exc:
            raise TTSUnavailable("edge-tts not installed (pip install edge-tts)") from exc
        import asyncio

        async def _run() -> None:
            communicate = edge_tts.Communicate(text, voice or self.voice)
            await communicate.save(str(out_path))

        asyncio.run(_run())
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise TTSUnavailable("edge-tts produced empty audio")
        return out_path


# ============================================================ 管道编排

@dataclass
class Transcript:
    """一次 STT 的诚实结果（含降级标注）。"""

    text: str = ""
    ok: bool = False
    degraded: bool = False
    degraded_reason: str = ""
    backend: str = ""
    duration_s: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class SpeechRequest:
    """一次 TTS 的诚实结果。"""

    audio_path: str = ""
    audio_format: str = ""      # mp3 / wav / ...
    ok: bool = False
    degraded: bool = False
    degraded_reason: str = ""
    backend: str = ""
    fallback_text: str = ""     # 降级时的文本兜底（回复形态由通道层决定）
    meta: dict[str, Any] = field(default_factory=dict)


class AudioPipeline:
    """语音链路编排：bytes → wav → STT → Transcript；text → TTS → SpeechRequest。

    responder 注入（EH loop 的落点）：inbound_text → reply_text，通道层负责守门外发；
    本管道只管语音↔文本两个方向的机械转换，不知道也不关心语义由谁生成。
    """

    def __init__(
        self,
        stt: Optional[STTBackend] = None,
        tts: Optional[TTSBackend] = None,
        workdir: Optional[str | Path] = None,
        max_audio_seconds: float = 300.0,
        codec: Optional[FeishuVoiceCodec] = None,
    ) -> None:
        self.codec = codec or FeishuVoiceCodec(workdir=workdir)
        self.stt = stt if stt is not None else WhisperSTT()
        self.tts = tts if tts is not None else EdgeTTS()
        self.max_audio_seconds = max_audio_seconds

    # ------------------------------------------------------------ 入站：语音 → 文本
    def transcribe_bytes(self, audio_bytes: bytes, suffix: str = ".opus") -> Transcript:
        """飞书语音字节 → 转码 → STT。任何不可用都如实标注，不臆造。"""
        t0 = time.time()
        src = self.codec.save_inbound(audio_bytes, suffix=suffix)
        try:
            wav = self.codec.to_wav(src)
            dur = FeishuVoiceCodec.wav_duration_seconds(wav)
            if dur > self.max_audio_seconds:
                return Transcript(ok=False, degraded=True, duration_s=round(dur, 2),
                                  degraded_reason=f"audio too long: {dur:.1f}s > {self.max_audio_seconds}s",
                                  meta={"src": src.name})
            if not self.stt.available():
                return Transcript(ok=False, degraded=True, duration_s=round(dur, 2),
                                  backend=self.stt.name,
                                  degraded_reason=f"STT backend unavailable: {self.stt.name}（本地无 whisper，语音未转写）",
                                  meta={"src": src.name, "wav": wav.name})
            text = self.stt.transcribe(wav)
            return Transcript(text=text, ok=bool(text), backend=self.stt.name,
                              duration_s=round(dur, 2), meta={"src": src.name, "wav": wav.name})
        except STTUnavailable as exc:
            return Transcript(ok=False, degraded=True, backend=self.stt.name,
                              degraded_reason=f"STT unavailable: {exc}",
                              meta={"src": src.name})
        except VoiceError as exc:
            return Transcript(ok=False, degraded=True,
                              degraded_reason=f"audio codec error: {exc}", meta={"src": src.name})
        except Exception as exc:  # noqa: BLE001 — STT 运行期异常同样如实降级
            return Transcript(ok=False, degraded=True, backend=self.stt.name,
                              degraded_reason=f"{type(exc).__name__}: {exc}", meta={"src": src.name})

    # ------------------------------------------------------------ 出站：文本 → 语音
    def synthesize_reply(self, text: str, voice: str = "") -> SpeechRequest:
        """回复文本 → TTS 语音文件；不可用时降级文本兜底（语音天然有打字兜底）。"""
        if not text.strip():
            return SpeechRequest(ok=False, degraded=True, degraded_reason="empty reply text",
                                 fallback_text="")
        if self.tts.available():
            out = self.codec.workdir / f"tts_{uuid.uuid4().hex[:8]}.mp3"
            try:
                self.tts.synthesize(text, out, voice=voice)
                return SpeechRequest(audio_path=str(out), audio_format="mp3", ok=True,
                                     backend=self.tts.name, meta={"chars": len(text)})
            except TTSUnavailable as exc:
                return SpeechRequest(ok=False, degraded=True, backend=self.tts.name,
                                     degraded_reason=f"TTS unavailable: {exc}", fallback_text=text)
            except Exception as exc:  # noqa: BLE001 — 网络失败等如实降级
                return SpeechRequest(ok=False, degraded=True, backend=self.tts.name,
                                     degraded_reason=f"{type(exc).__name__}: {exc}", fallback_text=text)
        return SpeechRequest(ok=False, degraded=True, backend=self.tts.name,
                             degraded_reason=f"TTS backend unavailable: {self.tts.name}",
                             fallback_text=text)

    # ------------------------------------------------------------ 通道级全链路（语音进 → 语义出）
    def handle_voice_message(
        self,
        audio_bytes: bytes,
        responder: Callable[[str], str],
        suffix: str = ".opus",
    ) -> dict[str, Any]:
        """语音消息全链路：STT → responder（EH loop）→ TTS/降级文本。

        返回统一视图给通道层：
          {"stt": Transcript, "reply_text": str, "speech": SpeechRequest,
           "reply_mode": "voice" | "text"}
        注意：守门外发仍由 ChannelManager 负责，本方法不直接出网。
        """
        tr = self.transcribe_bytes(audio_bytes, suffix=suffix)
        if not tr.ok:
            reply_text = ("语音没听清（" + (tr.degraded_reason or "STT 不可用") +
                          "），请改用文字。")
            speech = self.synthesize_reply(reply_text)
            return {"stt": tr, "reply_text": reply_text, "speech": speech,
                    "reply_mode": "text" if speech.degraded else "voice"}
        reply_text = responder(tr.text)
        speech = self.synthesize_reply(reply_text)
        return {"stt": tr, "reply_text": reply_text, "speech": speech,
                "reply_mode": "voice" if speech.ok else "text"}

    def close(self) -> None:
        self.codec.close()
