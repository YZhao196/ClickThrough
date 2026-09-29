"""The judge layer's seam and its mandatory rules. Design §6.

The rules in §6.3 are described as following directly from independent
measurement and as *not tuning knobs*. They are therefore enforced by
validators at construction time rather than documented and hoped for: a
question spec that breaks one of them cannot be built, so it cannot reach an
engine, and a test can assert that by trying.

Rule 4 — no single score for severity — is enforced structurally: the seam
exposes no score or severity primitive at all, so there is nothing to call.
Severity is composed in our code (§8.2).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Protocol, Sequence, runtime_checkable

from ..schema import Judgment, JudgmentKind, Provenance
from .taxonomy import ABSTAIN, FrozenTaxonomy, assert_abstain_present

# Question families. Calibration is tracked per family (§7), because errors ran
# in opposite directions by question type in independent measurement.
FAMILY_NOUL = "noul"
FAMILY_CHOICE = "choice"


class QuestionKind(str, Enum):
    """Jev's two answerable primitives. §6.2.

    There is deliberately no third kind for scores, ratings, or comparisons.
    """

    NOUL = "noul"      # yes / no
    CHOICE = "choice"  # one of a frozen option set


# Phrases that indicate a compound question. Compound questions drove accuracy
# to 16.7%, below the 25% random floor (§6.3 rule 1), so "and" asking for two
# things at once is refused.
_COMPOUND_MARKERS = (
    " and also ",
    " as well as ",
    " how many ",
    " how much ",
)

# Phrases that indicate arithmetic, counting, dates, or threshold comparison,
# all of which Jev has documented unreliability at (§6.3 rule 3).
_FORBIDDEN_MARKERS = (
    "how many",
    "how much",
    "count",
    "percentage",
    "percent",
    "average",
    "mean of",
    "sum of",
    "total number",
    "ratio",
    "after how long",
    "elapsed",
    "duration in",
    "earlier than",
    "later than",
    "before ",
    "after the deadline",
    "greater",
    "less than",
    "exceed",
    "at least",
    "at most",
    "more than",
    "fewer than",
    "compare",
    # A threshold comparison almost always names its threshold, and these are
    # the words it names it with. Cheaper to refuse a few borderline prompts
    # than to let one through: the engine's unreliability here is documented,
    # not suspected.
    "median",
    "percentile",
    "threshold",
    "above the",
    "below the",
)


@dataclass(frozen=True)
class QuestionSpec:
    """One atomic question. One question, one thing. §6.3 rule 1."""

    id: str
    kind: QuestionKind
    prompt: str
    family: str
    taxonomy: FrozenTaxonomy | None = None
    # For an enumerated Choice, the candidates in order. Indexing is how the
    # stall-step question is asked without asking the engine to count (§6.2).
    enumerated: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        text = self.prompt.lower()

        for marker in _COMPOUND_MARKERS:
            if marker in text:
                raise ValueError(
                    f"question {self.id!r} looks compound ({marker!r}). Compound "
                    "questions scored 16.7%, below the 25% random floor "
                    "(design §6.3 rule 1)."
                )
        for marker in _FORBIDDEN_MARKERS:
            if marker in text:
                raise ValueError(
                    f"question {self.id!r} asks for arithmetic, counting, dates, or a "
                    f"threshold comparison ({marker!r}). Those are deterministic checks "
                    "in code, never judge questions (design §6.3 rule 3)."
                )

        if self.kind is QuestionKind.NOUL:
            if self.taxonomy or self.enumerated:
                raise ValueError(f"noul question {self.id!r} must not carry options")
        if self.kind is QuestionKind.CHOICE:
            if not (self.taxonomy or self.enumerated):
                raise ValueError(f"choice question {self.id!r} needs options")
            if len(self.options()) > 255:
                raise ValueError(
                    f"choice question {self.id!r} has {len(self.options())} options; "
                    "255 is the ceiling the design treats as comfortable"
                )
        # Every question kind, both of them, carries an abstain option.
        assert_abstain_present(self.options(), self.id)

    def options(self):
        """The complete answer set. Abstain is always a member (§6.3 rule 2)."""
        from .taxonomy import Option

        if self.kind is QuestionKind.NOUL:
            return (
                Option("yes", "Yes."),
                Option("no", "No."),
                Option(ABSTAIN, "The evidence does not determine which."),
            )
        if self.taxonomy is not None:
            return self.taxonomy.options
        return tuple(
            Option(value=v, description=v) for v in self.enumerated
        ) + (Option(ABSTAIN, "The evidence does not determine which."),)

    def render(self) -> str:
        if self.kind is QuestionKind.NOUL:
            return f"{self.prompt}\nAnswer with exactly one of: yes, no, {ABSTAIN}."
        return f"{self.prompt}\nAnswer with exactly one of:\n{self._render_options()}"

    def _render_options(self) -> str:
        return "\n".join(f"- {o.value}: {o.description}" for o in self.options())

    def version(self) -> str | None:
        return self.taxonomy.version if self.taxonomy else None


@dataclass
class JudgeRequest:
    """All questions for one step, dispatched in a single request. §6.3 rule 6.

    Questions in one request must not depend on each other's answers: they share
    one state and each is answered independently.
    """

    state_id: str
    state_text: str
    questions: list[QuestionSpec] = field(default_factory=list)
    step_index: int = 0

    def __post_init__(self) -> None:
        # Atomic batching: one request, one state, many independent questions.
        ids = [q.id for q in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate question ids in one batch")
        if len(self.questions) > 8:
            raise ValueError(
                "more than 8 questions against one state is not a batch, it is a "
                "pipeline; keep questions for one step in one small request"
            )


@dataclass
class JudgeAnswer:
    question_id: str
    value: str
    confidence: float
    reasoning: str = ""
    # Set by the calibration layer, never by the engine. §7.
    calibrated_confidence: float | None = None
    calibration_profile_id: str | None = None


@dataclass
class JudgeResponse:
    state_id: str
    answers: list[JudgeAnswer] = field(default_factory=list)
    model_identity: str = ""
    model_version: str = ""


@runtime_checkable
class Judge(Protocol):
    """The swappable judge. §6.4.

    Jev is the cold-start engine, not the destination. Independent evidence
    indicates that once a tenant has on the order of 1,000 labelled decisions a
    small trained classifier is hard to beat on both accuracy and cost, so the
    interface exposes question spec, state, model identity, calibration profile,
    and provenance, with no engine-specific concepts leaking upward.
    """

    identity: str
    version: str

    def answer(self, request: JudgeRequest) -> JudgeResponse:
        """Answer every question in the batch against the one supplied state."""

    def profile_id(self) -> str:
        """Identifier of the calibration profile this engine needs."""


def validate_response(request: JudgeRequest, response: JudgeResponse) -> None:
    """A response must answer exactly the questions asked, from their options.

    A well-typed wrong decision produces no error at all (§13.2), so the typing
    is checked here rather than trusted.
    """
    asked = {q.id: q for q in request.questions}
    answered = {a.question_id for a in response.answers}
    if answered != set(asked):
        missing = set(asked) - answered
        extra = answered - set(asked)
        raise ValueError(f"response mismatch; missing={sorted(missing)} extra={sorted(extra)}")
    for answer in response.answers:
        spec = asked[answer.question_id]
        allowed = {o.value for o in spec.options()}
        if answer.value not in allowed:
            raise ValueError(
                f"answer {answer.value!r} is not an option of {spec.id!r}. The "
                "containment guarantee means it cannot return an answer outside the "
                "provided options — not that the answer is true."
            )
        if not 0.0 <= answer.confidence <= 1.0:
            raise ValueError(f"confidence out of range on {spec.id!r}")


def to_judgments(
    request: JudgeRequest,
    response: JudgeResponse,
    kind: JudgmentKind,
    step_index: int,
    use_calibrated: bool = True,
) -> list[Judgment]:
    """Convert answers into the schema's Judgment type, carrying provenance."""
    out: list[Judgment] = []
    by_id = {q.id: q for q in request.questions}
    for answer in response.answers:
        spec = by_id[answer.question_id]
        confidence = answer.confidence
        if use_calibrated and answer.calibrated_confidence is not None:
            confidence = answer.calibrated_confidence
        out.append(
            Judgment(
                kind=kind,
                step_index=step_index,
                value=answer.value,
                confidence=confidence,
                model_identity=response.model_identity,
                model_version=response.model_version,
                question_id=answer.question_id,
                calibration_profile_id=answer.calibration_profile_id,
                provenance=Provenance.JUDGE,
                taxonomy_version=spec.version(),
                reasoning=answer.reasoning,
            )
        )
    return out


def family_of(spec: QuestionSpec) -> str:
    return spec.family


def families(specs: Iterable[QuestionSpec]) -> set[str]:
    return {s.family for s in specs}


def summarise(request: JudgeRequest, response: JudgeResponse) -> dict[str, Any]:
    return {
        "state_id": request.state_id,
        "n_questions": len(request.questions),
        "model": f"{response.model_identity}@{response.model_version}",
        "answers": [
            {"question": a.question_id, "value": a.value, "confidence": a.confidence}
            for a in response.answers
        ],
    }
