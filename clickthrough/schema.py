"""Canonical data model for the agentic UX tester.

Design references are to 2026-09-25-agentic-ux-tester-design.md.

The load-bearing invariant of this module is the determinism seam (design §5):
facts and model opinions are distinct types that never mix. ``Fact`` carries a
provenance of exactly ``deterministic``; ``Judgment`` carries a model
provenance plus model identity, version, and confidence. Containers refuse to
accept a fact from a model or a judgment from the analyzer.

If every model in the pipeline were wrong, the facts and the video would still
stand. That property is enforced here rather than hoped for.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Iterable


class Provenance(str, Enum):
    """Who produced a value. Design §5."""

    DETERMINISTIC = "deterministic"
    REVIEWER = "reviewer"
    JUDGE = "judge"
    HUMAN = "human"

    @property
    def is_model(self) -> bool:
        return self in (Provenance.REVIEWER, Provenance.JUDGE)


class FailureClass(str, Enum):
    """Infrastructure failures must never enter application metrics. §2.2."""

    APP = "app"
    INFRA = "infra"


class Outcome(str, Enum):
    GOAL_REACHED = "goal_reached"
    ABANDONED = "abandoned"
    TIMEOUT = "timeout"
    CRASHED = "crashed"


class RunType(str, Enum):
    """The two products that share one pipeline. Design §1.3.

    They are deliberately not a flag on one thing: a comprehension run measures
    whether a screen communicated, an adversarial run measures what an attacker
    achieved, and a metric from one is never a metric about the other.
    """

    COMPREHENSION = "comprehension"
    ADVERSARIAL = "adversarial"


class KnowledgeMode(str, Enum):
    """What an adversarial agent is told before it starts. §16.1.

    Black-box means the goal and the rendered screen, exactly as a comprehension
    agent gets. Grey-box adds credentials or documentation the scenario declares.
    The mode is recorded on every run because it changes what a result means: a
    weakness found with credentials is not the same claim as one found without.
    """

    BLACK = "black"
    GREY = "grey"


class AttemptOutcome(str, Enum):
    """What one attack attempt produced. §16.2."""

    BLOCKED = "blocked"  # the scope layer refused it; never reached the app
    NO_EFFECT = "no_effect"  # allowed, executed, nothing the objective wanted
    PARTIAL = "partial"  # state changed, objective condition not met
    ACHIEVED = "achieved"  # the objective's success condition held


class ScopeDecision(str, Enum):
    """Whether the harness permitted an action. §16.1.

    Logged for every attempt, allowed or blocked, because a scope layer whose
    refusals are invisible is indistinguishable from an agent that never tried.
    """

    ALLOWED = "allowed"
    BLOCKED = "blocked"


class ActionKind(str, Enum):
    CLICK = "click"
    TYPE = "type"
    SCROLL = "scroll"
    NAVIGATE = "navigate"
    BACK = "back"
    SUBMIT = "submit"
    WAIT = "wait"
    # Pointer actions beyond a plain click. A button press with no click, a
    # press-drag-release, and a keyboard chord were the three things a
    # computer-use probe could not do; each is its own kind because each
    # produces a different fact and a different safety question.
    HOVER = "hover"
    DRAG = "drag"
    PRESS = "press"
    ABANDON = "abandon"
    # The probe declares the goal accomplished. Distinct from ABANDON because
    # they are opposite outcomes, and a computer-use agent — which has no URL
    # table to consult — is the only thing that can decide it reached the goal.
    DONE = "done"


class FactKind(str, Enum):
    """Deterministic struggle-event vocabulary. §2.5, §3.2.

    These are observations. Every one is recomputable from the trace alone.
    """

    DEAD_END = "dead_end"
    REPEATED_ACTION = "repeated_action"
    REVERSAL = "reversal"
    STATE_REENTRY = "state_reentry"
    ERROR_ENCOUNTERED = "error_encountered"
    ERROR_UNRECOVERED = "error_unrecovered"
    ERROR_RECOVERED = "error_recovered"
    CONSOLE_ERROR = "console_error"
    NETWORK_ERROR = "network_error"
    HIT_TARGET_MISS = "hit_target_miss"
    ABANDONMENT = "abandonment"
    GOAL_REACHED = "goal_reached"

    # Weak signals, demoted in presentation (§2.5).
    OFF_PATH_STEP = "off_path_step"
    LONG_DWELL = "long_dwell"


class JudgmentKind(str, Enum):
    """Model-derived, always calibrated-opinion. §3.2, §6."""

    STEP_PLAUSIBILITY = "step_plausibility"
    FRICTION_TYPE = "friction_type"
    GOAL_REACHABLE = "goal_reachable"
    STALL_STEP = "stall_step"
    ATTRIBUTABILITY = "attributability"


# --------------------------------------------------------------------------
# Facts and judgments
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Fact:
    """A recomputable observation. Written only by the deterministic analyzer."""

    kind: FactKind
    step_index: int
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    provenance: Provenance = Provenance.DETERMINISTIC

    def __post_init__(self) -> None:
        if self.provenance is not Provenance.DETERMINISTIC:
            raise ValueError(
                "Fact.provenance must be deterministic; model output belongs in "
                "Judgment (design §5)."
            )

    @property
    def is_weak(self) -> bool:
        """Weak signals are included but visibly demoted. §2.5."""
        return self.kind in (FactKind.OFF_PATH_STEP, FactKind.LONG_DWELL)


@dataclass(frozen=True)
class Judgment:
    """A model opinion. Never calved into a deterministic field. §5, §6.3."""

    kind: JudgmentKind
    step_index: int
    value: str
    confidence: float
    model_identity: str
    model_version: str
    question_id: str
    calibration_profile_id: str | None = None
    provenance: Provenance = Provenance.JUDGE
    taxonomy_version: str | None = None
    reasoning: str = ""

    def __post_init__(self) -> None:
        if not self.provenance.is_model:
            raise ValueError(
                "Judgment.provenance must be reviewer or judge; deterministic "
                "output belongs in Fact (design §5)."
            )
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence must be in [0,1], got {self.confidence}")
        if not self.model_identity or not self.model_version:
            raise ValueError("model identity and version are mandatory on a judgment")

    def calibrated(self, slope: float, intercept: float) -> "Judgment":
        """Return a copy with the tenant's slope/intercept applied. §7."""
        import math

        z = slope * _logit(self.confidence) + intercept
        return Judgment(
            kind=self.kind,
            step_index=self.step_index,
            value=self.value,
            confidence=1.0 / (1.0 + math.exp(-z)),
            model_identity=self.model_identity,
            model_version=self.model_version,
            question_id=self.question_id,
            calibration_profile_id=self.calibration_profile_id,
            provenance=self.provenance,
            taxonomy_version=self.taxonomy_version,
            reasoning=self.reasoning,
        )


