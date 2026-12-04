"""Model configuration and the optional-extra guard. Design §2.7, §4.5, §6.4.

Which model runs, how hard it thinks, and how much it is allowed to spend. Kept
in one place because §4.5 makes cost a first-class property of this system: the
reviewer is an LLM reading substantial retrieved context once per run, so it is
a cost centre comparable to the browser agent itself, and a deployment that
cannot name its model or bound its spend cannot be operated.

Environment, not arguments, because the model is a property of the deployment
rather than of a single analysis — the same reason retrieval is configured that
way. Every variable is optional; with none of them set the stand-ins run and
nothing here is imported.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from ..deps import local_interpreter, missing_extra
from .providers import (
    DEFAULT_PROVIDER,
    PROTOCOL_ANTHROPIC,
    PROTOCOL_OPENAI,
    get as get_provider,
)

# §2.7 needs a long-context reasoner: the reviewer reads retrieved source plus
# the rendered evidence, which is exactly the work §4.5 says the judge layer
# cannot do. The default is the most capable current model for that reason.
DEFAULT_MODEL = "claude-opus-5"
DEFAULT_EFFORT = "high"

ENV_PROVIDER = "CLICKTHROUGH_PROVIDER"
ENV_MODEL = "CLICKTHROUGH_MODEL"
ENV_EFFORT = "CLICKTHROUGH_EFFORT"
ENV_MAX_TOKENS = "CLICKTHROUGH_MAX_TOKENS"
ENV_BASE_URL = "CLICKTHROUGH_BASE_URL"
ENV_API_KEY = "CLICKTHROUGH_API_KEY"

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# Per-million-token prices, input and output, for the models this can plausibly
# be pointed at. Used for §4.5's cost accounting; a model not listed reports
# tokens and no money rather than a guessed price.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-fable-5-1": (10.00, 50.00),
    # A few of the models the provider registry can start with. A model not
    # listed reports tokens and no money rather than a guessed price; that is
    # the honest result for a self-hosted server or an unfamiliar vendor.
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "deepseek-chat": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "openai/gpt-4.1": (2.00, 8.00),
}

# Cache economics: a write costs a premium, a read a discount. Recording both
# is what makes a cache decision falsifiable instead of assumed.
CACHE_WRITE_MULTIPLIER = 1.25
CACHE_READ_MULTIPLIER = 0.10


@dataclass(frozen=True)
class ModelConfig:
    """What to ask, and how much to allow."""

    model: str = DEFAULT_MODEL
    effort: str = DEFAULT_EFFORT
    max_tokens: int = 16000
    timeout: float = 300.0
    max_retries: int = 2
    # -- provider ---------------------------------------------------------
    provider: str = DEFAULT_PROVIDER
    protocol: str = PROTOCOL_ANTHROPIC
    base_url: str = ""
    # Never in a repr or a log line. The client sends it; nothing displays it.
    api_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if self.effort not in EFFORT_LEVELS:
            raise ValueError(
                f"effort {self.effort!r} is not one of {', '.join(EFFORT_LEVELS)}"
            )
        if self.max_tokens <= 0:
            raise ValueError("max_tokens must be positive")
        if self.protocol not in (PROTOCOL_ANTHROPIC, PROTOCOL_OPENAI):
            raise ValueError(f"unknown protocol {self.protocol!r}")
        get_provider(self.provider)  # refuses an unknown name with the list

    @classmethod
    def from_env(cls) -> "ModelConfig":
        """Environment first, then the stored setup, then the provider default.

        The order matters: an export for one command must beat a saved setting,
        and a saved setting must beat the built-in default — otherwise choosing
        a model in the setup page would appear to work and quietly not.

        A stored model or base URL follows its *provider*. Switching provider
        must not carry a Claude model name to OpenAI, or an OpenAI base URL to
        Anthropic; those are the two failure modes this function exists to
        prevent.
        """
        from .. import credentials

        stored = credentials.load()
        name = (os.environ.get(ENV_PROVIDER) or stored.provider or DEFAULT_PROVIDER).strip().lower()
        spec = get_provider(name)
        same_provider = not stored.provider or stored.provider == name
        raw_tokens = os.environ.get(ENV_MAX_TOKENS)

        base_url = (
            os.environ.get(ENV_BASE_URL)
            or (os.environ.get(spec.env_base) if spec.env_base else "")
            or (stored.base_url if same_provider else "")
            or spec.base_url
        )
        api_key = (
            os.environ.get(ENV_API_KEY)
            or (os.environ.get(spec.env_key) if spec.env_key else "")
            or (
                os.environ.get("ANTHROPIC_AUTH_TOKEN")
                if spec.protocol == PROTOCOL_ANTHROPIC
                else ""
            )
            or stored.key_for(name)
            or (stored.api_key if same_provider else "")
        )
        return cls(
            model=(
                os.environ.get(ENV_MODEL)
                or (stored.model if same_provider else "")
                or spec.default_model
                or DEFAULT_MODEL
            ),
            effort=os.environ.get(ENV_EFFORT) or (stored.effort if same_provider else "") or DEFAULT_EFFORT,
            max_tokens=int(raw_tokens) if raw_tokens else 16000,
            provider=name,
            protocol=spec.protocol,
            base_url=base_url,
            api_key=api_key,
        )

    def price(self) -> tuple[float, float] | None:
        """Input and output dollars per million tokens, or None if unknown."""
        return PRICES.get(self.model)


def sdk_available() -> bool:
    """Whether the Anthropic SDK is importable, whichever provider is configured.

    ``available()`` answers a different question: whether the *configured*
    protocol can run, which is true on the OpenAI-compatible path with no
    package installed. Code that imports ``anthropic`` itself — the model-layer
    tests, and anything speaking the Messages protocol directly — has to ask
    this one, or a machine configured for Ollama reports the extra as present
    and then fails on the import.
    """
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


def available(protocol: str | None = None) -> bool:
    """Whether the configured protocol can run here.

    The OpenAI-compatible path is standard library only, so selecting one of
    those providers works without the optional package. Anthropic still needs
    its SDK, because the Messages API's structured output and thinking fields
    are its own.
    """
    if protocol is None:
        try:
            protocol = ModelConfig.from_env().protocol
        except Exception:  # noqa: BLE001 — an unreadable setting is not a crash
            protocol = PROTOCOL_ANTHROPIC
    if protocol == PROTOCOL_OPENAI:
        return True
    return sdk_available()


def explain_unavailable(protocol: str | None = None) -> str:
    if protocol == PROTOCOL_OPENAI:
        return "the OpenAI-compatible client needs no optional package"
    return missing_extra(
        "the model layer",
        "pip install anthropic, or select an OpenAI-compatible provider with "
        "`clickthrough model --set-provider openai` (no extra needed)",
    )


__all__ = [
    "ModelConfig",
    "available",
    "sdk_available",
    "explain_unavailable",
    "local_interpreter",
    "DEFAULT_MODEL",
    "EFFORT_LEVELS",
    "PROTOCOL_ANTHROPIC",
    "PROTOCOL_OPENAI",
]
