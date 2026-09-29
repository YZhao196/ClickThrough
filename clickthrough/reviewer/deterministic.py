"""The rules-based reviewer: the correctness key, computed.

Everything here is derived from the three fixed inputs of §4.2 — retrieved
source, the route table, and the rendered evidence for the screens the agent
actually faced. No language model is involved, which means this reviewer cannot
hallucinate a route, and every finding it emits is checkable against the code
in front of the reader.

That is not a limitation to apologise for. The two headline findings in this
system — *this route forward was not on the screen* and *this control's label
disagrees with where it goes* — are decidable from source plus render. An LLM
reviewer adds attributability reasoning on top (see ``llm.py``); it does not
get to originate the observations.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..apps.base import App, Node, visible_on_first_render
from ..analyzer import RunAnalysis
from ..consensus import screen_sequence
from ..schema import (
    ActionKind,
    Attributability,
    Fact,
    FactKind,
    Finding,
    FindingStatus,
    Judgment,
    JudgmentKind,
    Provenance,
    Run,
    Scenario,
    UnnecessaryClass,
    stable_id,
)
from ..severity import compose
from .base import ReviewInput, ReviewResult

REVIEWER_IDENTITY = "rules-reviewer"
REVIEWER_VERSION = "1.0.0"
# Rules-derived opinions are not calibrated, so they are stated at a
# conservative fixed confidence rather than an invented precise one.
RULE_CONFIDENCE = 0.7

UNNECESSARY_CLICK = "unnecessary_click"
UNNECESSARY_SCREEN = "unnecessary_screen"
UNDISCOVERABLE_ROUTE = "undiscoverable_route_forward"
UNNAMED_CONTROL = "unnamed_control"
MISLABELLED_CONTROL = "mislabelled_control"
UNREACHABLE_GOAL = "unreachable_goal"
COMPREHENSION_FAILURE = "comprehension_failure"

# Actions that count as a click for the unnecessary-click metric.
CLICK_ACTIONS = (ActionKind.CLICK, ActionKind.SUBMIT, ActionKind.NAVIGATE)


class DeterministicReviewer:
    """The correctness key, computed from source plus rendered evidence."""

    identity = REVIEWER_IDENTITY
    version = REVIEWER_VERSION

    def __init__(self, confidence_floor: float = 0.0) -> None:
        self.confidence_floor = confidence_floor

    def review(self, ri: ReviewInput) -> ReviewResult:
        app = ri.app
        run = ri.run
        analysis = ri.analysis
        scenario = ri.scenario

        necessary = ri.necessary_route
        states = _states_from_evidence(ri)
        traversed = screen_sequence(run, states)

        result = ReviewResult(
            run_id=run.id,
            necessary_route=necessary,
            necessary_actions=app.necessary_actions(),
            traversed_route=traversed,
            divergence_step=analysis.divergence_step,
            model_identity=self.identity,
            model_version=self.version,
        )

        if run.failure_class and run.failure_class.value == "infra":
            result.notes.append(
                "infrastructure failure: not reviewed, and excluded from app metrics"
            )
            return result

        if not _route_reaches_goal(app, necessary):
            result.findings.append(
                self._unreachable_goal(ri, necessary)
            )
            result.citations.extend([app.success_screen, app.start_screen])

        # -- source-plus-render findings ----------------------------------

        result.findings.extend(self._undiscoverable_route(ri, necessary))
        result.findings.extend(self._unnamed_route_controls(ri, necessary))

        # -- trajectory findings ------------------------------------------

        unnecessary_clicks = self._unnecessary_clicks(ri, necessary, states)
        result.findings.extend(unnecessary_clicks)

        unnecessary_screens = self._unnecessary_screens(ri, necessary, traversed)
        result.findings.extend(unnecessary_screens)

        comprehension = self._comprehension_failures(ri, states, necessary)
        result.findings.extend(comprehension)

        for f in result.findings:
            if f.code_ref:
                result.citations.append(f.code_ref)
            result.citations.extend(
                f.evidence.get("citations", [])
            )
        return result

    # -- source-plus-render ------------------------------------------------

    def _undiscoverable_route(self, ri: ReviewInput, necessary: list[str]) -> list[Finding]:
        """Controls the route needs but the screen never showed.

        This is the §4.2 finding and the reason rendered evidence is mandatory.
        The route table says a path exists and is minimal; the render says a
        competent agent standing on that screen cannot see it.
        """
        out: list[Finding] = []
        app = ri.app
        for screen_id, node in app.route_controls(necessary):
            screen = app.screens[screen_id]
            if visible_on_first_render(node, screen):
                continue
            reason, detail = _why_hidden(node, screen)
            facts = [
                Fact(
                    kind=FactKind.OFF_PATH_STEP,
                    step_index=0,
                    detail=(
                        f"the only route forward on {screen.title} is {reason}"
                    ),
                    data={
                        "screen": screen_id,
                        "node": node.ref,
                        "node_y": node.y,
                        "viewport": screen.viewport,
                        "occluded_by": node.occluded_by,
                        "requires_hover": node.requires_hover,
                    },
                )
            ]
            judgments = [
                _opinion(
                    JudgmentKind.FRICTION_TYPE,
                    _friction_value(reason),
                    step_index=0,
                    reasoning=(
                        f"{detail} The route to the goal runs through this control, "
                        "and nothing above the fold signposts it."
                    ),
                    question_id="friction_type.route_forward_hidden",
                ),
                _opinion(
                    JudgmentKind.ATTRIBUTABILITY,
                    Attributability.APP_COMMUNICATED_POORLY.value,
                    step_index=0,
                    reasoning=(
                        "A path exists in routing and was absent from the rendered "
                        "screen. Attribution is to the interface, not the agent: the "
                        "agent can only act on what it is shown."
                    ),
                    question_id="attributability.route_forward_hidden",
                ),
            ]
            sev = compose(
                facts, judgments, self.confidence_floor, kind=UNDISCOVERABLE_ROUTE
            )
            out.append(
                Finding(
                    id=stable_id(ri.run.id, UNDISCOVERABLE_ROUTE, screen_id, node.ref),
                    tenant_id=ri.scenario.tenant_id,
                    kind=UNDISCOVERABLE_ROUTE,
                    screen_ref=screen_id,
                    summary=(
                        f"{screen.title}: the route to the goal goes through "
                        f"{_describe(node)}, which is {reason}. {detail}"
                    ),
                    severity=sev.value,
                    severity_breakdown=sev.breakdown,
                    code_ref=(
                        ri.source_citation(screen_id, node.ref)
                        or f"{screen_id}:{node.ref}"
                    ),
                    evidence={
                        "node_ref": node.ref,
                        "node_label": node.label,
                        "node_role": node.role,
                        "node_y": node.y,
                        "viewport": screen.viewport,
                        "occluded_by": node.occluded_by,
                        "requires_hover": node.requires_hover,
                        "route_step": f"{screen_id} -> "
                        f"{app.forward_node(screen_id, _next_after(necessary, screen_id))}",
                        "citations": [screen_id, node.ref],
                        "rendered_evidence": _render_note(ri, screen_id),
                    },
                    facts=facts,
                    judgments=judgments,
                    unnecessary_class=UnnecessaryClass.UNEXPLAINED,
                    attributability=Attributability.APP_COMMUNICATED_POORLY,
                    attributability_confidence=RULE_CONFIDENCE,
                    status=FindingStatus.OPEN,
                    support=1,
                )
            )
        return out

    def _unnamed_route_controls(
        self, ri: ReviewInput, necessary: list[str]
    ) -> list[Finding]:
        """Controls the route needs that are on screen but carry no name.

        A distinct failure from the buried control: this one *is* rendered, and
        the rendered thing has no accessible name, so nothing on the screen
        indicates what it does. §9's known false-positive mode applies here and
        is stated in the finding rather than hidden: inference failure is
        ambiguous between "the affordance is not signposted" and "the model
        lacks the convention". A probe that does not know a bare glyph can be a
        control fails on a screen a person would navigate fine.
        """
        out: list[Finding] = []
        app = ri.app
        for screen_id, node in app.route_controls(necessary):
            screen = app.screens[screen_id]
            if node.label or node.aria_label:
                continue
            if not visible_on_first_render(node, screen):
                continue  # already reported as undiscoverable
            facts = [
                Fact(
                    kind=FactKind.OFF_PATH_STEP,
                    step_index=0,
                    detail=(
                        f"the route forward on {screen.title} is a control with no "
                        "accessible name"
                    ),
                    data={
                        "screen": screen_id,
                        "node": node.ref,
                        "role": node.role,
                        "aria_label": node.aria_label,
                    },
                )
            ]
            judgments = [
                _opinion(
                    JudgmentKind.FRICTION_TYPE,
                    "unlabelled_control",
                    step_index=0,
                    reasoning=(
                        f"{node.ref} routes to the goal and has no label and no "
                        "accessible name, so the rendered screen does not say what it "
                        "does. Caveat: a sighted reader may know the convention a bare "
                        "glyph implies, in which case this is a false positive, and "
                        "reviewer confirmation is what distinguishes the two."
                    ),
                    question_id="friction_type.route_forward_unnamed",
                ),
                _opinion(
                    JudgmentKind.ATTRIBUTABILITY,
                    Attributability.APP_COMMUNICATED_POORLY.value,
                    step_index=0,
                    reasoning=(
                        "The control is on screen and nameless. A sighted reader gets "
                        "a glyph; a comprehension probe gets nothing at all."
                    ),
                    question_id="attributability.route_forward_unnamed",
                ),
            ]
            sev = compose(facts, judgments, self.confidence_floor, kind=UNNAMED_CONTROL)
            out.append(
                Finding(
                    id=stable_id(ri.run.id, UNNAMED_CONTROL, screen_id, node.ref),
                    tenant_id=ri.scenario.tenant_id,
                    kind=UNNAMED_CONTROL,
                    screen_ref=screen_id,
                    summary=(
                        f"{screen.title}: the route to the goal goes through "
                        f"{_describe(node)}, which has no label and no accessible name."
                    ),
                    severity=sev.value,
                    severity_breakdown=sev.breakdown,
                    code_ref=(
                        ri.source_citation(screen_id, node.ref)
                        or f"{screen_id}:{node.ref}"
                    ),
                    evidence={
                        "node_ref": node.ref,
                        "role": node.role,
                        "aria_label": node.aria_label,
                        "rendered_evidence": _render_note(ri, screen_id),
                        "citations": [screen_id, node.ref],
                    },
                    facts=facts,
                    judgments=judgments,
                    unnecessary_class=UnnecessaryClass.UNEXPLAINED,
                    attributability=Attributability.APP_COMMUNICATED_POORLY,
                    attributability_confidence=RULE_CONFIDENCE,
                    status=FindingStatus.OPEN,
                )
            )
        return out

    def _unreachable_goal(self, ri: ReviewInput, necessary: list[str]) -> Finding:
        """Source and routing offer no route to the declared success condition."""
        app = ri.app
        facts = [
            Fact(
                kind=FactKind.ERROR_UNRECOVERED,
                step_index=0,
                detail=(
                    f"no route exists from {app.start_screen!r} to "
                    f"{app.success_screen!r}"
                ),
                data={
                    "start": app.start_screen,
                    "success": app.success_screen,
                    "reachable": sorted(
                        _reachable(app, app.start_screen)
                    ),
                },
            )
        ]
        judgments = [
            _opinion(
                JudgmentKind.GOAL_REACHABLE,
                "no",
                step_index=0,
                reasoning=(
                    "The declared success screen is not reachable from the start "
                    "screen through any enabled control. The goal as specified cannot "
                    "be completed."
                ),
                question_id="goal_reachable.from_start",
            )
        ]
        sev = compose(facts, judgments, self.confidence_floor, kind=UNREACHABLE_GOAL)
        return Finding(
            id=stable_id(ri.run.id, UNREACHABLE_GOAL, app.success_screen),
            tenant_id=ri.scenario.tenant_id,
            kind=UNREACHABLE_GOAL,
            screen_ref=app.start_screen,
            summary=(
                f"The goal is unreachable: routing offers no path from "
                f"{app.screens[app.start_screen].title} to "
                f"{app.screens[app.success_screen].title}."
            ),
            severity=sev.value,
            severity_breakdown=sev.breakdown,
            code_ref=app.start_screen,
            evidence={
                "citations": [app.start_screen, app.success_screen],
                "reachable_screens": sorted(_reachable(app, app.start_screen)),
            },
            facts=facts,
            judgments=judgments,
            unnecessary_class=UnnecessaryClass.UNEXPLAINED,
            attributability=Attributability.APP_COMMUNICATED_POORLY,
            attributability_confidence=0.85,
        )

    # -- trajectory -------------------------------------------------------

    def _unnecessary_clicks(
        self, ri: ReviewInput, necessary: list[str], states: dict[str, Any]
    ) -> list[Finding]:
        """Clicks beyond the minimal path the source and routing permit."""
        app = ri.app
        run = ri.run
        allowed_nodes = {n.ref for _, n in app.route_controls(necessary)}
        # Dismissing an overlay that covers the route forward is a necessary
        # step, not an unnecessary click. Without this, the product reports the
        # one action the agent had to take as its first defect.
        allowed_nodes |= _unblocking_refs(app, necessary)
        allowed_inputs = _required_interaction_refs(app, necessary)
        route_screens = set(necessary)

        out: list[Finding] = []
        for step in run.steps:
            if step.action.kind not in CLICK_ACTIONS:
                continue
            ref = step.action.target_node_ref
            if not ref or ref in allowed_nodes or ref in allowed_inputs:
                continue

            screen_id = states.get(step.state_ref, {}).get("screen_id", "")
            if screen_id not in route_screens:
                # Already accounted for as an unnecessary screen; do not
                # double-count the click that took the agent there.
                continue

            node = app.screens[screen_id].node(ref) if screen_id in app.screens else None
            reason, intent, friction = _classify_click(ri, screen_id, node, step, necessary)
            # A control whose label answers the goal and whose destination does
            # not is a cause, and is reported as one. Everything else that went
            # nowhere is an unnecessary click, which is a smaller claim.
            finding_kind = (
                MISLABELLED_CONTROL if friction == "mislabelled_control"
                else UNNECESSARY_CLICK
            )
            facts = [
                Fact(
                    kind=FactKind.OFF_PATH_STEP,
                    step_index=step.index,
                    detail=(
                        f"{_describe(node) if node else ref} is not on the minimal "
                        f"route from this screen"
                    ),
                    data={
                        "screen": screen_id,
                        "node_ref": ref,
                        "label": step.action.believed_label,
                        "necessary_here": _necessary_control_label(app, screen_id, necessary),
                    },
                )
            ]
            judgments: list[Judgment] = []
            if intent is not None:
                judgments.append(
                    _opinion(
                        JudgmentKind.ATTRIBUTABILITY,
                        intent.value,
                        step_index=step.index,
                        reasoning=reason,
                        question_id="attributability.unnecessary_click",
                    )
                )
            if friction is not None:
                judgments.append(
                    _opinion(
                        JudgmentKind.FRICTION_TYPE,
                        friction,
                        step_index=step.index,
                        reasoning=reason,
                        question_id="friction_type.off_route_click",
                    )
                )
            sev = compose(facts, judgments, self.confidence_floor, kind=finding_kind)
            out.append(
                Finding(
                    id=stable_id(run.id, finding_kind, str(step.index), ref),
                    tenant_id=ri.scenario.tenant_id,
                    kind=finding_kind,
                    screen_ref=screen_id,
                    summary=(
                        f"Step {step.index}: clicked "
                        f"{_describe(node) if node else ref} on "
                        f"{app.screens[screen_id].title if screen_id in app.screens else screen_id}"
                        f", which does not advance the goal. {reason}"
                    ),
                    severity=sev.value,
                    severity_breakdown=sev.breakdown,
                    code_ref=(
                        (ri.source_citation(screen_id, ref) or f"{screen_id}:{ref}")
                        if node
                        else screen_id
                    ),
                    evidence={
                        "step_index": step.index,
                        "timestamp": round(step.timestamp, 3),
                        "node_ref": ref,
                        "believed_label": step.action.believed_label,
                        "dom_delta": step.dom_delta.to_dict(),
                        "code_reference": _node_source(node),
                        "rendered_evidence": _step_evidence(ri, step.index),
                        "citations": [screen_id] + ([ref] if node else []),
                    },
                    facts=facts,
                    judgments=judgments,
                    unnecessary_class=_intent_class(ri, screen_id),
                    attributability=intent or Attributability.INDETERMINATE,
                    attributability_confidence=RULE_CONFIDENCE if intent else 0.0,
                    status=FindingStatus.OPEN,
                )
            )
        return out

    def _unnecessary_screens(
        self, ri: ReviewInput, necessary: list[str], traversed: list[str]
    ) -> list[Finding]:
        """Screens visited that the goal did not require. §4.3 intent check."""
        app = ri.app
        out: list[Finding] = []
        if not necessary:
            return out
        route_set = set(necessary)
        for screen_id in traversed:
            if screen_id in route_set:
                continue
            sanctioned = ri.scenario.is_sanctioned(screen_id)
            klass = (
                UnnecessaryClass.INTENTIONAL_BUT_COSTLY
                if sanctioned
                else UnnecessaryClass.UNEXPLAINED
            )
            severity_damp = 0.45 if sanctioned else 1.0
            facts = [
                Fact(
                    kind=FactKind.OFF_PATH_STEP,
                    step_index=0,
                    detail=(
                        f"{app.screens[screen_id].title if screen_id in app.screens else screen_id} "
                        "is not on the minimal route"
                    ),
                    data={"screen": screen_id, "sanctioned": bool(sanctioned)},
                )
            ]
            judgments: list[Judgment] = []
            if sanctioned:
                judgments.append(
                    _opinion(
                        JudgmentKind.ATTRIBUTABILITY,
                        Attributability.APP_COMMUNICATED_POORLY.value,
                        step_index=0,
                        reasoning=(
                            f"Declared intent: {sanctioned.description} Classified as "
                            "intentional-but-costly rather than a defect, so a "
                            "deliberate safeguard is not reported as a bug (§4.3). It "
                            "is still surfaced because it costs a step."
                        ),
                        question_id="attributability.sanctioned_friction",
                    )
                )
            sev = compose(facts, judgments, self.confidence_floor, kind=UNNECESSARY_SCREEN)
            out.append(
                Finding(
                    id=stable_id(ri.run.id, UNNECESSARY_SCREEN, screen_id),
                    tenant_id=ri.scenario.tenant_id,
                    kind=UNNECESSARY_SCREEN,
                    screen_ref=screen_id,
                    summary=(
                        f"Visited "
                        f"{app.screens[screen_id].title if screen_id in app.screens else screen_id}"
                        + (
                            f", which is sanctioned friction: {sanctioned.description}"
                            if sanctioned
                            else ", which the goal did not require."
                        )
                    ),
                    severity=sev.value * severity_damp,
                    severity_breakdown={**sev.breakdown, "intent_damp": severity_damp},
                    code_ref=screen_id,
                    evidence={
                        "screen": screen_id,
                        "sanctioned": bool(sanctioned),
                        "sanction_text": sanctioned.description if sanctioned else None,
                        "rendered_evidence": _render_note(ri, screen_id),
                        "citations": [screen_id],
                    },
                    facts=facts,
                    judgments=judgments,
                    unnecessary_class=klass,
                    attributability=(
                        Attributability.APP_COMMUNICATED_POORLY
                        if sanctioned
                        else Attributability.INDETERMINATE
                    ),
                    attributability_confidence=RULE_CONFIDENCE if sanctioned else 0.0,
                    status=FindingStatus.OPEN,
                )
            )
        return out

    def _comprehension_failures(
        self, ri: ReviewInput, states: dict[str, Any], necessary: list[str]
    ) -> list[Finding]:
        """Per-screen comprehension failure: acted, and made no progress.

        This is the deterministic proxy for §3's per-step question. It is a
        proxy and is labelled as one: the real question needs a model's
        inference, and §1.2 forbids claiming more than the observation.
        """
        app = ri.app
        analysis = ri.analysis
        by_screen: dict[str, list[int]] = {}
        for idx, flag in enumerate(analysis.no_progress):
            if not flag:
                continue
            step = ri.run.steps[idx]
            screen_id = states.get(step.state_ref, {}).get("screen_id", "")
            if not screen_id:
                continue
            by_screen.setdefault(screen_id, []).append(idx)

        out: list[Finding] = []
        necessary_set = set(necessary)
        for screen_id, indices in sorted(by_screen.items()):
            if screen_id not in necessary_set:
                continue  # already reported as an unnecessary screen
            screen = app.screens.get(screen_id)
            if screen is None:
                continue
            facts = [
                f
                for f in analysis.facts
                if f.step_index in indices and f.kind in (FactKind.DEAD_END,
                                                          FactKind.REPEATED_ACTION,
                                                          FactKind.REVERSAL,
                                                          FactKind.STATE_REENTRY)
            ]
            if not facts:
                continue
            # The detail is deliberately stable across runs. A per-run count in
            # the text would survive cross-run deduplication as a near-duplicate
            # fact differing only by a number, so the count travels in ``data``
            # and the text stays fixed.
            facts = facts + [
                Fact(
                    kind=FactKind.OFF_PATH_STEP,
                    step_index=indices[0],
                    detail=(
                        f"steps on {screen.title} produced no progress: the agent acted "
                        "on what it was shown and the action went nowhere"
                    ),
                    data={"screen": screen_id, "steps": indices, "count": len(indices)},
                )
            ]
            judgments = [
                _opinion(
                    JudgmentKind.STEP_PLAUSIBILITY,
                    "no",
                    step_index=indices[0],
                    reasoning=(
                        "The run acted on this screen at least once without any state "
                        "change. Either the control was inert, or the screen did not "
                        "communicate which control was productive."
                    ),
                    question_id="step_plausibility.no_progress",
                )
            ]
            sev = compose(facts, judgments, self.confidence_floor, kind=COMPREHENSION_FAILURE)
            out.append(
                Finding(
                    id=stable_id(ri.run.id, COMPREHENSION_FAILURE, screen_id),
                    tenant_id=ri.scenario.tenant_id,
                    kind=COMPREHENSION_FAILURE,
                    screen_ref=screen_id,
                    summary=(
                        f"{screen.title}: {len(indices)} step(s) produced no progress "
                        f"({_kinds(facts)})."
                    ),
                    severity=sev.value,
                    severity_breakdown=sev.breakdown,
                    code_ref=screen_id,
                    evidence={
                        "steps": indices,
                        "facts": [f.kind.value for f in facts],
                        "rendered_evidence": _render_note(ri, screen_id),
                        "citations": [screen_id],
                    },
                    facts=facts,
                    judgments=judgments,
                    unnecessary_class=UnnecessaryClass.NOT_DETERMINED,
                    attributability=Attributability.INDETERMINATE,
                    attributability_confidence=0.0,
                )
            )
        return out


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _opinion(
    kind: JudgmentKind,
    value: str,
    step_index: int,
    reasoning: str,
    question_id: str,
) -> Judgment:
    return Judgment(
        kind=kind,
        step_index=step_index,
        value=value,
        confidence=RULE_CONFIDENCE,
        model_identity=REVIEWER_IDENTITY,
        model_version=REVIEWER_VERSION,
        question_id=question_id,
        provenance=Provenance.REVIEWER,
        reasoning=reasoning,
    )


def _why_hidden(node: Node, screen) -> tuple[str, str]:
    if node.occluded_by:
        return (
            "covered by an overlay",
            f"An overlay ({node.occluded_by}) covers it on first render.",
        )
    if node.requires_hover:
        return (
            "only rendered on hover",
            "The control is not painted until something else is hovered.",
        )
    if node.y >= screen.viewport:
        return (
            f"{node.y - screen.viewport}px below the fold",
            (
                f"The control sits at y={node.y} against a {screen.viewport}px "
                "viewport, and nothing above the fold signposts it."
            ),
        )
    return "not on the first render", "The control is absent from the first render."


def _friction_value(reason: str) -> str:
    if reason == "covered by an overlay":
        return "occluded_control"
    if reason == "only rendered on hover":
        return "could_not_find_control"
    if "below the fold" in reason:
        return "could_not_find_control"
    return "could_not_find_control"


def _describe(node: Node | None) -> str:
    if node is None:
        return "an unknown control"
    if node.role == "icon" and not node.label:
        return "an unlabelled icon"
    return f"{node.label!r} ({node.role})"


def _node_source(node: Node | None) -> str | None:
    """The code reference a reviewer attaches: the control's declaration."""
    if node is None:
        return None
    return (
        f"{node.role}(ref={node.ref!r}, label={node.label!r}, y={node.y}, "
        f"enabled={node.enabled}"
        + (f", occluded_by={node.occluded_by!r}" if node.occluded_by else "")
        + (", requires_hover=True" if node.requires_hover else "")
        + ")"
    )


