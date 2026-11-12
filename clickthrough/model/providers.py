"""The model providers this tool can talk to. Design §2.7.

Two wire protocols cover the useful field:

- **Anthropic Messages** — Anthropic itself, and gateways that implement its
  shape (DeepSeek's `/anthropic` endpoint, some proxies).
- **OpenAI chat completions** — OpenAI, and the large set of providers that
  copied its request shape: DeepSeek, OpenRouter, Groq, Together, Fireworks,
  Mistral, xAI, Ollama, LM Studio, vLLM, and most self-hosted gateways.

A provider is data, not a subclass: name, protocol, default address, default
model, and the environment variable people already have for its key. Adding one
is a registry entry. A provider that needs something more than the two shapes —
Azure's deployment-specific URL and `api-key` header, for instance — can be
reached through the `custom` entries and its base URL.

**What a provider must do for a run.** Two capabilities, checked before a run
starts (§2.7): return a JSON object for a structured request, and actually
deliver an image. A text-only model is a perfectly good judge or reviewer and a
useless computer-use probe, and the check reports which it is rather than
discovering it after the application has been started.
"""

from __future__ import annotations

from dataclasses import dataclass

PROTOCOL_ANTHROPIC = "anthropic"
PROTOCOL_OPENAI = "openai"


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    protocol: str
    base_url: str
    default_model: str
    env_key: str = ""
    env_base: str = ""
    # A local server is configured by existing, not by having a key. Ollama and
    # LM Studio deliberately accept no credential on a default install.
    local: bool = False
    note: str = ""


PROVIDERS: dict[str, Provider] = {
    "anthropic": Provider(
        name="anthropic",
        label="Anthropic",
        protocol=PROTOCOL_ANTHROPIC,
        base_url="",  # the SDK default
        default_model="claude-opus-5",
        env_key="ANTHROPIC_API_KEY",
        env_base="ANTHROPIC_BASE_URL",
        note="The native Messages protocol.",
    ),
    "anthropic-compatible": Provider(
        name="anthropic-compatible",
        label="Anthropic-compatible gateway",
        protocol=PROTOCOL_ANTHROPIC,
        base_url="",
        default_model="claude-opus-5",
        env_key="CLICKTHROUGH_API_KEY",
        env_base="CLICKTHROUGH_BASE_URL",
        note="A proxy or gateway that implements the Messages API.",
    ),
    "openai": Provider(
        name="openai",
        label="OpenAI",
        protocol=PROTOCOL_OPENAI,
        base_url="https://api.openai.com/v1",
        default_model="gpt-4.1",
        env_key="OPENAI_API_KEY",
        env_base="OPENAI_BASE_URL",
    ),
    "deepseek": Provider(
        name="deepseek",
        label="DeepSeek",
        protocol=PROTOCOL_OPENAI,
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        env_key="DEEPSEEK_API_KEY",
        env_base="DEEPSEEK_BASE_URL",
        note="deepseek-chat is text-only; the vision check will fail for it.",
    ),
    "openrouter": Provider(
        name="openrouter",
        label="OpenRouter",
        protocol=PROTOCOL_OPENAI,
        base_url="https://openrouter.ai/api/v1",
        default_model="openai/gpt-4.1",
        env_key="OPENROUTER_API_KEY",
        env_base="OPENROUTER_BASE_URL",
        note="One key, many vendors; the model name chooses the vendor.",
    ),
    "groq": Provider(
        name="groq",
        label="Groq",
        protocol=PROTOCOL_OPENAI,
        base_url="https://api.groq.com/openai/v1",
        default_model="meta-llama/llama-4-scout-17b-16e-instruct",
        env_key="GROQ_API_KEY",
        env_base="GROQ_BASE_URL",
    ),
    "together": Provider(
        name="together",
        label="Together AI",
        protocol=PROTOCOL_OPENAI,
        base_url="https://api.together.xyz/v1",
        default_model="meta-llama/Llama-3.2-11B-Vision-Instruct-Turbo",
        env_key="TOGETHER_API_KEY",
        env_base="TOGETHER_BASE_URL",
    ),
    "fireworks": Provider(
        name="fireworks",
        label="Fireworks AI",
        protocol=PROTOCOL_OPENAI,
        base_url="https://api.fireworks.ai/inference/v1",
        default_model="accounts/fireworks/models/llama-v3p2-11b-vision-instruct",
        env_key="FIREWORKS_API_KEY",
        env_base="FIREWORKS_BASE_URL",
    ),
    "mistral": Provider(
        name="mistral",
        label="Mistral",
        protocol=PROTOCOL_OPENAI,
        base_url="https://api.mistral.ai/v1",
        default_model="pixtral-large-latest",
        env_key="MISTRAL_API_KEY",
        env_base="MISTRAL_BASE_URL",
    ),
    "xai": Provider(
        name="xai",
        label="xAI",
        protocol=PROTOCOL_OPENAI,
        base_url="https://api.x.ai/v1",
        default_model="grok-2-vision-latest",
        env_key="XAI_API_KEY",
        env_base="XAI_BASE_URL",
    ),
    "ollama": Provider(
        name="ollama",
        label="Ollama (local)",
        protocol=PROTOCOL_OPENAI,
        base_url="http://127.0.0.1:11434/v1",
        default_model="llama3.2-vision",
        env_key="OLLAMA_API_KEY",
        env_base="OLLAMA_BASE_URL",
        local=True,
        note="Local; no key is required by a default install.",
    ),
    "lmstudio": Provider(
        name="lmstudio",
        label="LM Studio (local)",
        protocol=PROTOCOL_OPENAI,
        base_url="http://127.0.0.1:1234/v1",
        default_model="local-model",
        env_key="LMSTUDIO_API_KEY",
        env_base="LMSTUDIO_BASE_URL",
        local=True,
    ),
    "vllm": Provider(
        name="vllm",
        label="vLLM (local or self-hosted)",
        protocol=PROTOCOL_OPENAI,
        base_url="http://127.0.0.1:8000/v1",
        default_model="local-model",
        env_key="VLLM_API_KEY",
        env_base="VLLM_BASE_URL",
        local=True,
    ),
    "custom": Provider(
        name="custom",
        label="Custom OpenAI-compatible endpoint",
        protocol=PROTOCOL_OPENAI,
        base_url="",
        default_model="",
        env_key="CLICKTHROUGH_API_KEY",
        env_base="CLICKTHROUGH_BASE_URL",
        note="Set the base URL and model; any OpenAI-compatible server works.",
    ),
}

DEFAULT_PROVIDER = "anthropic"


def get(name: str) -> Provider:
    key = (name or DEFAULT_PROVIDER).strip().lower()
    if key not in PROVIDERS:
        raise ValueError(
            f"unknown provider {name!r}; known: {', '.join(sorted(PROVIDERS))}"
        )
    return PROVIDERS[key]


def names() -> list[str]:
    return sorted(PROVIDERS)


def entries() -> list[dict[str, str]]:
    """The registry as a settings page can render it, without any secret."""
    return [
        {
            "name": p.name,
            "label": p.label,
            "protocol": p.protocol,
            "base_url": p.base_url,
            "default_model": p.default_model,
            "local": "yes" if p.local else "",
            "note": p.note,
        }
        for p in (PROVIDERS[n] for n in names())
    ]
