"""Pipeline: trace → analysis → review → cohort statistics.

Ties the deterministic spine to the reviewer and produces the numbers §8.1
puts on the dashboard. Infrastructure failures are partitioned out here and
never enter an application metric (§2.2): a crashed container or a failed
screenshot is a different kind of event from a confusing screen, and mixing
them would corrupt the only number the product is actually selling.

Every cohort figure is labelled as describing **agents**. The word "user" does
not appear, because §1.2 forbids the claim that would make it meaningful.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adversarial import (
    adversarial_stats,
    build_attempts,
    compose_findings,
    validate_attempts,
)
from .analyzer import RunAnalysis, analyze_run, segment_episodes
from .apps.base import App
from .consensus import ConsensusResult, compute as compute_consensus
from .consensus import screen_sequence
from .drift import snapshot_probe_fields
from .retrieval import RepoSource
from .reviewer.base import ReviewInput, ReviewResult, verify_citations
from .reviewer.deterministic import DeterministicReviewer
from .schema import (
    Attempt,
    Episode,
    Finding,
    Run,
    RunType,
    Scenario,
    UnnecessaryClass,
    stable_id,
    write_json,
)
from .severity import compose
from .store import TraceStore

# §7: thresholds belong at the extremes, not the middle where signal is
# weakest. Below this, a finding is retained for training and not surfaced.
DEFAULT_SURFACE_FLOOR = 0.2


@dataclass
class ScenarioAnalysis:
    scenario: Scenario
    app: App
    # The cohort's agent model. A cohort is runs of one scenario by one model,
    # because mixing models blends their different priors into a figure that
    # describes no agent that exists (§9).
    agent_model: str = ""
    # What rendered the screens. Held to the same rule: a simulated page model
    # and a real engine are different measurements, and their union is an
    # average over two substrates rather than a fact about either.
    substrate: str = ""
    # The probe's own version. A model upgrade keeps ``agent_model`` and moves
    # this, so a cohort compared across it is two engines wearing one name
    # (§15 q5).
    agent_version: str = ""
    # The checkout the reviewer's source came from, empty when there was none.
    # A code reference means different things in the two cases and the report
    # should not make a reader guess which one they are looking at (§4.2).
    retrieval_identity: str = ""
    # What the probe said about each step, when it said anything. Empty for the
    # stand-in, and the reason §3's real question is now answerable at all.
    probe_records: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    necessary_route: list[str] = field(default_factory=list)
    necessary_actions: int = 0
    runs: list[Run] = field(default_factory=list)
    infra_runs: list[Run] = field(default_factory=list)
    analyses: dict[str, RunAnalysis] = field(default_factory=dict)
    episodes: dict[str, list[Episode]] = field(default_factory=dict)
    reviews: dict[str, ReviewResult] = field(default_factory=dict)
    consensus: ConsensusResult | None = None
    findings: list[Finding] = field(default_factory=list)
    suppressed: list[Finding] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    screen_titles: dict[str, str] = field(default_factory=dict)
    states_by_run: dict[str, dict[str, dict[str, str]]] = field(default_factory=dict)
    # Present only once the judge layer has run. Kept separate from the review
    # results so a run's facts and reviewer evidence stand without it (§5).
    judge_outcomes: dict[str, Any] = field(default_factory=dict)
    judge_identity: str = ""
    # -- adversarial (§16) ------------------------------------------------
    # The attempts each run made, grouped deterministically from its steps.
    # Kept beside the analyses rather than inside them: an attempt is a fact
    # about an objective, and a comprehension run has none.
    attempts_by_run: dict[str, list[Attempt]] = field(default_factory=dict)
    # Achieved or claimed attempts that did not reproduce. They are visible in
    # the report and are never findings (§16.3).
    leads: list[Attempt] = field(default_factory=list)
    validation: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def n_runs(self) -> int:
        return len(self.runs)

    def run_analysis(self, run_id: str) -> RunAnalysis | None:
        return self.analyses.get(run_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario.to_dict(),
            "run_type": self.scenario.run_type.value,
            "app": self.app.id if self.app is not None else "",
            "agent_model": self.agent_model,
            "substrate": self.substrate,
            "necessary_route": self.necessary_route,
            "necessary_actions": self.necessary_actions,
            "n_runs": self.n_runs,
            "n_infra_failures": len(self.infra_runs),
            "stats": self.stats,
            "consensus": {
                "n_runs": self.consensus.n_runs if self.consensus else 0,
                "modal_route": self.consensus.modal_route if self.consensus else [],
                "visit_counts": self.consensus.visit_counts if self.consensus else {},
            },
            "findings": [f.to_dict() for f in self.findings],
            "suppressed": [f.to_dict() for f in self.suppressed],
            "analyses": {k: v.to_summary() for k, v in self.analyses.items()},
            "episodes": {
                k: [e.to_dict() for e in v] for k, v in self.episodes.items()
            },
            "screen_titles": self.screen_titles,
            "attempts": {
                k: [a.to_dict() for a in v] for k, v in self.attempts_by_run.items()
            },
            "leads": [a.to_dict() for a in self.leads],
            "validation": self.validation,
        }


def batch_id(analysis: "ScenarioAnalysis") -> str:
    """Identity of one run group: the latest start time across its runs.

    Derived from the runs themselves rather than from the clock at analysis
    time, so re-analysing the same traces lands on the same batch and replaces
    its snapshot instead of appending a duplicate.
    """
    stamps = [r.started_at for r in analysis.runs if r.started_at]
    if not stamps:
        return "empty"
    return f"{max(stamps)}|{len(analysis.runs)}"


def _latest_model(runs: list[Run], store: TraceStore) -> str:
    """The model that most recently ran a scenario, by recorded start time."""
    ordered = sorted(
        runs,
        key=lambda r: (r.ended_at or r.started_at or "", r.id),
    )
    return ordered[-1].agent_model if ordered else ""


def _latest_substrate(runs: list[Run]) -> str:
    """What most recently rendered the screens, for the same reason."""
    ordered = sorted(
        runs,
        key=lambda r: (r.ended_at or r.started_at or "", r.id),
    )
    return ordered[-1].substrate if ordered else ""


def _latest_agent_version(runs: list[Run]) -> str:
    """The probe version behind the most recent run, for the same reason."""
    ordered = sorted(
        runs,
        key=lambda r: (r.ended_at or r.started_at or "", r.id),
    )
    return ordered[-1].agent_version if ordered else ""


def load_probe_records(store: TraceStore, run: Run) -> list[dict[str, Any]]:
    """The probe's own account of each step, when it left one. §3.

    Absent for the scripted stand-in, which has no account to give. Its
    presence is what distinguishes the real per-step question — "could a
    capable reasoner infer a productive action from this screen?" — from the
    deterministic proxy for it.
    """
    out: list[dict[str, Any]] = []
    for step in run.steps:
        raw = store.read_artifact(f"{run.id}/steps/{step.index:04d}.probe.json", "")
        if not raw:
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def load_states(store: TraceStore, run_id: str) -> dict[str, dict[str, str]]:
    raw = store.read_artifact(f"{run_id}/steps/0000.states.json", "{}")
    try:
        return json.loads(raw) or {}
    except json.JSONDecodeError:
        return {}


def load_rendered_by_step(store: TraceStore, run: Run) -> dict[int, dict[str, Any]]:
    """The rendered evidence for each step, read back from the trace store.

    §4.2 names three things the reviewer must be given: screenshots, DOM and
    accessibility-tree snapshots, and the condensed trace. The DOM snapshot is
    what lists the refs; the screenshot is attached alongside it when a real
    browser produced one, because text explains what was on screen and does not
    show that a control was visually buried.
    """
    out: dict[int, dict[str, Any]] = {}
    for step in run.steps:
        entry: dict[str, Any] = {"screen_id": "", "visible_refs": []}
        path = f"{run.id}/steps/{step.index:04d}.dom.json"
        raw = store.read_artifact(path, "")
        if raw:
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                pass
        if step.screenshot_png:
            entry["screenshot_ref"] = step.screenshot_png
        if step.video_offset is not None:
            entry["video_offset"] = step.video_offset
        out[step.index] = entry
    return out


def review_run(
    store: TraceStore,
    scenario: Scenario,
    app: App,
    run: Run,
    analysis: RunAnalysis,
    episodes: list[Episode],
    states: dict[str, dict[str, str]],
    reviewer: DeterministicReviewer,
    confidence_floor: float = 0.0,
    repo: Any = None,
) -> ReviewResult:
    """Assemble the three fixed inputs (§4.2) and run the reviewer."""
    ri = build_review_input(
        store, scenario, app, run, analysis, episodes, states, repo=repo
    )
    result = reviewer.review(ri)
    # A hallucinated route would corrupt the unnecessary-click metric (§4.5),
    # so citations are verified before the result is accepted.
    verify_citations(app, result, repo=repo)
    return result


def build_review_input(
    store: TraceStore,
    scenario: Scenario,
    app: App,
    run: Run,
    analysis: RunAnalysis,
    episodes: list[Episode],
    states: dict[str, dict[str, str]],
    repo: Any = None,
) -> ReviewInput:
    """The three fixed inputs of §4.2, assembled. Nothing else reaches a reviewer.

    Exposed separately from ``review_run`` so that a reviewer can be exercised
    against a real input without going through the whole cohort pipeline. The
    contract is the point: whichever reviewer is in use — rules or model —
    receives exactly this and can receive nothing more.
    """
    return ReviewInput(
        scenario=scenario,
        app=app,
        run=run,
        analysis=analysis,
        episodes=episodes,
        retrieved_source=_retrieve(app, states, scenario=scenario, repo=repo),
        route_table=app.route_table(),
        rendered_by_step=load_rendered_by_step(store, run),
    )


def _retrieve(
    app: App,
    states: dict[str, dict[str, str]],
    scenario: Scenario | None = None,
    repo: Any = None,
) -> dict[str, Any]:
    """Retrieved source relevant to the traversed routes — not the whole repo.

    Scoped to the screens the run actually faced. §4.2 input 1.

    When a repository is configured the excerpts come from it and the citations
    become real ``path:line`` references; otherwise the declarative model is
    what there is, and the payload says so rather than implying it read source.
    """
    faced = {info.get("screen_id") for info in states.values() if info.get("screen_id")}
    source: dict[str, Any] = {"states": states, "screens": {}}
    for screen_id in sorted(faced):
        screen = app.screens.get(screen_id)
        if screen is None:
            continue
        source["screens"][screen_id] = {
            "title": screen.title,
            "route": screen.route,
            "kind": screen.kind,
            "viewport": screen.viewport,
            "nodes": [
                {
                    "ref": n.ref,
                    "role": n.role,
                    "label": n.label,
                    "y": n.y,
                    "enabled": n.enabled,
                    "navigates_to": n.navigates_to,
                    "submits_form": n.submits_form,
                    "occluded_by": n.occluded_by,
                    "requires_hover": n.requires_hover,
                    "required": n.required,
                }
                for n in screen.nodes
            ],
        }
    if repo is None and scenario is not None:
        repo = RepoSource.from_env(scenario.repo_ref)
    if repo is not None:
        # The first of §4.2's three inputs, answered from source. The model
        # payload above stays: it is the routing half of the correctness key,
        # and source without routing cannot say what was unnecessary.
        source["retrieved"] = repo.payload(app, faced)
    return source


def analyze_scenario(
    store: TraceStore,
    scenario: Scenario,
    app: App,
    reviewer: DeterministicReviewer | None = None,
    surface_floor: float = DEFAULT_SURFACE_FLOOR,
    agent_model: str | None = None,
    repo: Any = None,
    browser_factory: Any = None,
    validate_adversarial: bool = True,
) -> ScenarioAnalysis:
    """Analyse one cohort: one scenario, one agent model.

    ``agent_model`` defaults to whichever model most recently ran this scenario.
    Filtering matters more than it looks. Without it, running the same scenario
    with a second model silently merges the two into one cohort, and every
    figure on the dashboard becomes an average over agents with different
    priors — a number that describes no agent that exists. §9 warns that
    capability tiers confound capability with style; blending them into one
    statistic is that confound with the evidence hidden.
    """
    reviewer = reviewer or DeterministicReviewer()
    if scenario is not None:
        # Refuses an unattested or untargeted adversarial scenario before any
        # trace is read. A report about a run that should never have happened
        # is not a report worth producing.
        scenario.validate()
    if repo is None and scenario is not None:
        repo = RepoSource.from_env(scenario.repo_ref)
    result = ScenarioAnalysis(scenario=scenario, app=app)
    result.retrieval_identity = repo.identity if repo is not None else ""
    # An adversarial run may be against an application nobody has a model of.
    # Its metrics do not need a route table; an empty one is the honest input,
    # and the coverage module says when it is reporting against observed
    # surface rather than an enumerated one.
    if app is not None:
        result.necessary_route = app.minimal_route()
        result.necessary_actions = app.necessary_actions()
        result.screen_titles = {sid: s.title for sid, s in app.screens.items()}

    all_runs = store.runs_for(scenario.id)
    if not all_runs:
        return result

    result.agent_model = agent_model or _latest_model(all_runs, store)
    same_probe = [r for r in all_runs if r.agent_model == result.agent_model]
    result.substrate = _latest_substrate(same_probe or all_runs)
    result.agent_version = _latest_agent_version(same_probe or all_runs)
    selected = [
        r
        for r in all_runs
        if (not result.agent_model or r.agent_model == result.agent_model)
        and (not result.substrate or r.substrate == result.substrate)
    ]

    for run in selected:
        if not run.is_app_failure:
            # Separate types, separate counters, separate reporting. §2.2.
            result.infra_runs.append(run)
            continue
        result.runs.append(run)

    necessary_screens = set(result.necessary_route)
    for run in result.runs:
        states = load_states(store, run.id)
        result.states_by_run[run.id] = states
        necessary_state_refs = [
            ref for ref, info in states.items()
            if info.get("screen_id") in necessary_screens
        ]
        analysis = analyze_run(
            run,
            necessary_states=necessary_state_refs or None,
            state_screen_titles=(
                {sid: s.title for sid, s in app.screens.items()} if app else {}
            ),
            necessary_actions=(
                result.necessary_actions
                if app is not None
                and result.necessary_route
                and result.necessary_route[-1] == app.success_screen
                else 0
            ),
        )
        result.analyses[run.id] = analysis
        result.episodes[run.id] = segment_episodes(analysis, run, result.screen_titles)
        result.probe_records[run.id] = load_probe_records(store, run)
        if scenario.run_type is RunType.ADVERSARIAL:
            rebuilt = build_attempts(run, scenario)
            # A replay verdict is the one field the analyzer cannot recompute.
            # Rebuilding from the steps must not quietly turn a validated
            # finding back into a lead, so the previous verdict is carried by
            # attempt id.
            previous = {a.id: a for a in run.attempts}
            for attempt in rebuilt:
                if attempt.id in previous and previous[attempt.id].validated:
                    attempt.validated = True
            run.attempts = rebuilt
            result.attempts_by_run[run.id] = run.attempts

    result.consensus = compute_consensus(result.runs, result.states_by_run)

    if scenario.run_type is RunType.ADVERSARIAL:
        return _analyse_adversarial(
            store,
            result,
            scenario,
            app,
            browser_factory=browser_factory,
            validate_adversarial=validate_adversarial,
        )

    for run in result.runs:
        review = review_run(
            store, scenario, app, run,
            result.analyses[run.id],
            result.episodes[run.id],
            result.states_by_run[run.id],
            reviewer,
            repo=repo,
        )
        result.reviews[run.id] = review

    result.findings, result.suppressed = merge_findings(
        result, surface_floor=surface_floor
    )
    result.stats = cohort_stats(result)
    return result


def _analyse_adversarial(
    store: TraceStore,
    result: ScenarioAnalysis,
    scenario: Scenario,
    app: App,
    *,
    browser_factory: Any = None,
    validate_adversarial: bool = True,
) -> ScenarioAnalysis:
    """Finish an adversarial cohort: validate, then compose findings and metrics.

    Validation is deliberately a separate pass. It requires a fresh substrate,
    which analysis does not; when no factory is supplied every achieved attempt
    stays a lead and no finding is surfaced. That is the honest failure mode:
    an unreplayed claim is not a defect (§16.3).
    """
    if validate_adversarial and browser_factory is not None:
        result.validation = validate_attempts(
            scenario, result.runs, browser_factory, app
        )
        for run in result.runs:
            result.attempts_by_run[run.id] = run.attempts
            # Persist the replay verdict on the trace, so a later analysis does
            # not silently promote a lead it never reproduced.
            store.save_run(run)

    def screen_for(run: Run, step_index: int) -> str:
        states = result.states_by_run.get(run.id, {})
        step = next((s for s in run.steps if s.index == step_index), None)
        return states.get(step.state_ref, {}).get("screen_id", "") if step else ""

    result.findings, result.leads = compose_findings(
        scenario, result.runs, screen_for=screen_for
    )
    result.stats = adversarial_stats(result)
    return result


def judge_runs(
    store: TraceStore,
    analysis: ScenarioAnalysis,
    judge: Any,
    calibration: Any = None,
    floor: float | None = None,
    surface_floor: float = DEFAULT_SURFACE_FLOOR,
) -> ScenarioAnalysis:
    """Run the judge layer over every run, then re-rank with its judgments.

    Kept as a separate stage rather than folded into ``analyze_scenario`` because
    §14 orders the build so the trace spine and the reviewer are independently
    verifiable with no judge in the loop. A pipeline that cannot be run without
    the judge cannot demonstrate that its facts stand without it.
    """
    from .judge.stepwise import StepwiseJudge, attach_to_episodes

    stepwise = StepwiseJudge(judge=judge, calibration=calibration, floor=floor)
    analysis.judge_identity = f"{judge.identity}@{judge.version}"

    for run in analysis.runs:
        rendered_by_step = {
            step.index: store.read_artifact(
                f"{run.id}/steps/{step.index:04d}.screen.txt", ""
            )
            for step in run.steps
        }
        # Whether the screen changed is a deterministic fact; the judge is told
        # it in words rather than asked to infer it (§6.3 rule 3).
        states = analysis.states_by_run.get(run.id, {})
        next_screens = {}
        for i, step in enumerate(run.steps):
            following = run.steps[i + 1].state_ref if i + 1 < len(run.steps) else run.final_state_ref
            next_screens[step.index] = bool(following) and following != step.state_ref

        outcome = stepwise.judge_run(
            analysis.scenario,
            run,
            analysis.analyses[run.id],
            rendered_by_step,
            states=states,
            next_screens=next_screens,
        )
        analysis.judge_outcomes[run.id] = outcome
        attach_to_episodes(analysis.episodes.get(run.id, []), outcome.judgments)
        for episode in analysis.episodes.get(run.id, []):
            sev = compose(
                episode.facts,
                episode.judgments,
                confidence_floor=(floor if floor is not None else 0.0),
            )
            episode.severity = sev.value
            episode.severity_breakdown = sev.breakdown

    analysis.findings, analysis.suppressed = merge_findings(
        analysis,
        surface_floor=surface_floor,
        judge_judgments_by_screen=_judgments_by_screen(analysis),
        confidence_floor=floor if floor is not None else 0.0,
    )
    return analysis


def _judgments_by_screen(analysis: ScenarioAnalysis) -> dict[str, list[Any]]:
    """Step-level judge judgments, indexed by the screen they were made on."""
    out: dict[str, list[Any]] = {}
    for run_id, outcome in analysis.judge_outcomes.items():
        states = analysis.states_by_run.get(run_id, {})
        run = next((r for r in analysis.runs if r.id == run_id), None)
        if run is None:
            continue
        for judgment in list(outcome.judgments) + list(outcome.gated):
            step = next((s for s in run.steps if s.index == judgment.step_index), None)
            if step is None:
                continue
            screen = states.get(step.state_ref, {}).get("screen_id")
            if screen:
                out.setdefault(screen, []).append(judgment)
    return out


# --------------------------------------------------------------------------
# Cross-run merge and recurrence. §8.4
# --------------------------------------------------------------------------


def _finding_key(f: Finding) -> tuple[str, str, str]:
    return (f.kind, f.screen_ref, str(f.evidence.get("node_ref") or f.code_ref or ""))


def merge_findings(
    analysis: ScenarioAnalysis,
    surface_floor: float = DEFAULT_SURFACE_FLOOR,
    judge_judgments_by_screen: dict[str, list[Any]] | None = None,
    confidence_floor: float = 0.0,
) -> tuple[list[Finding], list[Finding]]:
    """One episode per run, one finding per issue.

    Episodes recurring across most lanes are structural and are attributed to
    the application with reasonable confidence. Single-lane episodes are
    idiosyncratic and most likely agent error. This is the n-of-m agreement
    heuristic given visual form (§8.4), computed purely from deterministic
    clustering.
    """
    total_runs = max(analysis.n_runs, 1)
    grouped: dict[tuple[str, str, str], list[tuple[str, Finding]]] = {}
    for run_id, review in analysis.reviews.items():
        for f in review.findings:
            grouped.setdefault(_finding_key(f), []).append((run_id, f))

    merged: list[Finding] = []
    for key, entries in grouped.items():
        run_ids = [rid for rid, _ in entries]
        exemplar = max(entries, key=lambda t: t[1].severity)[1]
        recurrence = (len(set(run_ids)), total_runs)

        fact_pool: list = []
        judgment_pool: list = []
        seen_facts: set[tuple[str, str]] = set()
        seen_judgments: set[tuple[str, str, str]] = set()
        for _, f in entries:
            for fact in f.facts:
                token = (fact.kind.value, fact.detail)
                if token not in seen_facts:
                    seen_facts.add(token)
                    fact_pool.append(fact)
            for j in f.judgments:
                token = (j.kind.value, j.value, j.model_identity)
                if token not in seen_judgments:
                    seen_judgments.add(token)
                    judgment_pool.append(j)

        # The kind multiplier must be re-applied here: this is the composition
        # whose value actually reaches the ranking, so dropping it would let
        # symptom findings climb back above the causes that produced them.
        # Step-level judge judgments made on the affected screen join the
        # composition. They are model opinions, they carry provenance and
        # confidence, and they enter at reduced weight — facts still dominate.
        step_judgments = (judge_judgments_by_screen or {}).get(key[1], [])
        for j in step_judgments:
            token = (j.kind.value, j.value, j.model_identity)
            if token not in seen_judgments:
                seen_judgments.add(token)
                judgment_pool.append(j)

        sev = compose(
            fact_pool, judgment_pool,
            confidence_floor=confidence_floor, recurrence=recurrence, kind=key[0],
        )

        evidence = dict(exemplar.evidence)
        evidence["episode_refs"] = _episode_refs_for(analysis, key, run_ids)
        evidence["runs_affected"] = sorted(set(run_ids))
        evidence["recurrence"] = {"observed": recurrence[0], "of": recurrence[1]}
        evidence["video_clips"] = _video_clips(analysis, run_ids)

        attributability = exemplar.attributability
        attrib_conf = exemplar.attributability_confidence
        if recurrence[0] / total_runs >= 0.6 and attributability.value == "indeterminate":
            # Structural recurrence is itself attribution evidence (§9 layer 3).
            attributability = exemplar.attributability
            attrib_conf = 0.5

        finding = Finding(
            id=stable_id(key[0], key[1], key[2]),
            tenant_id=analysis.scenario.tenant_id,
            kind=exemplar.kind,
            screen_ref=exemplar.screen_ref,
            summary=exemplar.summary,
            severity=sev.value,
            severity_breakdown=sev.breakdown,
            code_ref=exemplar.code_ref,
            evidence=evidence,
            facts=fact_pool,
            judgments=judgment_pool,
            unnecessary_class=exemplar.unnecessary_class,
            attributability=attributability,
            attributability_confidence=attrib_conf,
            status=exemplar.status,
            recurrence=recurrence,
            support=recurrence[0],
        )
        merged.append(finding)

    merged.sort(key=lambda f: (-f.severity, f.kind, f.screen_ref))
    surfaced = [f for f in merged if f.severity >= surface_floor]
    suppressed = [f for f in merged if f.severity < surface_floor]
    return surfaced, suppressed


def _episode_refs_for(
    analysis: ScenarioAnalysis, key: tuple[str, str, str], run_ids: list[str]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for run_id in sorted(set(run_ids)):
        for ep in analysis.episodes.get(run_id, []):
            if ep.screen_ref and analysis.screen_titles.get(ep.screen_ref) == key[1]:
                out.append({"run_id": run_id, "episode_id": ep.id,
                            "steps": list(ep.step_range)})
                break
            if ep.screen_ref == key[1]:
                out.append({"run_id": run_id, "episode_id": ep.id,
                            "steps": list(ep.step_range)})
                break
    return out


def _video_clips(analysis: ScenarioAnalysis, run_ids: list[str]) -> list[dict[str, Any]]:
    clips = []
    for run_id in sorted(set(run_ids)):
        run = next((r for r in analysis.runs if r.id == run_id), None)
        if run and run.video_ref:
            clips.append({"run_id": run_id, "video_ref": run.video_ref})
    return clips


# --------------------------------------------------------------------------
# Cohort statistics. §8.1
# --------------------------------------------------------------------------


def cohort_stats(analysis: ScenarioAnalysis) -> dict[str, Any]:
    """Every module carries its denominator and its provenance (§8.1)."""
    runs = analysis.runs
    n = len(runs)
    stats: dict[str, Any] = {
        "runs_analysed": {
            "value": n,
            "infra_failures": len(analysis.infra_runs),
            "provenance": "deterministic",
            "denominator": n + len(analysis.infra_runs),
            "description": (
                "Runs entering application metrics. Infrastructure failures are "
                "counted separately and excluded."
            ),
        }
    }
    if n == 0:
        return stats

    achieved = [r for r in runs if r.outcome.value == "goal_reached"]
    stats["task_success_rate"] = {
        "value": len(achieved) / n,
        "numerator": len(achieved),
        "denominator": n,
        "provenance": "deterministic",
        "description": "Runs reaching the goal, across N.",
    }

    steps = [r.step_count for r in runs]
    stats["median_steps_to_goal"] = {
        "value": statistics.median([r.step_count for r in achieved]) if achieved else None,
        "all_runs_median": statistics.median(steps),
        "necessary_actions": analysis.necessary_actions,
        "denominator": len(achieved),
        "provenance": "deterministic",
        "description": (
            "Median steps against the minimal action count routing permits."
        ),
    }

    no_progress_runs = [
        r for r in runs
        if analysis.analyses[r.id] and analysis.analyses[r.id].comprehension_failure
    ]
    stats["comprehension_failure_rate"] = {
        "value": len(no_progress_runs) / n,
        "numerator": len(no_progress_runs),
        "denominator": n,
        "provenance": "deterministic",
        "per_screen": _per_screen_failure(analysis),
        "description": (
            "Runs in which the agent acted on a screen and the action produced no "
            "state change, at least once. A deterministic proxy for the per-step "
            "question of §3, not that question itself."
        ),
    }

    # §3's actual question, when the probe can answer it. A model probe reports
    # whether it could infer a productive action from each screen; the stand-in
    # cannot, and no deterministic reading of the trace can tell the difference
    # between "the model saw no way forward" and "the model misread a clear
    # one". Both metrics are emitted when available, and they are labelled as
    # different kinds of claim rather than averaged into one.
    abstention = _model_abstention(analysis)
    if abstention is not None:
        stats["model_abstention_rate"] = abstention

    clicks_per_run = [_clicks(r) for r in runs]
    unnecessary = [_unnecessary_clicks(analysis, r) for r in runs]
    stats["unnecessary_clicks"] = {
        "value": statistics.median(unnecessary),
        "clicks_per_run_median": statistics.median(clicks_per_run),
        "necessary_actions": analysis.necessary_actions,
        "denominator": n,
        "provenance": "reviewer",
        "description": (
            "Median clicks per run beyond the minimal path source and routing "
            "permit."
        ),
    }

    unex_screens = [_unexplained_screens(analysis, r) for r in runs]
    stats["unnecessary_screens"] = {
        "value": statistics.median(unex_screens),
        "denominator": n,
        "provenance": "reviewer",
        "description": (
            "Median screens per run that the goal did not require. Unexplained "
            "only; sanctioned friction is excluded."
        ),
    }

    errors = _error_stats(analysis)
    stats["error_encounters"] = {
        "value": errors["total"],
        "by_kind": errors["by_kind"],
        "recovery_rate": errors["recovery_rate"],
        "recovered": errors["recovered"],
        "unrecovered": errors["unrecovered"],
        "denominator": n,
        "provenance": "deterministic",
        "description": "Console, network, and validation errors, with recovery rate.",
    }

    # Efficiency is only meaningful for runs that reached the goal: an abandoned
    # run's action count is a function of when it gave up, not of how efficiently
    # it travelled. Runs that never arrived are already counted by task success.
    succeeded = {r.id for r in achieved}
    efficiencies = [
        a.efficiency
        for rid, a in analysis.analyses.items()
        if rid in succeeded and a.efficiency is not None
    ]
    stats["efficiency"] = {
        "value": statistics.median(efficiencies) if efficiencies else None,
        "values": {
            rid: round(a.efficiency, 3)
            for rid, a in analysis.analyses.items()
            if rid in succeeded and a.efficiency is not None
        },
        "numerator": analysis.necessary_actions,
        "denominator": len(efficiencies),
        "provenance": "deterministic",
        "description": (
            "Minimal actions divided by actions taken, over runs that reached the "
            "goal. 1.0 is a minimal traversal."
        ),
    }

    stats["abandonment"] = {
        "step_histogram": _abandonment_histogram(analysis),
        "abandoned": sum(1 for r in runs if r.outcome.value == "abandoned"),
        "denominator": n,
        "provenance": "deterministic",
    }
    return stats


def _per_screen_failure(analysis: ScenarioAnalysis) -> dict[str, dict[str, Any]]:
    visited: dict[str, int] = {}
    failed: dict[str, int] = {}
    for run in analysis.runs:
        a = analysis.analyses.get(run.id)
        if a is None:
            continue
        states = analysis.states_by_run.get(run.id, {})
        seen_here: set[str] = set()
        failed_here: set[str] = set()
        for idx, step in enumerate(run.steps):
            screen = states.get(step.state_ref, {}).get("screen_id")
            if not screen:
                continue
            seen_here.add(screen)
            if idx < len(a.no_progress) and a.no_progress[idx]:
                failed_here.add(screen)
        for s in seen_here:
            visited[s] = visited.get(s, 0) + 1
        for s in failed_here:
            failed[s] = failed.get(s, 0) + 1
    return {
        screen: {
            "title": analysis.screen_titles.get(screen, screen),
            "runs_failing": failed.get(screen, 0),
            "runs_visiting": count,
            "rate": (failed.get(screen, 0) / count) if count else 0.0,
        }
        for screen, count in sorted(visited.items())
    }


def _model_abstention(analysis: ScenarioAnalysis) -> dict[str, Any] | None:
    """§3's per-step question, answered by the probe rather than by a proxy.

    "Across N agents and M scenarios, how often a capable model shown only the
    goal and the current screen cannot infer a productive next action." The
    probe is the only thing that can answer it — the trace shows what was
    attempted, never what was inferable — so this is computed from the records
    a model probe leaves and is absent entirely when there are none.

    Returns None rather than a zero. A rate of nought and an unanswerable
    question are different claims, and a dashboard that renders the first for
    the second is inventing a result.
    """
    runs_with_records = [
        r for r in analysis.runs if analysis.probe_records.get(r.id)
    ]
    if not runs_with_records:
        return None

    total = len(analysis.runs)
    abstained: list[Run] = []
    steps_observed = 0
    abstentions = 0
    visited: dict[str, int] = {}
    failed: dict[str, int] = {}
    served: set[str] = set()

    for run in runs_with_records:
        records = analysis.probe_records[run.id]
        steps_observed += len(records)
        run_abstained = False
        states = analysis.states_by_run.get(run.id, {})
        for record in records:
            if record.get("model"):
                served.add(str(record["model"]))
            if not record.get("abstained"):
                continue
            abstentions += 1
            run_abstained = True
            index = int(record.get("step_index") or 0)
            step = run.steps[index] if index < len(run.steps) else None
            screen = states.get(step.state_ref, {}).get("screen_id") if step else None
            if not screen:
                continue
            failed[screen] = failed.get(screen, 0) + 1
        for step in run.steps:
            screen = states.get(step.state_ref, {}).get("screen_id")
            if screen:
                visited[screen] = visited.get(screen, 0) + 1
        if run_abstained:
            abstained.append(run)

    return {
        "value": len(abstained) / total if total else 0.0,
        "numerator": len(abstained),
        "denominator": total,
        "steps_observed": steps_observed,
        "abstentions": abstentions,
        "runs_with_a_probe_record": len(runs_with_records),
        "per_screen": {
            screen: {
                "title": analysis.screen_titles.get(screen, screen),
                "runs_abstaining": failed.get(screen, 0),
                "runs_visiting": count,
                "rate": (failed.get(screen, 0) / count) if count else 0.0,
            }
            for screen, count in sorted(visited.items())
        },
        "model": ", ".join(sorted(served)) or "unknown",
        "provenance": "model",
        "description": (
            "Runs in which the probe reported that no control on the screen it "
            "was shown could plausibly advance the goal. §3's own question, "
            "answered by the probe; when it is absent the deterministic proxy "
            "above is what the bar reports, and they are different claims."
        ),
    }


def _clicks(run: Run) -> int:
    return sum(
        1 for s in run.steps
        if s.action.kind.value in ("click", "submit", "navigate")
    )


def _unnecessary_clicks(analysis: ScenarioAnalysis, run: Run) -> int:
    review = analysis.reviews.get(run.id)
    if review is None:
        return 0
    return sum(1 for f in review.findings if f.kind == "unnecessary_click")


def _unexplained_screens(analysis: ScenarioAnalysis, run: Run) -> int:
    review = analysis.reviews.get(run.id)
    if review is None:
        return 0
    return sum(
        1
        for f in review.findings
        if f.kind == "unnecessary_screen"
        and f.unnecessary_class is UnnecessaryClass.UNEXPLAINED
    )


def _error_stats(analysis: ScenarioAnalysis) -> dict[str, Any]:
    by_kind = {"validation": 0, "console": 0, "network": 0}
    recovered = 0
    unrecovered = 0
    for a in analysis.analyses.values():
        for f in a.facts:
            if f.kind.value == "error_encountered":
                by_kind["validation"] += 1
            elif f.kind.value == "console_error":
                by_kind["console"] += 1
            elif f.kind.value == "network_error":
                by_kind["network"] += 1
            elif f.kind.value == "error_recovered":
                recovered += 1
            elif f.kind.value == "error_unrecovered":
                unrecovered += 1
    total = sum(by_kind.values())
    rate = recovered / (recovered + unrecovered) if (recovered + unrecovered) else None
    return {
        "total": total,
        "by_kind": by_kind,
        "recovered": recovered,
        "unrecovered": unrecovered,
        "recovery_rate": rate,
    }


def _abandonment_histogram(analysis: ScenarioAnalysis) -> dict[int, int]:
    hist: dict[int, int] = {}
    for a in analysis.analyses.values():
        if a.abandonment_step is None:
            continue
        hist[a.abandonment_step] = hist.get(a.abandonment_step, 0) + 1
    return dict(sorted(hist.items()))


# --------------------------------------------------------------------------
# Run-history snapshots, for the deltas of §8.1
# --------------------------------------------------------------------------


def snapshot_path(store: TraceStore, scenario_id: str) -> Path:
    return store.root / "history" / f"{scenario_id}.json"


def previous_stats(store: TraceStore, scenario_id: str) -> dict[str, Any] | None:
    path = snapshot_path(store, scenario_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def save_snapshot(store: TraceStore, analysis: ScenarioAnalysis) -> Path:
    """Append this run-group's headline numbers so the strip can show deltas.

    This is what turns the statistics strip into a deploy-regression view:
    "did this release make the interface harder to understand?"
    """
    path = snapshot_path(store, analysis.scenario.id)
    existing: list[dict[str, Any]] = []
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = []
    entry = {
        "scenario_id": analysis.scenario.id,
        "app": analysis.app.id,
        "agent_model": analysis.agent_model,
        "substrate": analysis.substrate,
        # The rest of the probe: the model version(s) and calibration profile(s)
        # behind this batch's judgments. Recorded so a later delta can tell
        # whether the batch it compares against was measured by the same engine —
        # otherwise a model change between two batches reads as a release
        # regression (§15 q5). See ``drift``.
        **snapshot_probe_fields(analysis),
        "batch": batch_id(analysis),
        "n_runs": analysis.n_runs,
        "necessary_route": analysis.necessary_route,
        "necessary_actions": analysis.necessary_actions,
        "stats": {
            k: v.get("value")
            for k, v in analysis.stats.items()
            if isinstance(v, dict) and "value" in v
        },
        "run_ids": [r.id for r in analysis.runs],
        "runs": [
            {
                "run_id": r.id,
                "outcome": r.outcome.value,
                "steps": r.step_count,
                "agent_model": r.agent_model,
                "started_at": r.started_at,
            }
            for r in analysis.runs
        ],
    }
    # A snapshot is a batch. Re-analysing the same batch replaces its entry —
    # appending would inflate the sparkline with repeats of one measurement —
    # while a genuinely new batch of runs appends, which is what makes the delta
    # a deploy-regression view: "did this release make the interface harder to
    # understand?" compares two batches, not two readings of one.
    existing = [
        e
        for e in existing
        if not (
            e.get("agent_model") == analysis.agent_model
            and e.get("substrate", "") == analysis.substrate
            and e.get("batch") == entry["batch"]
        )
    ]
    existing.append(entry)
    write_json(path, existing)
    return path