def _intent_class(ri: ReviewInput, screen_id: str) -> UnnecessaryClass:
    """§4.3's intent check.

    Only *unexplained* unnecessary steps are defects by default. Without this,
    the product reports good safeguards as bugs, which is the kind of finding
    that causes an engineering reader to dismiss the entire report.
    """
    if ri.scenario.is_sanctioned(screen_id):
        return UnnecessaryClass.INTENTIONAL_BUT_COSTLY
    return UnnecessaryClass.UNEXPLAINED


def _classify_click(
    ri: ReviewInput,
    screen_id: str,
    node: Node | None,
    step,
    necessary: list[str],
) -> tuple[str, Attributability | None, str | None]:
    """Attributability for one off-route click. §4.4, §9.

    Returns (reason, attributability, friction type). Layered, strongest first:
    a mislabelled control is app-attributable on the source evidence alone; a
    click on a control that *was* visible and correctly labelled is not.
    """
    app = ri.app
    screen = app.screens.get(screen_id)
    if screen is None or node is None:
        return ("The control could not be resolved in source.", None, None)

    onto = node.navigates_to
    if onto and onto not in necessary:
        # The control said one thing and went somewhere the goal did not need.
        # This is the §4.1 case: the label is the more convincing answer to the
        # goal, which is why consensus converges on it and why consensus cannot
        # be the correctness key.
        return (
            (
                f"{node.label!r} routes to {onto}, which is not on the route to the "
                f"goal. The label reads as an answer to the goal, so the interface "
                "invited a click that cannot work."
            ),
            Attributability.APP_COMMUNICATED_POORLY,
            "mislabelled_control",
        )

    if not visible_on_first_render(node, screen):
        return (
            (
                "The control was not on the first render, so the action could not "
                "have come from reading this screen as presented."
            ),
            Attributability.INDETERMINATE,
            None,
        )

    # It was visible, enabled, and went nowhere. An inert control is a defect;
    # clicking an inert control twice is not.
    if onto is None and not node.submits_form and not node.accepts_text:
        return (
            (
                f"{node.label!r} is rendered as a control but has no destination and "
                "no effect. It looks actionable and is not."
            ),
            Attributability.APP_COMMUNICATED_POORLY,
            None,
        )

    return (
        (
            "The control was visible, enabled, and labelled consistently with what "
            "it did. The action went nowhere, but the screen did not invite it."
        ),
        Attributability.AGENT_ERRED,
        "agent_error",
    )


