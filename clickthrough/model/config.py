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
from dataclasses import dataclass

from ..deps import local_interpreter, missing_extra

# §2.7 needs a long-context reasoner: the reviewer reads retrieved source plus
# the rendered evidence, which is exactly the work §4.5 says the judge layer
# cannot do. The default is the most capable current model for that reason.
DEFAULT_MODEL = "claude-opus-5"
DEFAULT_EFFORT = "high"

ENV_MODEL = "CLICKTHROUGH_MODEL"
ENV_EFFORT = "CLICKTHROUGH_EFFORT"
ENV_MAX_TOKENS = "CLICKTHROUGH_MAX_TOKENS"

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

    def __post_init__(self) -> None:
        if self.effort not in EFFORT_LEVELS:
            raise ValueError(
                f"effort {self.effort!r} is not one of {', '.join(EFFORT_LEVELS)}"
            )
        if self.max_tokens <= 0:
            raise ValueError("max_tokens must be positive")

    @classmethod
    def from_env(cls) -> "ModelConfig":
        """Environment first, then the stored setup, then the defaults.

        The order matters: an export for one command must beat a saved setting,
        and a saved setting must beat the built-in default — otherwise choosing
        a model in the setup page would appear to work and quietly not.
        """
        from .. import credentials

        stored = credentials.load()
        raw_tokens = os.environ.get(ENV_MAX_TOKENS)
        return cls(
            model=os.environ.get(ENV_MODEL) or stored.model or DEFAULT_MODEL,
            effort=os.environ.get(ENV_EFFORT) or stored.effort or DEFAULT_EFFORT,
            max_tokens=int(raw_tokens) if raw_tokens else 16000,
        )

    def price(self) -> tuple[float, float] | None:
        """Input and output dollars per million tokens, or None if unknown."""
        return PRICES.get(self.model)


def available() -> bool:
    """Whether the optional model extra can run here."""
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


def explain_unavailable() -> str:
    return missing_extra(
        "the model layer", "pip install anthropic (and set ANTHROPIC_API_KEY)"
    )


__all__ = [
    "ModelConfig",
    "available",
    "explain_unavailable",
    "local_interpreter",
    "DEFAULT_MODEL",
    "EFFORT_LEVELS",
]
