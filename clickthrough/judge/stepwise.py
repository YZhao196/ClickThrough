"""Step-level judging. Design §6.1, §6.2, §6.3.

Indicative volume is N agents × M scenarios × tens of steps, per customer per
day, which is why this runs at step level behind a cheap typed-answer engine
rather than being handed to the long-context reviewer.

Two things are deliberately absent here, and their absence is the design:

- **No arithmetic.** Anything countable is computed in code and *stated* in the
  supplied text. The stall step is asked as a choice among enumerated
  candidates, so the engine selects a label instead of counting.
- **No severity.** The seam has no score primitive, so severity is composed in
  ``severity.py``. §6.3 rule 4.

Judgments produced here are calibrated per tenant and question family, and are
dropped from the surfaced set below the confidence floor — retained for
training, not shown as a finding (§7).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..analyzer import RunAnalysis
from ..calibration import CalibrationProfile, CalibrationStore, gate as _gate
from ..schema import Episode, FactKind, Judgment, JudgmentKind, Run, Scenario, Step
from .base import (
    FAMILY_CHOICE,
    FAMILY_NOUL,
    Judge,
    JudgeAnswer,
    JudgeRequest,
    JudgeResponse,
    QuestionKind,
    to_judgments,
    validate_response,
)
from .jev import (
    Q_FRICTION,
    Q_PLAUSIBLE,
    Q_REACHABLE,
    Q_STALL,
    friction_question,
    noul_question,
    stall_question,
)


@dataclass
class JudgeOutcome:
    judgments: list[Judgment] = field(default_factory=list)
    # Judgments below the confidence floor: kept for training, never surfaced.
    gated: list[Judgment] = field(default_factory=list)
    responses: list[JudgeResponse] = field(default_factory=list)
    n_questions: int = 0
    n_abstained: int = 0
    families: dict[str, int] = field(default_factory=dict)


def _plain_result(step: Step, next_screen_changed: bool) -> str:
    """A factual description of what happened. No counts, no arithmetic."""
    if step.hit_target_missed:
        return (
            "the action targeted a control that was not present on the screen as "
            "rendered to the model"
        )
    if step.error_message:
        return f"the action was rejected: {step.error_message}"
    if next_screen_changed:
        return "the model moved to a different screen"
    if step.dom_delta.is_empty:
        return "the action produced no change on the page"
    changed = []
    if step.dom_delta.added or step.dom_delta.removed:
        changed.append("elements appeared or disappeared")
    if step.dom_delta.changed:
        changed.append("an element changed state")
    if step.dom_delta.url_changed:
        changed.append("the address changed")
    return (
        "the action changed the page: " + ", ".join(changed) if changed
        else "the action changed the page"
    )


def step_state_text(
    scenario: Scenario,
    step: Step,
    rendered: str,
    analysis: RunAnalysis,
    next_screen_changed: bool,
) -> str:
    """The state handed to the judge for one step.

    Contains only what is needed to answer the questions: the goal, the screen
    as rendered, the action, and a factual description of the result. Any
    countable quantity is stated in words by our code rather than left for the
    engine to derive (§6.3 rule 3).
    """
    lines = [
        f"GOAL: {scenario.goal_text}",
        "",
        "SCREEN AS RENDERED TO THE MODEL:",
        rendered.strip() or "(the screen rendered no readable content)",
        "",
        f"ACTION: {step.action.kind.value}"
        + (f" on control {step.action.target_node_ref!r}" if step.action.target_node_ref else "")
        + (f" labelled {step.action.believed_label!r}" if step.action.believed_label else "")
        + (f" with text {step.action.text!r}" if step.action.text else ""),
        f"RESULT: {_plain_result(step, next_screen_changed)}",
    ]
    facts = analysis.facts_on_step(step.index)
    if facts:
        lines.append("")
        lines.append("OBSERVED FACTS AT THIS STEP (computed deterministically):")
        for fact in facts:
            lines.append(f"- {fact.detail}")
    return "\n".join(lines)


def run_state_text(
    scenario: Scenario, run: Run, analysis: RunAnalysis, states: dict[str, Any]
) -> str:
    """The state handed to the judge for the run-level stall question.

    Steps are enumerated with their index, so the answer is a selection among
    candidates rather than a count.
    """
    lines = [
        f"GOAL: {scenario.goal_text}",
        f"OUTCOME: {run.outcome.value}",
        "",
        "ENUMERATED STEPS:",
    ]
    no_progress = set(analysis.struggle_steps)
    for step in run.steps:
        screen = states.get(step.state_ref, {}).get("screen_id", "")
        description = f"{step.action.kind.value}"
        if step.action.believed_label:
            description += f" on {step.action.believed_label!r}"
        if step.error_message:
            description += f" rejected: {step.error_message}"
        elif step.dom_delta.is_empty:
            description += " produced no change on the page"
        if step.index in no_progress:
            description += " (no progress)"
        description += f" [on screen {screen or 'unknown'}]"
        lines.append(f"step_{step.index}: {description}")
    if not analysis.struggle_steps:
        lines.append("(no step is recorded as having made no progress)")
    return "\n".join(lines)


@dataclass
class StepwiseJudge:
    """Runs the judge over one run's steps and returns calibrated judgments."""

    judge: Judge
    calibration: CalibrationStore | None = None
    floor: float | None = None

    def judge_run(
        self,
        scenario: Scenario,
        run: Run,
        analysis: RunAnalysis,
        rendered_by_step: dict[int, str],
        states: dict[str, Any] | None = None,
        next_screens: dict[int, bool] | None = None,
    ) -> JudgeOutcome:
        states = states or {}
        next_screens = next_screens or {}
        outcome = JudgeOutcome()

        profiles = (
            self.calibration.load_all(scenario.tenant_id) if self.calibration else {}
        )

        for step in run.steps:
            rendered = rendered_by_step.get(step.index, "")
            state_text = step_state_text(
                scenario, step, rendered, analysis, next_screens.get(step.index, False)
            )
            questions = [
                noul_question(
                    Q_PLAUSIBLE,
                    "Is this action a plausible attempt at the stated goal given "
                    "this screen?",
                ),
                noul_question(
                    Q_REACHABLE,
                    "Is the goal still reachable from this state?",
                ),
            ]
            if _step_failed(step):
                questions.append(friction_question())

            request = JudgeRequest(
                state_id=f"{run.id}:step:{step.index}",
                state_text=state_text,
                questions=questions,
                step_index=step.index,
            )
            self._dispatch(
                request, outcome, profiles, _kinds_for(questions),
            )

        # The run-level stall question, in its own batch against its own state.
        if analysis.struggle_steps:
            request = JudgeRequest(
                state_id=f"{run.id}:run",
                state_text=run_state_text(scenario, run, analysis, states),
                questions=[stall_question(list(analysis.struggle_steps))],
                step_index=analysis.struggle_steps[0],
            )
            self._dispatch(request, outcome, profiles, {Q_STALL: JudgmentKind.STALL_STEP})

        return outcome

    def _dispatch(
        self,
        request: JudgeRequest,
        outcome: JudgeOutcome,
        profiles: dict[str, CalibrationProfile],
        kinds: dict[str, JudgmentKind],
    ) -> None:
        response = self.judge.answer(request)
        validate_response(request, response)
        outcome.responses.append(response)

        by_id = {q.id: q for q in request.questions}
        for answer in response.answers:
            spec = by_id[answer.question_id]
            family = spec.family
            outcome.n_questions += 1
            outcome.families[family] = outcome.families.get(family, 0) + 1
            if answer.value == "not_determinable_from_this_evidence":
                outcome.n_abstained += 1

            profile = profiles.get(family)
            calibrated = profile.apply(answer.confidence) if profile else answer.confidence
            answer.calibrated_confidence = calibrated
            answer.calibration_profile_id = profile.id if profile else None

        judgments = to_judgments(
            request,
            response,
            kind=kinds.get(request.questions[0].id, JudgmentKind.STEP_PLAUSIBILITY),
            step_index=request.step_index,
        )
        # Re-kind per question: a batch can mix question kinds.
        judgments = [
            Judgment(
                kind=kinds.get(j.question_id, j.kind),
                step_index=j.step_index,
                value=j.value,
                confidence=j.confidence,
                model_identity=j.model_identity,
                model_version=j.model_version,
                question_id=j.question_id,
                calibration_profile_id=j.calibration_profile_id,
                provenance=j.provenance,
                taxonomy_version=j.taxonomy_version,
                reasoning=j.reasoning,
            )
            for j in judgments
        ]
        for judgment in judgments:
            family = _family_of_question(judgment.question_id, request)
            profile = profiles.get(family)
            if _gate(judgment.confidence, family, profile):
                outcome.judgments.append(judgment)
            else:
                outcome.gated.append(judgment)