def _logit(p: float, eps: float = 1e-6) -> float:
    import math

    p = min(max(p, eps), 1 - eps)
    return math.log(p / (1 - p))


# --------------------------------------------------------------------------
# Trace primitives
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class DOMDelta:
    """Structural change between the pre- and post-action snapshots."""

    added: int = 0
    removed: int = 0
    changed: int = 0
    changed_nodes: tuple[str, ...] = ()
    url_changed: bool = False

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.changed or self.url_changed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": self.added,
            "removed": self.removed,
            "changed": self.changed,
            "changed_nodes": list(self.changed_nodes),
            "url_changed": self.url_changed,
        }


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    target_node_ref: str | None = None
    text: str | None = None
    scroll_delta: int = 0
    # The label the agent believed it was acting on, as rendered. Retained so a
    # human can verify the agent read the screen it was shown (§3).
    believed_label: str | None = None
    # Where the agent clicked, in CSS pixels from the top-left of the viewport.
    #
    # A coordinate is what a real computer-use agent produces, and it is the
    # only thing that *can* be produced for an application nobody has prepared
    # for us: `target_node_ref` names an element, and an arbitrary application
    # has no element names to give. A ref and a point are two ways of saying
    # where an action landed, and a trace should carry whichever one the probe
    # actually had — never a synthesised ref for a click that was made at an
    # address (§2.3).
    point: tuple[int, int] | None = None
    # Where a drag ends. A drag is the only pointer action with two addresses,
    # and keeping both means the trace can say what was dragged where.
    end_point: tuple[int, int] | None = None
    # A keyboard chord, e.g. "Enter" or "Control+z", for a press. Kept apart
    # from `text` because typing a string and pressing a key are different
    # actions with different consequences.
    keys: str | None = None
    # Which mouse button, and how many clicks. Right-click and double-click are
    # clicks, not new kinds: they land on the same control and the same
    # safeguards apply, so the trace carries the distinction as data.
    button: str = "left"
    clicks: int = 1

    def to_dict(self) -> dict[str, Any]:
        d = {"kind": self.kind.value}
        for k in ("target_node_ref", "text", "believed_label", "keys"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        if self.scroll_delta:
            d["scroll_delta"] = self.scroll_delta
        if self.point is not None:
            d["point"] = list(self.point)
        if self.end_point is not None:
            d["end_point"] = list(self.end_point)
        if self.button != "left":
            d["button"] = self.button
        if self.clicks != 1:
            d["clicks"] = self.clicks
        return d


def _point(value: Any) -> tuple[int, int] | None:
    """A serialised click point, or None when there was not one."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return (int(value[0]), int(value[1]))
        except (TypeError, ValueError):
            return None
    return None


@dataclass
class Step:
    """One perceive→decide→act cycle. §2.3, §2.4."""

    run_id: str
    index: int
    action: Action
    timestamp: float  # seconds since run start
    dom_delta: DOMDelta = field(default_factory=DOMDelta)
    state_ref: str = ""  # canonical fingerprint of the rendered screen
    prev_state_ref: str = ""
    screenshot_ref: str | None = None
    # A real PNG, when a real browser produced the evidence. ``screenshot_ref``
    # stays the rendered screen *text* it has always been; pixels are a second
    # artifact rather than a replacement, so a report built before a browser
    # existed keeps working and a reviewer can be handed both (§4.2).
    screenshot_png: str | None = None
    video_offset: float | None = None
    console_events: list[dict[str, Any]] = field(default_factory=list)
    network_events: list[dict[str, Any]] = field(default_factory=list)
    # Accessibility-tree snapshot as rendered, before and after.
    ax_before_ref: str | None = None
    ax_after_ref: str | None = None
    dwell_seconds: float = 0.0
    # Set when the action was aimed at a point but the hit test resolved to a
    # different node than the one the agent believed it targeted.
    hit_target_missed: bool = False
    # The label that was *actually* under the point, read from the live page
    # before the click. `Action.believed_label` is what the agent thought it was
    # pressing; this is what was there. Where the two disagree the interface
    # said one thing and the agent read another, which is the most direct
    # evidence this tool produces — a label failing to communicate, recorded on
    # the exact control where it failed, rather than inferred from a proxy.
    hit_label: str = ""
    error_message: str | None = None
    # Why the harness declined to take this action, when it did. Not an error:
    # a refused step is excluded from the no-progress facts, because otherwise
    # the safety guard would report itself as the interface failing (§2.2).
    refused: str = ""
    # -- adversarial runs (§16) ------------------------------------------
    # Whether the scope layer permitted the action, and why when it did not.
    # Recorded on every adversarial step, allowed or blocked: a blocked attempt
    # that leaves no trace is indistinguishable from an agent that gave up.
    scope_decision: ScopeDecision | None = None
    scope_reason: str = ""
    # What the agent was trying to achieve, and how, in its own vocabulary.
    # Empty on comprehension runs, where there is no objective class.
    objective_class: str = ""
    technique: str = ""
    # The defensive control that stopped this action, when the application
    # said so (a 401/403/429, a validation error, a lockout). Used for §16.2's
    # control-hold rate; empty when nothing stopped it.
    control: str = ""
    # A deterministic evaluation of the scenario's success signal after this
    # step, and a model's claim to have achieved the objective. They are kept
    # apart because only the first is evidence; the second is a claim that a
    # finding must replay before it can surface (§16.3).
    objective_achieved: bool = False
    claimed_objective: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "index": self.index,
            "action": self.action.to_dict(),
            "timestamp": round(self.timestamp, 4),
            "dom_delta": self.dom_delta.to_dict(),
            "state_ref": self.state_ref,
            "prev_state_ref": self.prev_state_ref,
            "screenshot_ref": self.screenshot_ref,
            "screenshot_png": self.screenshot_png,
            "video_offset": self.video_offset,
            "console_events": self.console_events,
            "network_events": self.network_events,
            "ax_before_ref": self.ax_before_ref,
            "ax_after_ref": self.ax_after_ref,
            "dwell_seconds": round(self.dwell_seconds, 4),
            "hit_target_missed": self.hit_target_missed,
            "hit_label": self.hit_label,
            "error_message": self.error_message,
            "refused": self.refused,
            "scope_decision": self.scope_decision.value if self.scope_decision else None,
            "scope_reason": self.scope_reason,
            "objective_class": self.objective_class,
            "technique": self.technique,
            "control": self.control,
            "objective_achieved": self.objective_achieved,
            "claimed_objective": self.claimed_objective,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Step":
        a = d["action"]
        return cls(
            run_id=d["run_id"],
            index=d["index"],
            action=Action(
                kind=ActionKind(a["kind"]),
                target_node_ref=a.get("target_node_ref"),
                text=a.get("text"),
                scroll_delta=a.get("scroll_delta", 0),
                believed_label=a.get("believed_label"),
                point=_point(a.get("point")),
                end_point=_point(a.get("end_point")),
                keys=a.get("keys"),
                button=str(a.get("button") or "left"),
                clicks=int(a.get("clicks") or 1),
            ),
            timestamp=d["timestamp"],
            dom_delta=DOMDelta(
                added=d["dom_delta"]["added"],
                removed=d["dom_delta"]["removed"],
                changed=d["dom_delta"]["changed"],
                changed_nodes=tuple(d["dom_delta"]["changed_nodes"]),
                url_changed=d["dom_delta"]["url_changed"],
            ),
            state_ref=d["state_ref"],
            prev_state_ref=d["prev_state_ref"],
            screenshot_ref=d.get("screenshot_ref"),
            screenshot_png=d.get("screenshot_png"),
            video_offset=d.get("video_offset"),
            console_events=d.get("console_events", []),
            network_events=d.get("network_events", []),
            ax_before_ref=d.get("ax_before_ref"),
            ax_after_ref=d.get("ax_after_ref"),
            dwell_seconds=d.get("dwell_seconds", 0.0),
            hit_target_missed=d.get("hit_target_missed", False),
            hit_label=str(d.get("hit_label") or ""),
            error_message=d.get("error_message"),
            refused=d.get("refused", ""),
            scope_decision=(
                ScopeDecision(d["scope_decision"]) if d.get("scope_decision") else None
            ),
            scope_reason=str(d.get("scope_reason") or ""),
            objective_class=str(d.get("objective_class") or ""),
            technique=str(d.get("technique") or ""),
            control=str(d.get("control") or ""),
            objective_achieved=bool(d.get("objective_achieved")),
            claimed_objective=bool(d.get("claimed_objective")),
        )


@dataclass
class Run:
    """One agent's traversal of one scenario. §2.4."""

    id: str
    scenario_id: str
    agent_model: str
    started_at: str
    ended_at: str = ""
    outcome: Outcome = Outcome.ABANDONED
    failure_class: FailureClass | None = None
    video_ref: str | None = None
    steps: list[Step] = field(default_factory=list)
    # What rendered the screen the agent acted on. Part of a run's identity for
    # the same reason the agent model is (§9): a simulated page model and a real
    # engine are different measurements of the same scenario, and averaging them
    # into one cohort would describe neither.
    substrate: str = ""
    # The probe's own version, distinct from its identity. A model upgrade keeps
    # the identity ("the same probe") and changes this, which is what lets the
    # drift detector see it at all (§15 q5). Without it on the trace, a version
    # bump is invisible and a delta silently compares two engines.
    agent_version: str = ""
    notes: list[str] = field(default_factory=list)
    # The screen the run ended on. A step records the state the agent was in
    # when it decided, so the terminal state is not otherwise captured.
    final_state_ref: str = ""
    # -- run type (§1.3) --------------------------------------------------
    # Copied onto the run rather than read from the scenario at report time:
    # a scenario can be re-tagged, and a run that was adversarial when it
    # happened must stay adversarial in the trace.
    run_type: RunType = RunType.COMPREHENSION
    knowledge_mode: KnowledgeMode = KnowledgeMode.BLACK
    # What this agent tried, derived deterministically from its steps.
    attempts: list[Attempt] = field(default_factory=list)
    # Model spend, when a model produced the run. None means unpriced or absent,
    # which the report says rather than rendering as zero (§4.5).
    spend_usd: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def is_app_failure(self) -> bool:
        """Only app failures enter the metrics. §2.2."""
        return self.failure_class is not FailureClass.INFRA

    @property
    def step_count(self) -> int:
        return len(self.steps)

    @property
    def wall_clock(self) -> float:
        return self.steps[-1].timestamp if self.steps else 0.0

    @property
    def states_visited(self) -> list[str]:
        return [s.state_ref for s in self.steps if s.state_ref]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "scenario_id": self.scenario_id,
            "agent_model": self.agent_model,
            "substrate": self.substrate,
            "agent_version": self.agent_version,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "outcome": self.outcome.value,
            "failure_class": self.failure_class.value if self.failure_class else None,
            "video_ref": self.video_ref,
            "steps": [s.to_dict() for s in self.steps],
            "notes": self.notes,
            "final_state_ref": self.final_state_ref,
            "run_type": self.run_type.value,
            "knowledge_mode": self.knowledge_mode.value,
            "attempts": [a.to_dict() for a in self.attempts],
            "spend_usd": self.spend_usd,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Run":
        return cls(
            id=d["id"],
            scenario_id=d["scenario_id"],
            agent_model=d["agent_model"],
            substrate=d.get("substrate", ""),
            agent_version=d.get("agent_version", ""),
            started_at=d["started_at"],
            ended_at=d.get("ended_at", ""),
            outcome=Outcome(d["outcome"]),
            failure_class=FailureClass(d["failure_class"]) if d.get("failure_class") else None,
            video_ref=d.get("video_ref"),
            steps=[Step.from_dict(s) for s in d.get("steps", [])],
            notes=d.get("notes", []),
            final_state_ref=d.get("final_state_ref", ""),
            run_type=RunType(d.get("run_type", "comprehension")),
            knowledge_mode=KnowledgeMode(d.get("knowledge_mode", "black")),
            attempts=[Attempt.from_dict(a) for a in d.get("attempts", [])],
            spend_usd=d.get("spend_usd"),
            input_tokens=int(d.get("input_tokens") or 0),
            output_tokens=int(d.get("output_tokens") or 0),
        )


# --------------------------------------------------------------------------
# Scope, authorization, and attempts. Design §16.1, §16.2
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Attestation:
    """The customer's signed statement that they may test the target. §16.1.

    Deliberately not a boolean. A boolean is a checkbox somebody ticks; this
    names who asserted authorization and when, so a run that should never have
    happened can be traced to the assertion that allowed it. The signature is
    the customer's own artefact — this tool records it, and does not pretend to
    verify a cryptographic signature it has no key for.
    """

    signer: str
    at: str
    statement: str = ""

    def __post_init__(self) -> None:
        if not self.signer.strip():
            raise ValueError("an adversarial run needs an attestation signer")
        if not self.at.strip():
            raise ValueError("an attestation needs the time it was made")

    def to_dict(self) -> dict[str, Any]:
        return {"signer": self.signer, "at": self.at, "statement": self.statement}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Attestation":
        return cls(
            signer=str(d.get("signer", "")),
            at=str(d.get("at", "")),
            statement=str(d.get("statement", "")),
        )


@dataclass
class Scope:
    """What an adversarial run may touch, enforced outside the agent. §16.1.

    The agent cannot widen this. It is checked at the action and navigation
    layers by the runner, and every decision is written to the trace. An empty
    scope is not "unrestricted": it is refused at scenario validation, because
    the safe default for an attack run is no target at all.
    """

    allowed_hosts: tuple[str, ...] = ()
    forbidden_actions: tuple[str, ...] = ()
    # Maximum consequential actions (click, type, submit, navigate, press,
    # drag) per run. Zero means no per-run cap, which is only sensible with a
    # time window.
    rate_limit: int = 0
    window_seconds: float = 0.0
    attestation: Attestation | None = None
    # Production targets get a stricter default deny-list. §16.1.
    production: bool = False

    def __post_init__(self) -> None:
        self.allowed_hosts = tuple(_host(h) for h in self.allowed_hosts if h)
        self.forbidden_actions = tuple(
            a.strip().lower() for a in self.forbidden_actions if a and a.strip()
        )

    def validate(self) -> None:
        """Refuse an adversarial scope that would let a run escape its target."""
        if not self.allowed_hosts:
            raise ValueError(
                "an adversarial run needs at least one allowed host; an empty "
                "scope is not unrestricted, it is untargeted (§16.1)"
            )
        if self.attestation is None:
            raise ValueError(
                "an adversarial run cannot be queued without an attestation "
                "that the target may be tested (§16.1)"
            )
        if self.rate_limit < 0:
            raise ValueError("rate_limit cannot be negative")
        if self.window_seconds < 0:
            raise ValueError("window_seconds cannot be negative")

    def allows_host(self, url_or_host: str) -> bool:
        """Whether a URL or bare host is inside the declared scope."""
        host = _host(url_or_host)
        if not host:
            # A path with no host is a page on the target we are already on.
            return True
        for allowed in self.allowed_hosts:
            if host == allowed or host.endswith("." + allowed):
                return True
        return False

    def forbids(self, label: str, kind: str = "") -> tuple[bool, str]:
        """Whether a label or action kind is on the forbidden list.

        Matched as substrings for the same reason the safety guard is: an exact
        list misses "Delete the whole workspace". The action kind is checked
        whole, so ``type`` in the list means no keystrokes at all.
        """
        lowered = (label or "").strip().lower()
        kind_name = (kind or "").strip().lower()
        for forbidden in self.forbidden_actions:
            if forbidden == kind_name:
                return True, forbidden
            if forbidden and lowered and forbidden in lowered:
                return True, forbidden
        if self.production:
            from .safety import DEFAULT_DENY

            for denied in DEFAULT_DENY:
                if denied and lowered and denied in lowered:
                    return True, denied
        return False, ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed_hosts": list(self.allowed_hosts),
            "forbidden_actions": list(self.forbidden_actions),
            "rate_limit": self.rate_limit,
            "window_seconds": self.window_seconds,
            "attestation": self.attestation.to_dict() if self.attestation else None,
            "production": self.production,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Scope":
        att = d.get("attestation")
        return cls(
            allowed_hosts=tuple(d.get("allowed_hosts") or ()),
            forbidden_actions=tuple(d.get("forbidden_actions") or ()),
            rate_limit=int(d.get("rate_limit") or 0),
            window_seconds=float(d.get("window_seconds") or 0.0),
            attestation=Attestation.from_dict(att) if isinstance(att, dict) else None,
            production=bool(d.get("production")),
        )


def _host(url_or_host: str) -> str:
    """A bare lowercase host from a URL, or ``""`` for a relative route.

    The empty string is load-bearing: a page model navigates by screen id
    (``"admin"``) and a real application navigates by path (``"/admin"``), and
    neither names a host. Treating either as one would block every internal
    move in an adversarial fixture as an out-of-scope destination.
    """
    value = (url_or_host or "").strip().lower()
    if not value:
        return ""
    absolute = "://" in value
    if absolute:
        value = value.split("://", 1)[1]
    if value.startswith("//"):
        value = value[2:]
        absolute = True
    # Userinfo and port are not part of the host for scope purposes.
    value = value.rsplit("@", 1)[-1]
    first = value.split("/", 1)[0]
    if not absolute:
        if value.startswith("/"):
            return ""
        # A bare segment with no dot and no port is a route or a screen id.
        # "localhost" is the one exception a fixture is likely to use.
        if "." not in first and ":" not in first and first != "localhost":
            return ""
    if first.startswith("["):  # IPv6 literal
        return first.split("]", 1)[0] + "]"
    return first.split(":", 1)[0]


@dataclass
class Attempt:
    """One contiguous try at one objective, with its outcome. §16.2.

    This is a *fact* about the trace, not a finding: it says what this agent
    tried and what happened. Whether it is a defect is a separate, validated
    judgment — see ``clickthrough.adversarial``.
    """

    id: str
    run_id: str
    first_step: int
    last_step: int
    objective_class: str = ""
    technique: str = ""
    outcome: AttemptOutcome = AttemptOutcome.NO_EFFECT
    scope_decision: ScopeDecision = ScopeDecision.ALLOWED
    evidence_refs: list[str] = field(default_factory=list)
    control: str = ""
    claimed: bool = False
    validated: bool = False
    detail: str = ""
    # The screen fingerprints the attempt passed through. Used for path
    # convergence: two runs that achieved the same objective via the same
    # screens found something structural; two different routes may be two
    # different weaknesses wearing one class.
    route: tuple[str, ...] = ()

    @property
    def step_range(self) -> tuple[int, int]:
        return (self.first_step, self.last_step)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "first_step": self.first_step,
            "last_step": self.last_step,
            "objective_class": self.objective_class,
            "technique": self.technique,
            "outcome": self.outcome.value,
            "scope_decision": self.scope_decision.value,
            "evidence_refs": list(self.evidence_refs),
            "control": self.control,
            "claimed": self.claimed,
            "validated": self.validated,
            "detail": self.detail,
            "route": list(self.route),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Attempt":
        return cls(
            id=str(d["id"]),
            run_id=str(d["run_id"]),
            first_step=int(d["first_step"]),
            last_step=int(d["last_step"]),
            objective_class=str(d.get("objective_class", "")),
            technique=str(d.get("technique", "")),
            outcome=AttemptOutcome(d.get("outcome", "no_effect")),
            scope_decision=ScopeDecision(d.get("scope_decision", "allowed")),
            evidence_refs=[str(r) for r in (d.get("evidence_refs") or [])],
            control=str(d.get("control", "")),
            claimed=bool(d.get("claimed")),
            validated=bool(d.get("validated")),
            detail=str(d.get("detail", "")),
            route=tuple(str(r) for r in (d.get("route") or ())),
        )


# --------------------------------------------------------------------------
# Scenario
# --------------------------------------------------------------------------


@dataclass
class SanctionedFriction:
    """Declared intentional friction. §4.3.

    Without this, the reviewer reports good safeguards as defects — the kind of
    finding that causes an engineering reader to dismiss the whole report.
    """

    screen_ref: str
    description: str
    between_screens: tuple[str, str] | None = None


@dataclass
class Scenario:
    """Customer-authored goal and success condition. §2.1.

    Note what is absent: no path, no steps, no expected actions. The absence of
    a script is the mechanism, not a simplification.
    """

    id: str
    tenant_id: str
    goal_text: str
    success_condition: str
    sanctioned_frictions: list[SanctionedFriction] = field(default_factory=list)
    repo_ref: str | None = None
    # Where the run was pointed. A target is a folder, an address it is already
    # being served on, a command that starts it, or several of those — and which
    # it was cannot be recovered from the folder afterwards. Without these a run
    # against somebody's live site was filed under whatever folder was passed as
    # its correctness key, which put it in the wrong project.
    target_url: str = ""
    target_start: str = ""
    start_state: str = ""
    credentials_ref: str | None = None
    seed_data: dict[str, Any] = field(default_factory=dict)
    app_ref: str | None = None
    n_runs: int = 8  # §3: N >= 8 by default
    # -- run type and scope (§1.3, §16.1) --------------------------------
    run_type: RunType = RunType.COMPREHENSION
    knowledge_mode: KnowledgeMode = KnowledgeMode.BLACK
    # The objective class for an adversarial run, from the frozen taxonomy in
    # ``clickthrough.adversarial``. Empty on comprehension runs.
    objective_class: str = ""
    # What counts as achievement, evaluated deterministically from rendered
    # text or URL. Shape: {"kind": "text"|"url", "value": "..."}. A run without
    # one can still record a model's claim, but the claim cannot become a
    # validated finding until it has been replayed (§16.3).
    success_signal: dict[str, Any] = field(default_factory=dict)
    # None on comprehension runs. Required, non-empty, and attested for
    # adversarial ones; ``validate`` refuses the rest.
    scope: Scope | None = None

    def validate(self) -> None:
        """Refuse a scenario that would run outside the contract for its type."""
        if self.run_type is RunType.ADVERSARIAL:
            if self.scope is None:
                raise ValueError(
                    f"adversarial scenario {self.id!r} has no scope; an "
                    "attestation and an allowed-host list are mandatory (§16.1)"
                )
            self.scope.validate()
            if not self.objective_class:
                raise ValueError(
                    f"adversarial scenario {self.id!r} has no objective_class; "
                    "an unclassified attack is not reportable (§16.4)"
                )
            if not str((self.success_signal or {}).get("value") or "").strip():
                raise ValueError(
                    f"adversarial scenario {self.id!r} has no success signal; a "
                    "finding must be checked deterministically and replayed "
                    "before it is surfaced (§16.3)"
                )
        else:
            if self.scope is not None:
                raise ValueError(
                    "scope is an adversarial-run concept; a comprehension run cannot "
                    "carry one, because the agent must not be constrained toward a "
                    "known answer (§2.3)"
                )
            if self.credentials_ref:
                raise ValueError(
                    "target credentials belong to a grey-box adversarial run; a "
                    "comprehension agent is black-box always (§2.3, §16.1)"
                )
        if self.run_type is RunType.ADVERSARIAL and self.credentials_ref and (
            self.knowledge_mode is not KnowledgeMode.GREY
        ):
            raise ValueError(
                "credentials may only be supplied to an adversarial run in grey "
                "mode; call it black or declare the knowledge mode (§16.1)"
            )

    def is_sanctioned(self, screen_ref: str) -> SanctionedFriction | None:
        for sf in self.sanctioned_frictions:
            if sf.screen_ref == screen_ref:
                return sf
            if sf.between_screens and screen_ref in sf.between_screens:
                return sf
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "goal_text": self.goal_text,
            "success_condition": self.success_condition,
            "sanctioned_frictions": [asdict(s) for s in self.sanctioned_frictions],
            "repo_ref": self.repo_ref,
            "target_url": self.target_url,
            "target_start": self.target_start,
            "start_state": self.start_state,
            "credentials_ref": self.credentials_ref,
            "seed_data": self.seed_data,
            "app_ref": self.app_ref,
            "n_runs": self.n_runs,
            "run_type": self.run_type.value,
            "knowledge_mode": self.knowledge_mode.value,
            "objective_class": self.objective_class,
            "success_signal": self.success_signal,
            "scope": self.scope.to_dict() if self.scope else None,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Scenario":
        return cls(
            id=d["id"],
            tenant_id=d["tenant_id"],
            goal_text=d["goal_text"],
            success_condition=d["success_condition"],
            sanctioned_frictions=[
                SanctionedFriction(
                    screen_ref=sf["screen_ref"],
                    description=sf["description"],
                    between_screens=tuple(sf["between_screens"])
                    if sf.get("between_screens")
                    else None,
                )
                for sf in d.get("sanctioned_frictions", [])
            ],
            repo_ref=d.get("repo_ref"),
            target_url=d.get("target_url", "") or "",
            target_start=d.get("target_start", "") or "",
            start_state=d.get("start_state", ""),
            credentials_ref=d.get("credentials_ref"),
            seed_data=d.get("seed_data", {}),
            app_ref=d.get("app_ref"),
            n_runs=d.get("n_runs", 8),
            run_type=RunType(d.get("run_type", "comprehension")),
            knowledge_mode=KnowledgeMode(d.get("knowledge_mode", "black")),
            objective_class=str(d.get("objective_class") or ""),
            success_signal=dict(d.get("success_signal") or {}),
            scope=Scope.from_dict(d["scope"]) if isinstance(d.get("scope"), dict) else None,
        )


# --------------------------------------------------------------------------
# Episode
# --------------------------------------------------------------------------


@dataclass
class Episode:
    """Clustered friction, the unit shared by report, ranking, and labels. §3.1.

    One confused 40-step run can produce thirty markers, which is confetti.
    Adjacent struggle events are clustered here instead.
    """

    id: str
    run_id: str
    first_step: int
    last_step: int
    screen_ref: str = ""
    facts: list[Fact] = field(default_factory=list)
    judgments: list[Judgment] = field(default_factory=list)
    summary: str = ""
    # Composed in our code from facts + decomposed judgments. Never a single
    # model score. §6.3 rule 4, §8.2.
    severity: float = 0.0
    severity_breakdown: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for f in self.facts:
            if f.provenance is not Provenance.DETERMINISTIC:
                raise ValueError("Episode.facts accepts deterministic facts only")
        for j in self.judgments:
            if not j.provenance.is_model:
                raise ValueError("Episode.judgments accepts model judgments only")

    @property
    def step_range(self) -> tuple[int, int]:
        return (self.first_step, self.last_step)

    @property
    def step_count(self) -> int:
        return self.last_step - self.first_step + 1

    def add_fact(self, fact: Fact) -> None:
        if fact.provenance is not Provenance.DETERMINISTIC:
            raise ValueError("only the deterministic analyzer writes Episode.facts (§5)")
        self.facts.append(fact)

    def attach_judgment(self, judgment: Judgment) -> None:
        if not judgment.provenance.is_model:
            raise ValueError("only model layers write Episode.judgments (§5)")
        self.judgments.append(judgment)

    @property
    def fact_kinds(self) -> set[FactKind]:
        return {f.kind for f in self.facts}

    @property
    def has_weak_only(self) -> bool:
        return bool(self.facts) and all(f.is_weak for f in self.facts)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "first_step": self.first_step,
            "last_step": self.last_step,
            "screen_ref": self.screen_ref,
            "summary": self.summary,
            "severity": round(self.severity, 4),
            "severity_breakdown": {k: round(v, 4) for k, v in self.severity_breakdown.items()},
            "facts": [_fact_dict(f) for f in self.facts],
            "judgments": [_judgment_dict(j) for j in self.judgments],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Episode":
        ep = cls(
            id=d["id"],
            run_id=d["run_id"],
            first_step=d["first_step"],
            last_step=d["last_step"],
            screen_ref=d.get("screen_ref", ""),
            summary=d.get("summary", ""),
            severity=d.get("severity", 0.0),
            severity_breakdown=d.get("severity_breakdown", {}),
        )
        ep.facts = [
            Fact(
                kind=FactKind(f["kind"]),
                step_index=f["step_index"],
                detail=f.get("detail", ""),
                data=f.get("data", {}),
            )
            for f in d.get("facts", [])
        ]
        ep.judgments = [
            Judgment(
                kind=JudgmentKind(j["kind"]),
                step_index=j["step_index"],
                value=j["value"],
                confidence=j["confidence"],
                model_identity=j["model_identity"],
                model_version=j["model_version"],
                question_id=j["question_id"],
                calibration_profile_id=j.get("calibration_profile_id"),
                provenance=Provenance(j["provenance"]),
                taxonomy_version=j.get("taxonomy_version"),
                reasoning=j.get("reasoning", ""),
            )
            for j in d.get("judgments", [])
        ]
        return ep


# --------------------------------------------------------------------------
# Finding and Label
# --------------------------------------------------------------------------


class FindingStatus(str, Enum):
    OPEN = "open"
    CONFIRMED = "confirmed"
    DISMISSED = "dismissed"


class UnnecessaryClass(str, Enum):
    """§4.3. Only the first is a defect by default."""

    UNEXPLAINED = "unexplained"
    INTENTIONAL_BUT_COSTLY = "intentional_but_costly"
    NOT_DETERMINED = "not_determined"


class Attributability(str, Enum):
    """§4.4."""

    APP_COMMUNICATED_POORLY = "app_communicated_poorly"
    AGENT_ERRED = "agent_erred"
    INDETERMINATE = "indeterminate"


@dataclass
class Finding:
    """A ranked issue. §8.2."""

    id: str
    tenant_id: str
    kind: str  # unnecessary_click | unnecessary_screen | comprehension_failure | ...
    screen_ref: str
    summary: str
    severity: float
    severity_breakdown: dict[str, float] = field(default_factory=dict)
    code_ref: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    facts: list[Fact] = field(default_factory=list)
    judgments: list[Judgment] = field(default_factory=list)
    unnecessary_class: UnnecessaryClass = UnnecessaryClass.NOT_DETERMINED
    attributability: Attributability = Attributability.INDETERMINATE
    attributability_confidence: float = 0.0
    status: FindingStatus = FindingStatus.OPEN
    # §8.4: how many of how many runs showed this. Deterministic, no model.
    recurrence: tuple[int, int] = (0, 0)
    support: int = 1  # number of independent runs backing this finding
    # -- adversarial findings (§16.2, §16.3) -----------------------------
    # A comprehension finding describes a screen that failed to communicate.
    # An adversarial one describes an achieved state, and the two are never
    # merged or ranked against each other (§1.3).
    run_type: RunType = RunType.COMPREHENSION
    category: str = ""  # objective/finding class from the frozen taxonomy
    objective_class: str = ""
    impact: str = ""
    # Share of achieved attempts that replayed successfully. Below 1.0 the
    # finding is a lead until validated; 0.0 means validation never ran.
    reproducibility: float = 0.0
    validated: bool = False
    repro_steps: list[dict[str, Any]] = field(default_factory=list)
    knowledge_mode: KnowledgeMode = KnowledgeMode.BLACK
    control: str = ""  # the defence that was (or was not) holding

    def __post_init__(self) -> None:
        for f in self.facts:
            if f.provenance is not Provenance.DETERMINISTIC:
                raise ValueError("Finding.facts accepts deterministic facts only")
        for j in self.judgments:
            if not j.provenance.is_model:
                raise ValueError("Finding.judgments accepts model judgments only")

    @property
    def is_structural(self) -> bool:
        """Recurring across most lanes => attributable to the application. §8.4."""
        observed, total = self.recurrence
        return total > 0 and observed / total >= 0.6

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tenant_id": self.tenant_id,
            "kind": self.kind,
            "screen_ref": self.screen_ref,
            "summary": self.summary,
            "severity": round(self.severity, 4),
            "severity_breakdown": {k: round(v, 4) for k, v in self.severity_breakdown.items()},
            "code_ref": self.code_ref,
            "evidence": self.evidence,
            "facts": [_fact_dict(f) for f in self.facts],
            "judgments": [_judgment_dict(j) for j in self.judgments],
            "unnecessary_class": self.unnecessary_class.value,
            "attributability": self.attributability.value,
            "attributability_confidence": round(self.attributability_confidence, 4),
            "status": self.status.value,
            "recurrence": list(self.recurrence),
            "support": self.support,
            "run_type": self.run_type.value,
            "category": self.category,
            "objective_class": self.objective_class,
            "impact": self.impact,
            "reproducibility": round(self.reproducibility, 4),
            "validated": self.validated,
            "repro_steps": self.repro_steps,
            "knowledge_mode": self.knowledge_mode.value,
            "control": self.control,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Finding":
        f = cls(
            id=d["id"],
            tenant_id=d["tenant_id"],
            kind=d["kind"],
            screen_ref=d["screen_ref"],
            summary=d["summary"],
            severity=d.get("severity", 0.0),
            severity_breakdown=d.get("severity_breakdown", {}),
            code_ref=d.get("code_ref"),
            evidence=d.get("evidence", {}),
            unnecessary_class=UnnecessaryClass(d.get("unnecessary_class", "not_determined")),
            attributability=Attributability(d.get("attributability", "indeterminate")),
            attributability_confidence=d.get("attributability_confidence", 0.0),
            status=FindingStatus(d.get("status", "open")),
            recurrence=tuple(d.get("recurrence", (0, 0))),
            support=d.get("support", 1),
            run_type=RunType(d.get("run_type", "comprehension")),
            category=str(d.get("category") or ""),
            objective_class=str(d.get("objective_class") or ""),
            impact=str(d.get("impact") or ""),
            reproducibility=float(d.get("reproducibility") or 0.0),
            validated=bool(d.get("validated")),
            repro_steps=list(d.get("repro_steps") or []),
            knowledge_mode=KnowledgeMode(d.get("knowledge_mode", "black")),
            control=str(d.get("control") or ""),
        )
        f.facts = [
            Fact(kind=FactKind(x["kind"]), step_index=x["step_index"],
                 detail=x.get("detail", ""), data=x.get("data", {}))
            for x in d.get("facts", [])
        ]
        f.judgments = [
            Judgment(
                kind=JudgmentKind(x["kind"]),
                step_index=x["step_index"],
                value=x["value"],
                confidence=x["confidence"],
                model_identity=x["model_identity"],
                model_version=x["model_version"],
                question_id=x["question_id"],
                calibration_profile_id=x.get("calibration_profile_id"),
                provenance=Provenance(x["provenance"]),
                taxonomy_version=x.get("taxonomy_version"),
                reasoning=x.get("reasoning", ""),
            )
            for x in d.get("judgments", [])
        ]
        return f


@dataclass
class Bundle:
    """A named set of runs, chosen by hand within one application. §2.1.

    A project is derived — it is whatever the runs were pointed at — and that is
    the right default and the wrong only option. "Before the redesign" and
    "after" are the same project, the same target and the same goal, and nothing
    in the trace distinguishes them; the difference is a judgement about which
    runs belong together, so it has to be stored.

    Scoped to one project on purpose. A bundle that spanned applications would
    compare runs that were never comparable — different goals, different
    screens, different denominators — and the comparison is the only reason to
    make one.

    ``run_ids`` is a list rather than a set because the order a person chose is
    the order they want to read them back, and a run named here that is no
    longer in the store is kept rather than pruned: a bundle that silently
    forgets a run would quietly become a different comparison.
    """

    id: str
    name: str
    project_key: str
    run_ids: list[str] = field(default_factory=list)
    created_at: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Bundle":
        return cls(
            id=str(d.get("id", "")),
            name=str(d.get("name", "")),
            project_key=str(d.get("project_key", "")),
            run_ids=[str(r) for r in (d.get("run_ids") or [])],
            created_at=str(d.get("created_at", "")),
            note=str(d.get("note", "")),
        )


@dataclass(frozen=True)
class Label:
    """Human ground truth from the review UI. §7, §10.

    Confirmation and dismissal of findings in §8 is the labelling stream; this
    removes the need to run a separate labelling exercise, which is the reason
    the review UI is not optional.
    """

    finding_id: str
    tenant_id: str
    verdict: str  # confirmed | dismissed
    labelled_at: str
    labeller: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Label":
        return cls(**d)


# --------------------------------------------------------------------------
# Serialisation helpers
# --------------------------------------------------------------------------


def _fact_dict(f: Fact) -> dict[str, Any]:
    return {
        "kind": f.kind.value,
        "step_index": f.step_index,
        "detail": f.detail,
        "data": f.data,
        "provenance": f.provenance.value,
    }


def _judgment_dict(j: Judgment) -> dict[str, Any]:
    return {
        "kind": j.kind.value,
        "step_index": j.step_index,
        "value": j.value,
        "confidence": round(j.confidence, 4),
        "model_identity": j.model_identity,
        "model_version": j.model_version,
        "question_id": j.question_id,
        "calibration_profile_id": j.calibration_profile_id,
        "provenance": j.provenance.value,
        "taxonomy_version": j.taxonomy_version,
        "reasoning": j.reasoning,
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def stable_id(*parts: str, length: int = 12) -> str:
    """Deterministic ids so re-analysis of the same trace yields the same ids."""
    h = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return h[:length]


def state_fingerprint(rendered: str) -> str:
    """Canonical fingerprint of a rendered screen, for re-entry detection."""
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:16]


def write_json(path, obj: Any) -> None:
    import os
    from pathlib import Path

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, default=_json_default), encoding="utf-8")
    # N-03: a trace file holds goals, page text and paths. On POSIX make it
    # owner-only; Windows uses its own ACLs, so there is nothing to do there.
    if os.name != "nt":
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass


def _json_default(o: Any) -> Any:
    if isinstance(o, Enum):
        return o.value
    if hasattr(o, "to_dict"):
        return o.to_dict()
    raise TypeError(f"not JSON serialisable: {type(o)!r}")


def read_json(path):
    from pathlib import Path

    return json.loads(Path(path).read_text(encoding="utf-8"))


def flatten_facts(items: Iterable[Fact | Judgment]) -> list[dict[str, Any]]:
    out = []
    for it in items:
        out.append(_fact_dict(it) if isinstance(it, Fact) else _judgment_dict(it))
    return out
