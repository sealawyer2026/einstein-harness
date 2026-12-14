"""providers.deepseek_backend — DeepSeek backend (OpenAI-compatible endpoint).

Resolves credentials in order: explicit arg → DEEPSEEK_API_KEY env →
本机模型配置文件 ~/.einstein-harness/providers.json (models.providers.deepseek). Default endpoint is the
official https://api.deepseek.com (verified working with the configured key).

deepseek-chat: fast non-reasoning, ideal for the harness kernel loop.
deepseek-reasoner / deepseek-v4-*: available via the ``model`` argument.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from .openai_compat import OpenAICompatBackend, resolve_config

DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"


def make_deepseek_backend(
    model: str = DEFAULT_MODEL,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    **overrides: Any,
) -> OpenAICompatBackend:
    cfg = resolve_config(
        provider="deepseek",
        model=model,
        api_key=api_key,
        base_url=base_url or DEFAULT_BASE_URL,
        env_key_name="DEEPSEEK_API_KEY",
        **overrides,
    )
    return OpenAICompatBackend(cfg)
