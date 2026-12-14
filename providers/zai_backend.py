"""providers.zai_backend — ZAI GLM backend (OpenAI-compatible endpoint).

Resolves credentials in order: explicit arg → ZAI_API_KEY env →
~/.einstein-harness/providers.json (models.providers.zai). The user's main harness runs
GLM through a local Provider Router at 127.0.0.1:18990/v1 — that endpoint is
the default here so the harness shares the same gateway/credentials.

Note on the local router: /v1/models is not implemented (404) but
/v1/chat/completions works — so we never probe /models, we just POST.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from .openai_compat import OpenAICompatBackend, OpenAICompatConfig, resolve_config

DEFAULT_MODEL = "glm-5.3-flash"


def make_zai_backend(
    model: str = DEFAULT_MODEL,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    **overrides: Any,
) -> OpenAICompatBackend:
    """Build a GLM backend. Defaults to the local 主控框架 Provider Router."""
    cfg = resolve_config(
        provider="zai",
        model=model,
        api_key=api_key,
        base_url=base_url,
        env_key_name="ZAI_API_KEY",
        **overrides,
    )
    return OpenAICompatBackend(cfg)
