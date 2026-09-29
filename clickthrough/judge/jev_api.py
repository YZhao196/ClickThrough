"""The judge engine, backed by a model. Design §2.8, §6.

The judge answers typed questions over supplied text at a volume where an LLM
reviewer is unaffordable (§6.1) — N agents × M scenarios × tens of steps, per
tenant per day. Everything about the shape of a request here follows from the
mandatory rules of §6.3, which are the reason the rules are enforced by
validators in ``judge/base.py`` rather than trusted to whoever writes a
question:

- **Atomic.** One question, one thing. The compound and arithmetic bans live in
  ``QuestionSpec.__post_init__``, so a bad question cannot be constructed and
  therefore cannot reach this engine.
- **Batched per step.** All questions for one step travel in one request against
  one state, because a question that depended on another's answer would not be
  a batch (§6.3 rule 6).
- **Abstain is always available.** It is part of every option set, so the engine
  always has somewhere to go that is not a guess. Independent measurement found
  86% of answerable cases returned at exactly 1.00 confidence with no
  out-of-scope flag; an abstain option is the mitigation the design prescribes.
- **No score.** The seam exposes no severity primitive at all, so there is
  nothing here to call (§6.3 rule 4).

**Containment is enforced twice.** The reply is constrained by schema to the
union of the options offered, and then ``validate_response`` checks each answer
against *its own* question's options. §13.2 is explicit that containment means
"cannot return an answer outside the provided options", not "the answer is
true", so the second check is not redundant — a well-typed wrong decision
produces no error at all.
"""

from __future__ import annotations

import json
from typing import Any

from .base import (
    JudgeAnswer,
    JudgeRequest,
    JudgeResponse,
    QuestionKind,
    validate_response,
)

IDENTITY = "claude-judge"

SYSTEM = """You are answering typed questions about a single recorded step of a \
web application being used by an automated agent.

You are given the state — what was on the screen and what the agent did — and \
one or more questions about it.

Rules:
  - Answer each question independently. No question depends on another's answer.
  - Answer only from the state given. Do not infer from what you assume the \
application usually does.
  - Every question offers an abstain option. Use it when the state does not \
determine the answer. Guessing is worse than abstaining: an abstention is \
recorded as information, a wrong confident answer is recorded as a finding.
  - Report your own confidence honestly. It is calibrated downstream, so an \
inflated confidence is corrected at your expense.
  - Write the reasoning field as a technical note to the engineer reading the \
finding: the evidence in the state that determines the answer, stated plainly. \
One or two sentences, no preamble, no restating the question, no hedging in \
prose — the confidence field carries the uncertainty."""

ANSWER_SCHEMA_HEAD = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question_id": {"type": "string"},
                    "value": {"type": "string"},
                    "confidence": {"type": "number"},
                    "reasoning": {"type": "string"},
                },
                "required": ["question_id", "value", "confidence", "reasoning"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["answers"],
    "additionalProperties": False,
}


class ClaudeJudge:
    """A ``Judge`` over the Messages API."""

    identity = IDENTITY

    def __init__(self, client: Any) -> None:
        self.client = client
        self.version = getattr(getattr(client, "config", None), "model", "") or "unknown"
        self.spend_usd = 0.0

    def profile_id(self) -> str:
        """The calibration profile this engine needs. §7, §6.4.

        Scoped to the engine and its version, because independent measurement
        found calibration errors running in opposite directions by question type
        and a model change moving them again. Reusing one model's calibration
        for another would apply a correction fitted to different errors — which
        is also why the drift detector treats a changed profile as a change in
        the instrument rather than as noise.
        """
        return f"{IDENTITY}@{self.version}"

    def answer(self, request: JudgeRequest) -> JudgeResponse:
        if not request.questions:
            return JudgeResponse(
                state_id=request.state_id,
                answers=[],
                model_identity=self.identity,
                model_version=self.version,
            )

        reply = self.client.complete(
            system=SYSTEM,
            content=self._prompt(request),
            schema=_schema_for(request),
            max_tokens=2048,
        )
        self.spend_usd += reply.cost_usd or 0.0
        response = self._to_response(request, reply)
        validate_response(request, response)
        return response

    # -- prompt -----------------------------------------------------------

    def _prompt(self, request: JudgeRequest) -> str:
        lines = [
            f"State {request.state_id}",
            "",
            request.state_text,
            "",
            "Questions:",
        ]
        for spec in request.questions:
            lines.append("")
            lines.append(f"[{spec.id}]")
            lines.append(spec.render())
        lines.append("")
        lines.append(
            "Answer every question above, one answer each, keyed by its id."
        )
        return "\n".join(lines)

    # -- answer -----------------------------------------------------------

    def _to_response(self, request: JudgeRequest, reply: Any) -> JudgeResponse:
        by_id = {spec.id: spec for spec in request.questions}
        allowed: dict[str, set[str]] = {
            spec.id: {option.value for option in spec.options()}
            for spec in request.questions
        }
        answers: list[JudgeAnswer] = []
        seen: set[str] = set()
        for entry in (reply.data or {}).get("answers") or []:
            if not isinstance(entry, dict):
                continue
            qid = str(entry.get("question_id") or "").strip()
            if qid not in by_id or qid in seen:
                continue
            value = str(entry.get("value") or "").strip()
            if value not in allowed[qid]:
                # The schema constrains the union of every option offered; this
                # refuses one question's option offered as another's answer.
                value = _abstain_of(by_id[qid])
            seen.add(qid)
            answers.append(
                JudgeAnswer(
                    question_id=qid,
                    value=value,
                    confidence=_clamp(_float(entry.get("confidence"), 0.0)),
                    reasoning=str(entry.get("reasoning") or "").strip(),
                )
            )

        # A question the engine did not answer is an abstention, not a hole:
        # ``validate_response`` requires every question to be answered, and
        # inventing a value would be exactly the well-typed wrong decision §13.2
        # warns about.
        for spec in request.questions:
            if spec.id in seen:
                continue
            answers.append(
                JudgeAnswer(
                    question_id=spec.id,
                    value=_abstain_of(spec),
                    confidence=0.0,
                    reasoning="the engine returned no answer for this question",
                )
            )

        return JudgeResponse(
            state_id=request.state_id,
            answers=answers,
            model_identity=self.identity,
            model_version=reply.model_version,
        )


def _schema_for(request: JudgeRequest) -> dict[str, Any]:
    """The answer schema, with the value constrained to the options offered.

    Built per request rather than reused, because the containment guarantee is
    only worth anything if it constrains *these* questions' options. The schema
    is the union across the batch; the per-question check is
    ``validate_response``, which is why both exist.
    """
    options: list[str] = []
    for spec in request.questions:
        for option in spec.options():
            if option.value not in options:
                options.append(option.value)
    schema = json.loads(json.dumps(ANSWER_SCHEMA_HEAD))
    item = schema["properties"]["answers"]["items"]
    item["properties"]["value"]["enum"] = options
    item["properties"]["question_id"]["enum"] = [spec.id for spec in request.questions]
    return schema


def _abstain_of(spec: Any) -> str:
    from .taxonomy import ABSTAIN

    values = {option.value for option in spec.options()}
    return ABSTAIN if ABSTAIN in values else "abstain"


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))
