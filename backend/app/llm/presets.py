"""Built-in provider presets shown in the "Add provider" UI.

`kind` selects the wire protocol:
  openai     - OpenAI-compatible /chat/completions (most providers, all local servers)
  azure      - Azure OpenAI (deployment URLs, api-key header, api-version)
  anthropic  - Anthropic Messages API
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Literal

Kind = Literal["openai", "azure", "anthropic"]


def running_in_container() -> bool:
    return os.path.exists("/.dockerenv") or os.environ.get("MPM_IN_CONTAINER") == "1"


def _host_url(port: int) -> str:
    """Address of a server running on the user's machine, as seen from MPM."""
    host = "host.docker.internal" if running_in_container() else "localhost"
    return f"http://{host}:{port}/v1"


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    kind: Kind
    base_url: str
    needs_api_key: bool = True
    local: bool = False
    can_list_models: bool = True
    # OpenAI's newer models reject max_tokens; most others only accept max_tokens.
    max_tokens_param: str = "max_tokens"
    # Ask for token usage in streamed responses (stream_options.include_usage).
    stream_usage: bool = True
    # Gemini's OpenAI-compatible listing returns ids like "models/gemini-2.5-pro".
    strip_model_prefix: str = ""
    default_headers: dict[str, str] = field(default_factory=dict)
    key_hint: str = ""
    docs_url: str = ""
    notes: str = ""
    base_url_editable: bool = False

    def to_public(self) -> dict:
        data = asdict(self)
        data.pop("default_headers", None)
        return data


def presets() -> list[Preset]:
    return [
        Preset(
            id="openai",
            label="OpenAI",
            kind="openai",
            base_url="https://api.openai.com/v1",
            max_tokens_param="max_completion_tokens",
            key_hint="sk-...",
            docs_url="https://platform.openai.com/api-keys",
        ),
        Preset(
            id="anthropic",
            label="Anthropic",
            kind="anthropic",
            base_url="https://api.anthropic.com",
            key_hint="sk-ant-...",
            docs_url="https://console.anthropic.com/settings/keys",
        ),
        Preset(
            id="gemini",
            label="Google Gemini",
            kind="openai",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            strip_model_prefix="models/",
            stream_usage=False,
            key_hint="AIza...",
            docs_url="https://aistudio.google.com/apikey",
        ),
        Preset(
            id="groq",
            label="Groq",
            kind="openai",
            base_url="https://api.groq.com/openai/v1",
            key_hint="gsk_...",
            docs_url="https://console.groq.com/keys",
        ),
        Preset(
            id="cerebras",
            label="Cerebras",
            kind="openai",
            base_url="https://api.cerebras.ai/v1",
            max_tokens_param="max_completion_tokens",
            stream_usage=False,
            key_hint="csk-...",
            docs_url="https://cloud.cerebras.ai",
        ),
        Preset(
            id="openrouter",
            label="OpenRouter",
            kind="openai",
            base_url="https://openrouter.ai/api/v1",
            default_headers={"X-Title": "MPM Build"},
            key_hint="sk-or-...",
            docs_url="https://openrouter.ai/keys",
            notes="One key for hundreds of models. The model list is long: search and enable the ones you want.",
        ),
        Preset(
            id="mistral",
            label="Mistral",
            kind="openai",
            base_url="https://api.mistral.ai/v1",
            docs_url="https://console.mistral.ai/api-keys",
        ),
        Preset(
            id="deepseek",
            label="DeepSeek",
            kind="openai",
            base_url="https://api.deepseek.com/v1",
            key_hint="sk-...",
            docs_url="https://platform.deepseek.com/api_keys",
        ),
        Preset(
            id="xai",
            label="xAI",
            kind="openai",
            base_url="https://api.x.ai/v1",
            key_hint="xai-...",
            docs_url="https://console.x.ai",
        ),
        Preset(
            id="together",
            label="Together AI",
            kind="openai",
            base_url="https://api.together.xyz/v1",
            docs_url="https://api.together.ai/settings/api-keys",
        ),
        Preset(
            id="fireworks",
            label="Fireworks AI",
            kind="openai",
            base_url="https://api.fireworks.ai/inference/v1",
            docs_url="https://fireworks.ai/account/api-keys",
        ),
        Preset(
            id="azure",
            label="Azure OpenAI",
            kind="azure",
            base_url="https://YOUR-RESOURCE.openai.azure.com",
            can_list_models=False,
            base_url_editable=True,
            max_tokens_param="max_completion_tokens",
            notes="Enter your resource URL, then add each deployment name as a model.",
            docs_url="https://learn.microsoft.com/azure/ai-services/openai/",
        ),
        Preset(
            id="ollama",
            label="Ollama (on this machine)",
            kind="openai",
            base_url=_host_url(11434),
            needs_api_key=False,
            local=True,
            base_url_editable=True,
            notes="Start Ollama and pull a model first, e.g. `ollama pull qwen2.5-coder:14b`. Ollama uses a small "
            "context window by default; set OLLAMA_CONTEXT_LENGTH (e.g. 32768) before starting it, or long "
            "prompts are cut off silently.",
            docs_url="https://ollama.com/download",
        ),
        Preset(
            id="ollama-container",
            label="Ollama (MPM container)",
            kind="openai",
            base_url="http://ollama:11434/v1",
            needs_api_key=False,
            local=True,
            base_url_editable=True,
            notes="Requires `docker compose --profile ollama up -d`. Pull models with "
            "`docker compose exec ollama ollama pull <model>`. The container sets OLLAMA_CONTEXT_LENGTH=32768.",
        ),
        Preset(
            id="lmstudio",
            label="LM Studio",
            kind="openai",
            base_url=_host_url(1234),
            needs_api_key=False,
            local=True,
            base_url_editable=True,
            notes="Enable the local server in LM Studio (Developer tab) and load a model.",
            docs_url="https://lmstudio.ai",
        ),
        Preset(
            id="vllm",
            label="vLLM / llama.cpp server",
            kind="openai",
            base_url=_host_url(8001),
            needs_api_key=False,
            local=True,
            base_url_editable=True,
            notes="Any server that exposes an OpenAI-compatible /v1 API.",
        ),
        Preset(
            id="custom",
            label="Custom (OpenAI-compatible)",
            kind="openai",
            base_url="",
            needs_api_key=False,
            base_url_editable=True,
            notes="Any OpenAI-compatible endpoint: a company gateway, LiteLLM proxy, Bedrock Access Gateway, etc. "
            "The API key is optional.",
        ),
    ]


def get_preset(preset_id: str) -> Preset | None:
    return next((preset for preset in presets() if preset.id == preset_id), None)