def _family_of_question(question_id: str, request: JudgeRequest) -> str:
    for spec in request.questions:
        if spec.id == question_id:
            return spec.family
    return FAMILY_NOUL


def _kinds_for(questions: list) -> dict[str, JudgmentKind]:
    kinds: dict[str, JudgmentKind] = {}
    for spec in questions:
        if spec.id == Q_PLAUSIBLE:
            kinds[spec.id] = JudgmentKind.STEP_PLAUSIBILITY
        elif spec.id == Q_REACHABLE:
            kinds[spec.id] = JudgmentKind.GOAL_REACHABLE
        elif spec.id == Q_FRICTION:
            kinds[spec.id] = JudgmentKind.FRICTION_TYPE
        elif spec.id == Q_STALL:
            kinds[spec.id] = JudgmentKind.STALL_STEP
    return kinds


def _step_failed(step: Step) -> bool:
    return bool(
        step.error_message
        or step.hit_target_missed
        or step.dom_delta.is_empty
        or step.action.kind.value == "abandon"
    )


def attach_to_episodes(
    episodes: list[Episode], judgments: list[Judgment]
) -> None:
    """Attach step-level judgments to the episodes that span them. §3.1.

    Episodes are the unit shared by the report, the ranked issue list, the
    playback markers, and the label stream. One dataset, multiple views.
    """
    for judgment in judgments:
        for episode in episodes:
            if episode.first_step <= judgment.step_index <= episode.last_step:
                episode.attach_judgment(judgment)
                break