def _necessary_control_label(app, screen_id: str, necessary: list[str]) -> str | None:
    node = app.forward_node(screen_id, _next_after(necessary, screen_id))
    return node.label if node else None


def _next_after(necessary: list[str], screen_id: str) -> str:
    if screen_id not in necessary:
        return ""
    i = necessary.index(screen_id)
    return necessary[i + 1] if i + 1 < len(necessary) else ""


def _unblocking_refs(app: App, necessary: list[str]) -> set[str]:
    """Controls that clear an overlay covering a route-forward control.

    The route table says this screen continues to the next one. The render says
    a modal is in the way, and something has to close it. Closing it is part of
    the minimal traversal even though no routing entry mentions it.
    """
    refs: set[str] = set()
    for screen_id, node in app.route_controls(necessary):
        if not node.occluded_by:
            continue
        for candidate in app.screens[screen_id].nodes:
            if candidate.dismisses_overlay == node.occluded_by:
                refs.add(candidate.ref)
    return refs


def _required_interaction_refs(app, necessary: list[str]) -> set[str]:
    refs: set[str] = set()
    for screen_id in necessary:
        screen = app.screens.get(screen_id)
        if not screen:
            continue
        for n in screen.nodes:
            if n.required and n.enabled:
                refs.add(n.ref)
    return refs


