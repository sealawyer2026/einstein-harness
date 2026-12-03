"""voice — 语音通道（0.4.0 新增）：飞书语音 → STT → EH loop → TTS → 语音回复。

设计红线：
- 零框架代码复制：whisper/edge-tts 只吸收「接口形态」，实现全部标准库+可选依赖；
- 诚实降级：STT/TTS 后端不可用时显式标注 degraded，绝不臆造转写/静音失败；
- 守门不变：语音回复的文本外发仍走 ChannelManager（workspace_write 级审计）。
"""

from .audio import (
    AudioPipeline,
    Transcript,
    SpeechRequest,
    STTUnavailable,
    TTSUnavailable,
    FeishuVoiceCodec,
)
