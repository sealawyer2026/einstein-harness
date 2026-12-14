"""providers.openai_compat — shared OpenAI-compatible chat adapter (kernel-side).

One honest HTTP client for OpenAI-compatible endpoints (ZAI GLM / DeepSeek both
expose /chat/completions). Key loading order (user-approved):
    1. explicit ``api_key`` argument
    2. environment variable (``env_key_name``)
    3. ``~/.einstein-harness/providers.json`` → models.providers.<provider>.apiKey / baseUrl

No SDK dependency, no framework code: urllib only. Tool-calling follows the
OpenAI function-calling wire format, normalized into core.agent.ModelReply so
the kernel loop treats real models exactly like EchoBackend (mechanism/policy
separation preserved).
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from core.agent import ModelBackend, ModelReply, ToolCall


class BackendError(RuntimeError):
    """Raised on unrecoverable API errors after retries."""


@dataclass
class OpenAICompatConfig:
    base_url: str
    api_key: str
    model: str
    temperature: float = 0.3
    max_tokens: int = 2048
    timeout: int = 60
    retries: int = 2
    extra_headers: dict[str, str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.extra_headers is None:
            self.extra_headers = {}


def _from_providers_json(provider: str) -> dict[str, Any]:
    """Read baseUrl/apiKey for a provider from the user's 主控框架 config."""
    path = Path.home() / ".einstein-harness" / "providers.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data.get("models", {}).get("providers", {}).get(provider, {})
        out = {}
        if entry.get("baseUrl"):
            out["base_url"] = entry["baseUrl"]
        if entry.get("apiKey"):
            out["api_key"] = entry["apiKey"]
        return out
    except Exception:
        return {}


def resolve_config(
    provider: str,
    model: str,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    env_key_name: Optional[str] = None,
    **overrides: Any,
) -> OpenAICompatConfig:
    """Key/base resolution: explicit arg > env > providers.json."""
    file_cfg = _from_providers_json(provider)
    key = api_key or (os.environ.get(env_key_name) if env_key_name else None) or file_cfg.get("api_key")
    url = base_url or file_cfg.get("base_url")
    if not key:
        raise BackendError(
            f"no API key for provider '{provider}': pass api_key, set {env_key_name}, or configure ~/.einstein-harness/providers.json"
        )
    if not url:
        raise BackendError(f"no base_url for provider '{provider}'")
    cfg_kwargs = {"base_url": url.rstrip("/"), "api_key": key, "model": model}
    cfg_kwargs.update({k: v for k, v in overrides.items() if k in OpenAICompatConfig.__dataclass_fields__})
    return OpenAICompatConfig(**cfg_kwargs)


class OpenAICompatBackend(ModelBackend):
    """OpenAI-compatible chat backend with function calling.

    ``messages`` come from Agent.render_messages (role/content dicts); tool
    schemas come from Toolbox.schemas() and are mapped to the wire format.
    """

    def __init__(self, config: OpenAICompatConfig) -> None:
        self.config = config
        self._ssl_ctx = ssl.create_default_context()

    # -- wire helpers ---------------------------------------------------------
    def _tools_payload(self, tools: list[dict[str, Any]]) -> Optional[list[dict[str, Any]]]:
        if not tools:
            return None
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "file path"},
                            "content": {"type": "string", "description": "file content"},
                            "command": {"type": "string", "description": "shell command"},
                        },
                        "description": "arguments per tool; see tool description",
                    },
                },
            }
            for t in tools
        ]

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self.config
        url = cfg.base_url.rstrip("/")
        if not url.endswith("/chat/completions"):
            url = url + "/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg.api_key}",
            **(cfg.extra_headers or {}),
        }
        last_err: Optional[str] = None
        for attempt in range(cfg.retries + 1):
            try:
                req = urllib.request.Request(url, data=body, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=cfg.timeout, context=self._ssl_ctx) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8")[:400]
                except Exception:
                    pass
                # 4xx (except 429) are client errors — retrying will not help
                if 400 <= exc.code < 500 and exc.code != 429:
                    raise BackendError(f"HTTP {exc.code}: {detail}") from exc
                last_err = f"HTTP {exc.code}: {detail}"
            except (urllib.error.URLError, TimeoutError, ConnectionError, ssl.SSLError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            if attempt < cfg.retries:
                time.sleep(1.5 * (attempt + 1))
        raise BackendError(f"request failed after {cfg.retries + 1} attempts: {last_err}")

    # -- ModelBackend protocol --------------------------------------------------
    def complete(self, messages: list[dict[str, str]], tools: list[dict[str, Any]]) -> ModelReply:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        tools_payload = self._tools_payload(tools)
        if tools_payload:
            payload["tools"] = tools_payload
            payload["tool_choice"] = "auto"
        # 纯文本任务关掉深度思考（thinking 模式单步可达 400s+，纯文本角色收益为零）
        payload["thinking"] = {"type": "disabled"}
        data = self._post(payload)

        choices = data.get("choices") or []
        if not choices:
            raise BackendError(f"no choices in response: {json.dumps(data)[:300]}")
        msg = choices[0].get("message", {})
        text = msg.get("content") or ""
        calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_raw": fn.get("arguments", "")}
            calls.append(ToolCall(name=fn.get("name", ""), arguments=args))
        usage = data.get("usage") or {}
        return ModelReply(
            text=text,
            tool_calls=calls,
            raw=None,
            usage={
                "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0),
                "total_tokens": usage.get("total_tokens", 0),
            },
        )
