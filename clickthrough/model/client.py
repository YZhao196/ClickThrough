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
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .config import (
    CACHE_READ_MULTIPLIER,
    CACHE_WRITE_MULTIPLIER,
    PROTOCOL_ANTHROPIC,
    PROTOCOL_OPENAI,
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
    """No configured provider can run here."""


class ModelRefused(RuntimeError):
    """The model declined to answer. Recorded, never papered over."""


class ModelRequestError(RuntimeError):
    """The HTTP endpoint answered with an error, or could not be reached.

    Carries the status and a short body so an operator can tell a bad key from
    a wrong model name from an unreachable host. It never carries the key.
    """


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
# The check asks for a colour and a shape, both chosen at random per check and
# never written into the prompt. An earlier version asked for one fixed colour;
# a local vision model called a teal square "blue" while seeing it perfectly,
# which is a failed check for a working endpoint. An OCR version followed, and a
# 7B model read a random 3-digit code correctly only sometimes — that measures
# the model's OCR, not whether pixels arrive. A large shape in a primary colour
# is the capability every vision model has, and the random pair is not
# guessable from the schema.
VISION_COLOURS: dict[str, tuple[int, int, int]] = {
    "red": (200, 30, 30),
    "green": (30, 150, 60),
    "blue": (30, 60, 200),
}
VISION_SHAPES = ("square", "circle", "triangle")

VISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "colour": {"type": "string", "enum": sorted(VISION_COLOURS)},
        "shape": {"type": "string", "enum": list(VISION_SHAPES)},
    },
    "required": ["colour", "shape"],
    "additionalProperties": False,
}

VISION_SYSTEM = """You are being asked one question to check that images
reach you. Name the colour and the shape in the image. Answer with a single
JSON object and nothing else:

  {"colour": "red" | "green" | "blue", "shape": "square" | "circle" | "triangle"}"""

VISION_PROMPT = "What colour and shape are shown in this image?"


def _new_vision_question() -> tuple[str, str]:
    """A colour and a shape the model cannot read from the prompt."""
    import secrets

    colour = sorted(VISION_COLOURS)[secrets.randbelow(len(VISION_COLOURS))]
    shape = VISION_SHAPES[secrets.randbelow(len(VISION_SHAPES))]
    return colour, shape


