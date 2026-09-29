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


class ActionKind(str, Enum):
    CLICK = "click"
    TYPE = "type"
    SCROLL = "scroll"
    NAVIGATE = "navigate"
    BACK = "back"
    SUBMIT = "submit"
    WAIT = "wait"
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

    def to_dict(self) -> dict[str, Any]:
        d = {"kind": self.kind.value}
        for k in ("target_node_ref", "text", "believed_label"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        if self.scroll_delta:
            d["scroll_delta"] = self.scroll_delta
        if self.point is not None:
            d["point"] = list(self.point)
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
    from pathlib import Path

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, default=_json_default), encoding="utf-8")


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