def _route_reaches_goal(app, necessary: list[str]) -> bool:
    return bool(necessary) and necessary[-1] == app.success_screen


def _reachable(app, start: str) -> set[str]:
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        for nxt in app._edges(app.screens[current]):
            if nxt not in seen and nxt not in app.blocked_screens:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _kinds(facts: list[Fact]) -> str:
    counts: dict[str, int] = {}
    for f in facts:
        if f.kind is FactKind.OFF_PATH_STEP:
            continue
        counts[f.kind.value] = counts.get(f.kind.value, 0) + 1
    return ", ".join(f"{n} × {k}" for k, n in sorted(counts.items())) or "no change"


def _states_from_evidence(ri: ReviewInput) -> dict[str, dict[str, Any]]:
    """state_ref -> screen info, taken from the run's stored state map."""
    states = ri.retrieved_source.get("states") or {}
    return states


def _step_evidence(ri: ReviewInput, step_index: int) -> dict[str, Any]:
    return ri.rendered_by_step.get(step_index, {})


def _render_note(ri: ReviewInput, screen_id: str) -> dict[str, Any]:
    """The rendered evidence for a screen, drawn from the steps that faced it.

    Includes the screenshot and video position when the substrate produced
    them, so the evidence a finding points at is the same evidence a human
    opens — §4.2's rendered evidence, addressable rather than described.
    """
    for index, ev in sorted(ri.rendered_by_step.items()):
        if ev.get("screen_id") == screen_id:
            note = {
                "first_step_seeing_it": index,
                "visible_refs": ev.get("visible_refs", []),
                "scroll": ev.get("scroll"),
                "viewport": ev.get("viewport"),
                "overlay_ref": ev.get("overlay_ref"),
            }
            if ev.get("screenshot_ref"):
                note["screenshot_ref"] = ev["screenshot_ref"]
            if ev.get("video_offset") is not None:
                note["video_offset"] = ev["video_offset"]
            return note
    return {}