def _vision_png(colour: str, shape: str, size: int = 240) -> bytes:
    """A large filled shape on white, built here rather than loaded.

    Written by hand because the check must run wherever the client does, and a
    PNG library is not a dependency this package takes.
    """
    import binascii
    import struct
    import zlib

    rgb = VISION_COLOURS[colour]
    pixels = [[(255, 255, 255) for _ in range(size)] for _ in range(size)]
    centre = size // 2
    half = size // 3
    for y in range(size):
        for x in range(size):
            inside = False
            if shape == "square":
                inside = abs(x - centre) <= half and abs(y - centre) <= half
            elif shape == "circle":
                inside = (x - centre) ** 2 + (y - centre) ** 2 <= half**2
            else:  # triangle, apex up
                top = centre - half
                if top <= y <= centre + half:
                    spread = (y - top) * half // (2 * half)
                    inside = abs(x - centre) <= spread
            if inside:
                pixels[y][x] = rgb

    raw = b"".join(
        b"\x00" + b"".join(bytes(pixel) for pixel in row) for row in pixels
    )

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", binascii.crc32(tag + payload) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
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
    vision_answer: str = ""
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
        self.config = config or ModelConfig.from_env()
        if sdk is None and not available(self.config.protocol):
            raise ModelUnavailable(explain_unavailable(self.config.protocol))
        self.spend = Usage()
        self.spend_usd = 0.0
        self.calls = 0
        self.fallbacks = os.environ.get(ENV_FALLBACKS, "").strip() not in ("", "0", "false")
        self._sdk = sdk
        if sdk is not None:
            # An injected SDK is always the Anthropic-shaped seam the tests use.
            self.config = ModelConfig(
                model=self.config.model,
                effort=self.config.effort,
                max_tokens=self.config.max_tokens,
                timeout=self.config.timeout,
                max_retries=self.config.max_retries,
                provider="anthropic",
                protocol=PROTOCOL_ANTHROPIC,
                base_url=self.config.base_url,
                api_key=self.config.api_key,
            )
        elif self.config.protocol == PROTOCOL_ANTHROPIC:
            import anthropic

            # Credentials were resolved by ModelConfig.from_env, which already
            # applies the environment-first order. Passing them explicitly
            # keeps one precedence rule rather than two; when neither is set the
            # SDK's own profile lookup is still left to do its job.
            kwargs: dict[str, Any] = {
                "timeout": self.config.timeout,
                "max_retries": self.config.max_retries,
            }
            if self.config.api_key:
                kwargs["api_key"] = self.config.api_key
            if self.config.base_url:
                kwargs["base_url"] = self.config.base_url
            self._sdk = anthropic.Anthropic(**kwargs)
        else:
            # The OpenAI-compatible path is stdlib only: no optional package,
            # no client object. `urllib` does the request directly.
            self._sdk = None

    @classmethod
    def from_env(cls) -> "ModelClient | None":
        """A client, or None when the configured protocol cannot run. Never raises."""
        config = ModelConfig.from_env()
        if not available(config.protocol):
            return None
        return cls(config)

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
        """One request, in the configured provider's protocol.

        Raises ``ModelRefused`` when the model declines and
        ``ModelRequestError`` when the endpoint rejects or cannot answer.
        """
        if self.config.protocol == PROTOCOL_OPENAI:
            return self._complete_openai(
                system=system,
                content=content,
                schema=schema,
                max_tokens=max_tokens,
                images=images,
            )
        return self._complete_anthropic(
            system=system,
            content=content,
            schema=schema,
            max_tokens=max_tokens,
            effort=effort,
            images=images,
        )

    def _complete_anthropic(
        self,
        *,
        system: str,
        content: list[dict[str, Any]] | str,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        effort: str | None = None,
        images: list[bytes] | None = None,
    ) -> ModelReply:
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

    def _complete_openai(
        self,
        *,
        system: str,
        content: list[dict[str, Any]] | str,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        images: list[bytes] | None = None,
    ) -> ModelReply:
        """One chat-completions request, standard library only.

        The schema is sent twice on purpose: as ``response_format`` where the
        provider honours it, and as text in the system message where it does
        not. A provider that ignores the first still gets the second, and the
        probe's capability check is what proves the answer is usable.
        """
        parts: list[dict[str, Any]] = []
        if isinstance(content, str):
            parts.append({"type": "text", "text": content})
        else:
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append({"type": "text", "text": str(block.get("text") or "")})
        for png in images or ():
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/png;base64,"
                        + base64.standard_b64encode(png).decode("ascii")
                    },
                }
            )

        system_text = system
        if schema is not None:
            system_text = (
                (system_text + "\n\n" if system_text else "")
                + "Return one JSON object and nothing else, matching this schema:\n"
                + json.dumps(schema)
            )
        messages: list[dict[str, Any]] = []
        if system_text:
            messages.append({"role": "system", "content": system_text})
        messages.append({"role": "user", "content": parts if parts else ""})

        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": max_tokens or self.config.max_tokens,
            # Deliberately no temperature: providers disagree about the range,
            # and a run wants the model's own sampling between agents (§8.4).
        }
        if schema is not None:
            # `json_schema` is the stricter shape and the one that makes a
            # local model answer an object rather than echoing the schema.
            # Providers that only implement `json_object` are retried below;
            # the schema is already in the system message either way.
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "answer",
                    "strict": True,
                    "schema": schema,
                },
            }

        try:
            data = self._post_json(self._openai_url(), payload)
        except ModelRequestError as exc:
            if schema is None or not _schema_format_rejected(str(exc)):
                raise
            payload["response_format"] = {"type": "json_object"}
            data = self._post_json(self._openai_url(), payload)
        return self._read_openai(data)

    def _openai_url(self) -> str:
        base = (self.config.base_url or "").strip().rstrip("/")
        if not base:
            raise ModelRequestError(
                f"provider {self.config.provider!r} has no base URL. Set one in "
                "Settings, or with `clickthrough model --set-base-url URL`."
            )
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST JSON, retrying transient failures, without leaking the key."""
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        request = urllib.request.Request(
            url, data=body, headers=headers, method="POST"
        )
        attempts = max(0, int(self.config.max_retries)) + 1
        last: Exception | None = None
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(
                    request, timeout=self.config.timeout
                ) as response:
                    raw = response.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    raise ModelRequestError(
                        f"{self.config.provider} returned a non-JSON body: "
                        f"{_short(raw)!r}"
                    )
                if not isinstance(parsed, dict):
                    raise ModelRequestError(
                        f"{self.config.provider} returned {type(parsed).__name__}, "
                        "not a JSON object"
                    )
                return parsed
            except urllib.error.HTTPError as exc:
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001
                    detail = ""
                # 429 and 5xx are worth retrying; a 401 or 404 is not.
                if exc.code not in (408, 409, 429) and exc.code < 500:
                    raise ModelRequestError(
                        f"{self.config.provider} returned HTTP {exc.code}: "
                        f"{_short(detail)}"
                    ) from exc
                last = exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = exc
            if attempt + 1 < attempts:
                time.sleep(min(8.0, 0.5 * (2**attempt)))
        raise ModelRequestError(
            f"could not reach {self.config.provider} at {url}: "
            f"{type(last).__name__ if last else 'unknown'}: {_short(last)}"
        )

    def _read_openai(self, data: dict[str, Any]) -> ModelReply:
        usage_raw = data.get("usage") or {}
        usage = Usage(
            input_tokens=int(usage_raw.get("prompt_tokens") or 0),
            output_tokens=int(usage_raw.get("completion_tokens") or 0),
        )
        self.spend.add(usage)
        price = self.config.price()
        cost = usage.cost_usd(price)
        if cost is not None:
            self.spend_usd += cost
        self.calls += 1

        choices = data.get("choices") or []
        if not choices:
            raise ModelRequestError(
                f"{self.config.provider} returned no choices: {_short(data)}"
            )
        choice = choices[0] or {}
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            text = "\n".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict)
            )
        else:
            text = str(content or "")
        finish = str(choice.get("finish_reason") or "")
        reply = ModelReply(
            text=text,
            model_identity=self.config.model,
            model_version=str(data.get("model") or self.config.model),
            usage=usage,
            request_id=str(data.get("id") or ""),
            stop_reason=finish,
            cost_usd=cost,
        )
        if finish in ("content_filter", "refusal"):
            reply.refusal_category = finish
            raise ModelRefused(
                f"the model declined this request ({finish}). A declined "
                "judgment is recorded as declined, never re-asked of another "
                "model under this one's identity."
            )
        if text.strip():
            reply.data = _try_json(text)
        return reply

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
            vision_answer=vision.vision_answer,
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

        Asked by reading large characters, because the failure is invisible
        otherwise: the model answers confidently either way. A model that
        cannot see says something unrelated or guesses; a model that can see
        reads the digits. The answer is matched leniently — "42", "The number is
        42" and a JSON `{"text": "42"}` all count — because a formatting
        difference is not a blindness, and the probe's own action parser is
        what enforces the format later.
        """
        expected_colour, expected_shape = _new_vision_question()
        reply, error = self._ask(
            VISION_SYSTEM,
            VISION_PROMPT,
            VISION_SCHEMA,
            images=[_vision_png(expected_colour, expected_shape)],
        )
        if error is not None:
            return EndpointCheck(ok=False, detail=error, model_identity=self.config.model)
        data = reply.data if isinstance(reply.data, dict) else None
        raw_answer = " ".join(
            str((data or {}).get(key) or "") for key in ("colour", "shape")
        ) or reply.text
        lowered = raw_answer.lower()
        answer = _short(reply.text or raw_answer)
        common = {
            "model_identity": reply.model_identity,
            "model_version": reply.model_version,
            "vision_answer": answer,
            "cost_usd": reply.cost_usd,
        }
        if expected_colour not in lowered or expected_shape not in lowered:
            return EndpointCheck(
                ok=False,
                detail=(
                    "the endpoint does not deliver images the model can read: an "
                    f"image of a {expected_colour} {expected_shape} was sent and "
                    f"the answer was {answer or 'nothing'!r}. A folder-and-goal run "
                    "decides what to click from the screenshot and nothing else, so "
                    "every step would be a blind guess — and a blind probe abstains "
                    "on every screen, which reads as an application nobody can "
                    "navigate."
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
            "provider": self.config.provider,
            "protocol": self.config.protocol,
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


def _schema_format_rejected(error: str) -> bool:
    """Whether a 400 is about the strict response_format, not the request.

    The fallback exists for providers that implement `json_object` and not
    `json_schema`. A 400 about the model name or an image must not be retried
    as if the format were the problem, or a real configuration error is hidden
    behind a second, differently-worded one.
    """
    lowered = error.lower()
    return "400" in lowered and any(
        word in lowered for word in ("response_format", "json_schema", "json schema")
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
    # A provider that ignored `response_format` often wraps the object in a
    # markdown fence. That is a formatting difference, not a missing answer, so
    # it is unwrapped rather than thrown away — the capability check still
    # decides whether the endpoint can be used.
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else stripped
        if stripped.rstrip().endswith("```"):
            stripped = stripped.rstrip()[:-3]
        stripped = stripped.strip()
    if not stripped.startswith("{"):
        start, end = stripped.find("{"), stripped.rfind("}")
        if start < 0 or end <= start:
            return None
        stripped = stripped[start : end + 1]
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None
