"""Jev: the cold-start judge engine. Design §6.

Jev answers only typed questions over supplied text. Its primitives map onto
the work as follows (§6.2):

- **Noul** — "Is this action a plausible attempt at the stated goal given this
  screen?"
- **Choice** — "Which of these describes why this step failed?" over the frozen
  friction taxonomy.
- **Noul** — "Is the goal still reachable from this state?"
- **Choice** — "At which enumerated step did the trajectory first stall?" The
  stall step is asked as a *choice among enumerated candidates*, never as a
  count, because Jev has documented unreliability at counting (§6.3 rule 3).

**On the confidence values.** This engine saturates at 1.0 on any rule it
matches, and returns a low value only when it abstains. That is deliberate
fidelity, not laziness: independent testing found 86% of answerable cases
returned at exactly 1.00 and 0 of 30 out-of-scope inputs flagged. An engine
that emitted well-spread confidences would misrepresent the thing the
calibration layer exists to fix (§7), and would make the calibration work look
unnecessary when it is not.

This engine is also a stand-in. The seam in ``base.py`` exists so a tenant with
enough labels can swap in a trained classifier; ``trained.py`` implements that
path so the seam is exercised rather than asserted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .base import (
    FAMILY_CHOICE,
    FAMILY_NOUL,
    JudgeAnswer,
    JudgeRequest,
    JudgeResponse,
    QuestionKind,
    QuestionSpec,
)
from .taxonomy import ABSTAIN, FRICTION_TAXONOMY_V1

IDENTITY = "jev"
VERSION = "1.0.0"
CALIBRATION_PROFILE = "jev-v1-default"

# Saturated confidence for a matched rule. See the module docstring.
MATCH_CONFIDENCE = 1.0
# A weak match: the text hints at an answer without stating it.
HINT_CONFIDENCE = 1.0
# An abstain is the engine declining, not the engine unsure.
ABSTAIN_CONFIDENCE = 0.5

# Question ids.
Q_PLAUSIBLE = "step.plausible_attempt"
Q_FRICTION = "step.friction_type"
Q_REACHABLE = "state.goal_reachable"
Q_STALL = "run.first_stall_step"


def noul_question(qid: str, prompt: str) -> QuestionSpec:
    return QuestionSpec(id=qid, kind=QuestionKind.NOUL, prompt=prompt, family=FAMILY_NOUL)


def friction_question() -> QuestionSpec:
    return QuestionSpec(
        id=Q_FRICTION,
        kind=QuestionKind.CHOICE,
        prompt="Which of these describes why this step failed?",
        family=FAMILY_CHOICE,
        taxonomy=FRICTION_TAXONOMY_V1,
    )


def stall_question(candidate_steps: list[int]) -> QuestionSpec:
    """The stall step, as a choice among enumerated candidates.

    The engine picks a label; it does not count. The candidate list is built
    deterministically in our code and handed over as options.
    """
    return QuestionSpec(
        id=Q_STALL,
        kind=QuestionKind.CHOICE,
        prompt=(
            "At which of these enumerated steps did the trajectory first fail to make "
            "progress?"
        ),
        family=FAMILY_CHOICE,
        enumerated=tuple(f"step_{i}" for i in candidate_steps),
    )


@dataclass
class JevJudge:
    """The cold-start engine. Answers typed questions over supplied text."""

    identity: str = IDENTITY
    version: str = VERSION

    def profile_id(self) -> str:
        return CALIBRATION_PROFILE

    def answer(self, request: JudgeRequest) -> JudgeResponse:
        answers: list[JudgeAnswer] = []
        for spec in request.questions:
            if spec.kind is QuestionKind.NOUL:
                answers.append(self._noul(spec, request.state_text))
            else:
                answers.append(self._choice(spec, request.state_text))
        return JudgeResponse(
            state_id=request.state_id,
            answers=answers,
            model_identity=self.identity,
            model_version=self.version,
        )

    # -- rule engines -----------------------------------------------------

    def _noul(self, spec: QuestionSpec, state: str) -> JudgeAnswer:
        text = state.lower()

        if spec.id == Q_PLAUSIBLE:
            if _has(text, "no effect on the page", "produced no change",
                    "no change to the page", "did nothing"):
                return JudgeAnswer(
                    spec.id, "no", MATCH_CONFIDENCE,
                    "The action is recorded as having changed nothing on the screen, "
                    "so it cannot be read as an attempt that landed.",
                )
            if _has(text, "not present on the screen", "no visible control",
                    "not visible on this screen"):
                return JudgeAnswer(
                    spec.id, "no", MATCH_CONFIDENCE,
                    "The action targets something the screen did not present.",
                )
            if _has(text, "error", "failed", "rejected"):
                return JudgeAnswer(
                    spec.id, "no", MATCH_CONFIDENCE,
                    "The step is recorded as having failed.",
                )
            if _has(text, "goal", "screen"):
                return JudgeAnswer(
                    spec.id, "yes", MATCH_CONFIDENCE,
                    "The action names a control on the rendered screen, and the "
                    "screen is the one the goal requires. That reads as a plausible "
                    "attempt.",
                )
            return JudgeAnswer(
                spec.id, ABSTAIN, ABSTAIN_CONFIDENCE,
                "The supplied state does not describe the screen well enough to judge.",
            )

        if spec.id == Q_REACHABLE:
            if _has(text, "no route exists", "no route to the goal",
                    "unreachable", "no path"):
                return JudgeAnswer(
                    spec.id, "no", MATCH_CONFIDENCE,
                    "The state states that no route to the goal exists.",
                )
            if _has(text, "error screen", "dead end", "no way forward",
                    "cannot proceed", "no route back"):
                return JudgeAnswer(
                    spec.id, "no", MATCH_CONFIDENCE,
                    "The state describes a screen with no forward route.",
                )
            if _has(text, "goal reached", "success screen"):
                return JudgeAnswer(
                    spec.id, "yes", MATCH_CONFIDENCE, "The goal has been reached."
                )
            return JudgeAnswer(
                spec.id, "yes", MATCH_CONFIDENCE,
                "Nothing in the state indicates the goal has become unreachable.",
            )

        return JudgeAnswer(
            spec.id, ABSTAIN, ABSTAIN_CONFIDENCE, "Unknown question id."
        )

    def _choice(self, spec: QuestionSpec, state: str) -> JudgeAnswer:
        text = state.lower()
        allowed = {o.value for o in spec.options()}

        if spec.id == Q_STALL:
            candidates = _stall_candidates(text)
            if not candidates:
                return JudgeAnswer(
                    spec.id, ABSTAIN, ABSTAIN_CONFIDENCE,
                    "No step in the supplied state is recorded as having stalled.",
                )
            return JudgeAnswer(
                spec.id, candidates[0], MATCH_CONFIDENCE,
                f"The earliest enumerated step recorded as making no progress is "
                f"{candidates[0]}.",
            )

        if spec.id == Q_FRICTION:
            # Ordered strongest signal first. The taxonomy is matched by the
            # wording of the supplied state, not by any external knowledge.
            rules = [
                ("occluded_control",
                 ("covered by an overlay", "obscured", "behind an overlay",
                  "overlay covers", "modal covers")),
                ("unlabelled_control",
                 ("no label", "unlabelled", "unnamed", "no accessible name",
                  "no name")),
                ("mislabelled_control",
                 ("label disagrees", "routes to", "different from its effect",
                  "does not do what it says", "mislabelled")),
                ("disabled_control",
                 ("disabled", "not available", "greyed out")),
                ("could_not_find_control",
                 ("could not find", "not on the screen", "not present on the screen",
                  "below the fold", "only rendered on hover", "not visible")),
                ("unclear_label",
                 ("ambiguous", "unclear", "does not indicate", "vague")),
                ("unexpected_navigation",
                 ("went somewhere", "unexpected navigation", "not the intended")),
                ("slow_response",
                 ("did not respond", "timed out", "took too long")),
                ("agent_error",
                 ("no effect on the page", "produced no change", "repeated",
                  "backtrack")),
            ]
            for value, markers in rules:
                if value not in allowed:
                    continue
                if _has(text, *markers):
                    return JudgeAnswer(
                        spec.id, value, MATCH_CONFIDENCE,
                        f"The state describes {markers[0]!r}, which matches the "
                        f"option {value!r}.",
                    )
            return JudgeAnswer(
                spec.id, ABSTAIN, ABSTAIN_CONFIDENCE,
                "None of the option wordings match anything in the supplied state.",
            )

        return JudgeAnswer(spec.id, ABSTAIN, ABSTAIN_CONFIDENCE, "Unknown question id.")


def _has(text: str, *markers: str) -> bool:
    return any(m in text for m in markers)


def _stall_candidates(text: str) -> list[str]:
    """Enumerated steps the state records as stalled, in order."""
    out: list[str] = []
    for match in re.finditer(r"step_(\d+)\s*:\s*([^\n;]*)", text):
        index, description = match.group(1), match.group(2).lower()
        if any(
            marker in description
            for marker in ("no progress", "no change", "did nothing", "stalled",
                           "no effect")
        ):
            out.append(f"step_{index}")
    return out
