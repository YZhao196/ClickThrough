"""The one place a request is made. Design §2.7, §4.5.

Everything that talks to a model goes through here so that three things happen
once rather than three times: cost is accounted, a refusal is recorded, and a
transient failure is retried by the SDK rather than by hand.

**Cost is not incidental.** §4.5 makes the point that the reviewer is a cost
centre comparable to the browser agent, and that a hallucinated route corrupts
the metric it is paying for. A deployment that cannot say what a run cost cannot
make that trade. Every reply carries its token usage and, for a model whose
price is known, its dollars; ``ModelClient.spend`` accumulates across a process.

**A refusal is data, not an error.** Safety classifiers can decline a request
(HTTP 200, ``stop_reason: "refusal"``). This system's whole claim rests on
knowing which model produced which judgment (§9, §7), so a declined judgment is
recorded as declined — never quietly re-asked of a different model, which would
put an answer in the report under a model identity that did not give it.
Server-side fallbacks are therefore off by default and available by
configuration.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field
from typing import Any

from .config import (
    CACHE_READ_MULTIPLIER,
    CACHE_WRITE_MULTIPLIER,
    ModelConfig,
    available,
    explain_unavailable,
)

ENV_FALLBACKS = "CLICKTHROUGH_FALLBACKS"
ENV_API_KEY = "ANTHROPIC_API_KEY"
ENV_AUTH_TOKEN = "ANTHROPIC_AUTH_TOKEN"
ENV_BASE_URL = "ANTHROPIC_BASE_URL"

# Models that predate the effort parameter and still take a fixed thinking
# budget. Kept as a list rather than a version comparison because the SDK has no
# capability query and a wrong guess would be a 400 at request time.
_LEGACY_THINKING = ("claude-haiku-4-5",)
_NO_EFFORT = ("claude-haiku-4-5",)
_LEGACY_THINKING_BUDGET = 4096


class ModelUnavailable(RuntimeError):
    """The optional model extra is not installed."""


class ModelRefused(RuntimeError):
    """The model declined to answer. Recorded, never papered over."""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_creation_input_tokens += other.cache_creation_input_tokens
        self.cache_read_input_tokens += other.cache_read_input_tokens

    def cost_usd(self, price: tuple[float, float] | None) -> float | None:
        """Dollars for this usage, or None when the price is unknown."""
        if price is None:
            return None
        in_rate, out_rate = price[0] / 1_000_000, price[1] / 1_000_000
        return (
            self.input_tokens * in_rate
            + self.cache_creation_input_tokens * in_rate * CACHE_WRITE_MULTIPLIER
            + self.cache_read_input_tokens * in_rate * CACHE_READ_MULTIPLIER
            + self.output_tokens * out_rate
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
        }


@dataclass
class ModelReply:
    """One answer, with everything needed to attribute and price it."""

    text: str = ""
    data: dict[str, Any] | None = None
    model_identity: str = ""
    model_version: str = ""
    usage: Usage = field(default_factory=Usage)
    request_id: str = ""
    stop_reason: str = ""
    refusal_category: str | None = None
    cost_usd: float | None = None

    @property
    def refused(self) -> bool:
        return self.stop_reason == "refusal"


# The same shape the computer-use probe asks for, reduced to one field. It is
# deliberately not a toy schema: the question is whether *this* endpoint returns
# a JSON object for a schema-constrained request, which is the thing the probe
# needs and the thing a gateway that only half-implements the Messages API does
# not do.
CHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["click", "scroll", "done", "abandon"]},
        "reasoning": {"type": "string"},
    },
    "required": ["action", "reasoning"],
    "additionalProperties": False,
}

CHECK_SYSTEM = """You are being asked one question to check that this
connection works. Answer with a single JSON object and nothing else — no
sentence before it and none after — using the action `done` and one short
sentence of reasoning:

  {"action": "done", "reasoning": "<one short sentence>"}"""

CHECK_PROMPT = "Answer `done` with a short reason."


# The second question, and the one the product cannot survive being wrong about.
# A folder-and-goal run is a *vision* probe: it decides what to click from a
# screenshot and nothing else. If the pixels never reach the model, every step
# is a blind guess, the probe abstains on every screen, and the report says the
# application could not be navigated — a fabricated interface finding, produced
# entirely by a gateway that accepts image blocks and drops them.
#
# The failure is invisible from the reply, which is why it is asked here. A
# model that cannot see says so, or guesses; a model that can see names the
# colour. Four choices rather than a free answer, so a guess is wrong three
# times in four instead of merely differently-worded.
VISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "colour": {"type": "string", "enum": ["red", "teal", "purple", "orange"]}
    },
    "required": ["colour"],
    "additionalProperties": False,
}

VISION_SYSTEM = """You are being asked one question to check that images
reach you. Answer with a single JSON object and nothing else, naming the
colour of the image you were shown:

  {"colour": "red" | "teal" | "purple" | "orange"}"""

VISION_PROMPT = "What colour is this image?"

# Teal, because it is the least guessable of the four: a model reaching for a
# default colour says red or blue long before this one.
VISION_COLOUR_NAME = "teal"
VISION_COLOUR_RGB = (0, 128, 128)


def _solid_png(rgb: tuple[int, int, int], width: int = 24, height: int = 24) -> bytes:
    """A PNG of one flat colour, built here rather than loaded from a fixture.

    Small on purpose: the question is whether pixels arrive at all, and a bigger
    image only makes the answer more expensive to obtain. Written by hand
    because the check must run wherever the client does, and a PNG library is
    not a dependency this package takes.
    """
    import binascii
    import struct
    import zlib

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", binascii.crc32(tag + payload) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


@dataclass
class EndpointCheck:
    """What the two questions found out about the endpoint.

    Two capabilities are required, and they fail independently:

    - ``structured_ok`` — a schema-constrained request comes back as an object.
    - ``vision_ok`` — an image actually reaches the model.
    """

    ok: bool
    detail: str = ""
    structured_ok: bool = False
    vision_ok: bool = False
    model_identity: str = ""
    model_version: str = ""
    reply_text: str = ""
    colour_answer: str = ""
    cost_usd: float | None = None


def _image_block(png: bytes) -> dict[str, Any]:
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.standard_b64encode(png).decode("ascii"),
        },
    }


class ModelClient:
    """A thin, priced, provenance-carrying wrapper over the Messages API."""

    def __init__(self, config: ModelConfig | None = None, *, sdk: Any = None) -> None:
        if sdk is None and not available():
            raise ModelUnavailable(explain_unavailable())
        self.config = config or ModelConfig.from_env()
        self.spend = Usage()
        self.spend_usd = 0.0
        self.calls = 0
        self.fallbacks = os.environ.get(ENV_FALLBACKS, "").strip() not in ("", "0", "false")
        if sdk is not None:
            self._sdk = sdk
        else:
            import anthropic

            from .. import credentials

            stored = credentials.load()
            # Credentials resolve from the environment, per the SDK's own
            # order: ANTHROPIC_API_KEY, then ANTHROPIC_AUTH_TOKEN, then a
            # logged-in profile. The stored key is passed only when the
            # environment is silent, so an export for one command still wins and
            # the SDK's own lookup is left to do its job otherwise.
            kwargs: dict[str, Any] = {
                "timeout": self.config.timeout,
                "max_retries": self.config.max_retries,
            }
            if stored.api_key and not (
                os.environ.get(ENV_API_KEY) or os.environ.get(ENV_AUTH_TOKEN)
            ):
                kwargs["api_key"] = stored.api_key
            if stored.base_url and not os.environ.get(ENV_BASE_URL):
                kwargs["base_url"] = stored.base_url
            self._sdk = anthropic.Anthropic(**kwargs)

    @classmethod
    def from_env(cls) -> "ModelClient | None":
        """A client, or None when the extra is absent. Never raises."""
        if not available():
            return None
        return cls(ModelConfig.from_env())

    # -- requests ---------------------------------------------------------

    def complete(
        self,
        *,
        system: str,
        content: list[dict[str, Any]] | str,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        effort: str | None = None,
        images: list[bytes] | None = None,
    ) -> ModelReply:
        """One request. Raises ``ModelRefused`` when the model declines."""
        blocks: list[dict[str, Any]] = []
        for png in images or ():
            blocks.append(_image_block(png))
        if isinstance(content, str):
            blocks.append({"type": "text", "text": content})
        else:
            blocks.extend(content)

        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": max_tokens or self.config.max_tokens,
            "messages": [{"role": "user", "content": blocks}],
        }
        if system:
            # Stable text first so it can be cached across the many requests a
            # run makes (§4.5). The volatile part of a prompt is the state, and
            # that goes in the message, after the cache breakpoint.
            kwargs["system"] = [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ]

        output_config: dict[str, Any] = {}
        if self.config.model not in _NO_EFFORT:
            output_config["effort"] = effort or self.config.effort
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        if output_config:
            kwargs["output_config"] = output_config

        if self.config.model in _LEGACY_THINKING:
            kwargs["thinking"] = {
                "type": "enabled",
                "budget_tokens": _LEGACY_THINKING_BUDGET,
            }
        else:
            kwargs["thinking"] = {"type": "adaptive"}

        response = self._send(kwargs)
        return self._read(response)

    def _send(self, kwargs: dict[str, Any]):
        if self.fallbacks:
            return self._sdk.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                **kwargs,
            )
        return self._sdk.messages.create(**kwargs)

    def _read(self, response: Any) -> ModelReply:
        usage = _usage_of(response)
        self.spend.add(usage)
        price = self.config.price()
        cost = usage.cost_usd(price)
        if cost is not None:
            self.spend_usd += cost
        self.calls += 1

        served = str(getattr(response, "model", "") or self.config.model)
        reply = ModelReply(
            model_identity=self.config.model,
            model_version=served,
            usage=usage,
            request_id=str(getattr(response, "_request_id", "") or ""),
            stop_reason=str(getattr(response, "stop_reason", "") or ""),
            cost_usd=cost,
        )
        if reply.refused:
            details = getattr(response, "stop_details", None)
            reply.refusal_category = getattr(details, "category", None) if details else None
            raise ModelRefused(
                f"the model declined this request "
                f"(category={reply.refusal_category!r}). A declined judgment is "
                "recorded as declined: re-asking a different model would put an "
                "answer in the report under a model identity that did not give it."
            )

        texts = [
            block.text
            for block in response.content
            if getattr(block, "type", "") == "text"
        ]
        reply.text = "\n".join(t for t in texts if t)
        if reply.text.strip():
            reply.data = _try_json(reply.text)
        return reply

    # -- capability -------------------------------------------------------

    def check_endpoint(self) -> EndpointCheck:
        """Ask the endpoint the two questions a run depends on, cheaply.

        A folder-and-goal probe needs two things, and they fail independently:

        - **A structured answer.** Every step asks for its action as a JSON
          object, and an endpoint that ignores ``output_config.format`` answers
          in prose instead.
        - **The pixels.** The probe decides what to click from a screenshot and
          nothing else. An endpoint that accepts an image block and drops it
          leaves the probe blind, and a blind probe abstains on every screen.

        Both failures arrive looking like the *application* being unnavigable,
        which is the one thing this tool must never report by accident (§9).
        Both are asked here, before anything is started, so the answer costs one
        cheap call rather than a run.

        Never raises for a bad answer. A refusal or an unreachable host is a
        failed check, because the caller's next move is the same either way and
        a traceback is a worse way to say it.
        """
        structured = self._check_structured_output()
        vision = self._check_vision()
        if not structured.ok:
            detail = structured.detail
        elif not vision.ok:
            detail = vision.detail
        else:
            detail = "the endpoint returns a structured answer and delivers images."
        costs = [c for c in (structured.cost_usd, vision.cost_usd) if c is not None]
        return EndpointCheck(
            ok=structured.ok and vision.ok,
            detail=detail,
            structured_ok=structured.ok,
            vision_ok=vision.ok,
            model_identity=structured.model_identity or vision.model_identity,
            model_version=structured.model_version or vision.model_version,
            reply_text=structured.reply_text,
            colour_answer=vision.colour_answer,
            cost_usd=sum(costs) if costs else None,
        )

    def _check_structured_output(self) -> EndpointCheck:
        reply, error = self._ask(CHECK_SYSTEM, CHECK_PROMPT, CHECK_SCHEMA)
        if error is not None:
            return EndpointCheck(ok=False, detail=error, model_identity=self.config.model)
        seen = _short(reply.text)
        data = reply.data if isinstance(reply.data, dict) else None
        common = {
            "model_identity": reply.model_identity,
            "model_version": reply.model_version,
            "reply_text": seen,
            "cost_usd": reply.cost_usd,
        }
        if data is None or "action" not in data:
            return EndpointCheck(
                ok=False,
                detail=(
                    "the endpoint does not honour the requested output schema: a "
                    "schema-constrained request came back without a JSON object. "
                    "Every step of a run asks this way, so a run here would fail "
                    "at its first decision."
                ),
                **common,
            )
        return EndpointCheck(ok=True, detail="structured answers arrive.", **common)

    def _check_vision(self) -> EndpointCheck:
        """Whether an image put on the wire actually reaches the model.

        Asked with a flat colour and four choices, because the failure is
        invisible otherwise: the model answers confidently either way. A model
        that cannot see says so, or guesses — and three of the four answers are
        wrong, which is the point of choosing four.
        """
        reply, error = self._ask(
            VISION_SYSTEM,
            VISION_PROMPT,
            VISION_SCHEMA,
            images=[_solid_png(VISION_COLOUR_RGB)],
        )
        if error is not None:
            return EndpointCheck(ok=False, detail=error, model_identity=self.config.model)
        data = reply.data if isinstance(reply.data, dict) else None
        answer = _short((data or {}).get("colour") or reply.text)
        common = {
            "model_identity": reply.model_identity,
            "model_version": reply.model_version,
            "colour_answer": answer,
            "cost_usd": reply.cost_usd,
        }
        if (data or {}).get("colour") != VISION_COLOUR_NAME:
            return EndpointCheck(
                ok=False,
                detail=(
                    "the endpoint does not deliver images to the model: a solid "
                    f"{VISION_COLOUR_NAME} image was sent and the answer was "
                    f"{answer or 'nothing'!r}. A folder-and-goal run decides what "
                    "to click from the screenshot and nothing else, so every step "
                    "would be a blind guess — and a blind probe abstains on every "
                    "screen, which reads as an application nobody can navigate."
                ),
                **common,
            )
        return EndpointCheck(ok=True, detail="images reach the model.", **common)

    def _ask(
        self,
        system: str,
        prompt: str,
        schema: dict[str, Any],
        images: list[bytes] | None = None,
    ) -> tuple[Any, str | None]:
        """One check request. Returns ``(reply, None)`` or ``(None, why)``."""
        try:
            return (
                self.complete(
                    system=system,
                    content=prompt,
                    schema=schema,
                    images=images,
                    max_tokens=1024,
                ),
                None,
            )
        except ModelRefused as exc:
            return None, f"the model declined the check: {exc}"
        except Exception as exc:  # noqa: BLE001 — an unreachable host is a result
            return None, f"the endpoint could not be reached: {type(exc).__name__}: {exc}"

    # -- reporting --------------------------------------------------------

    def spend_report(self) -> dict[str, Any]:
        """What this client has cost so far. §4.5."""
        return {
            "model": self.config.model,
            "calls": self.calls,
            "tokens": self.spend.to_dict(),
            "cost_usd": round(self.spend_usd, 4),
            "priced": self.config.price() is not None,
            "effort": self.config.effort,
        }


def _usage_of(response: Any) -> Usage:
    raw = getattr(response, "usage", None)
    if raw is None:
        return Usage()
    return Usage(
        input_tokens=int(getattr(raw, "input_tokens", 0) or 0),
        output_tokens=int(getattr(raw, "output_tokens", 0) or 0),
        cache_creation_input_tokens=int(
            getattr(raw, "cache_creation_input_tokens", 0) or 0
        ),
        cache_read_input_tokens=int(getattr(raw, "cache_read_input_tokens", 0) or 0),
    )


def _short(text: Any, limit: int = 240) -> str:
    """A reply, trimmed for a message: enough to diagnose, short enough to read."""
    seen = str(text or "").strip()
    return seen if len(seen) <= limit else seen[:limit] + "…"


def _try_json(text: str) -> dict[str, Any] | None:
    """Parse a structured-output reply.

    A schema-constrained reply is guaranteed to be valid JSON, but the parser
    stays tolerant because a non-schema call also lands here and its text is
    prose.
    """
    stripped = text.strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None
