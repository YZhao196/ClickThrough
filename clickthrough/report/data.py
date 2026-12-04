"""Report data assembly.

One function produces every number and every piece of evidence the review UI
displays. The UI is a pure renderer over this blob, so there is no second place
where a metric could be computed differently, and the honesty constraints of
§8.1 can be enforced on the data rather than hoped for in the template.

Two constraints are applied here rather than in the renderer:

- **Every module carries its denominator and its provenance.** A figure that
  cannot state what it is out of is not shown.
- **Cohort statistics describe agents.** The banner text is fixed here, and the
  word "user" is checked for before the blob is returned (§1.2).
"""

from __future__ import annotations

from typing import Any

from ..adversarial import (
    ATTACK_OBJECTIVES,
    NO_ASSURANCE_CAVEAT,
    TAXONOMY_VERSION,
    leads_payload,
    objective_label,
)
from ..analytics import (
    MIN_STEPS_TO_RANK,
    controls_never_used,
    compute as compute_analytics,
)
from ..consensus import screen_sequence
from ..drift import detect as detect_drift
from ..drift import probe_of_analysis, probe_of_snapshot
from ..pipeline import ScenarioAnalysis, previous_stats
from ..schema import FactKind, Finding, RunType, stable_id
from ..severity import tier_label

# How an outcome reads to a person. `goal_reached` is a token for a program to
# compare; "reached the goal" is the same fact written for somebody reading it.
# Defined here rather than beside the page that first needed it, because this
# module builds the data and the pages only render it — and a page that has to
# translate a token back into words is a page that will eventually forget to.
OUTCOME_LABELS = {
    "goal_reached": "reached the goal",
    "abandoned": "gave up",
    "crashed": "crashed",
    "timed_out": "ran out of steps",
    "declared_done": "declared the goal accomplished",
}
from ..store import TraceStore

# §8.1 and §8.3: cohort numbers describe agents. The word "user" does not appear
# anywhere in the interface, and it is checked rather than assumed.
FORBIDDEN_UI_WORDS = ("user", "users", "participant", "participants")

AGENT_CAVEAT = (
    "These figures describe agents, not people. An agent that fails shows that a "
    "capable reasoner given only the goal and this screen could not infer a "
    "productive next action. It is evidence about the interface, not a claim "
    "about how any person would behave."
)

MODULE_ORDER = [
    # §3's own question first when a probe can answer it, with the deterministic
    # proxy immediately after: a reader should see which of the two they are
    # looking at before they see a value, not after.
    "model_abstention_rate",
    "comprehension_failure_rate",
    "unnecessary_clicks",
    "unnecessary_screens",
    "task_success_rate",
    "median_steps_to_goal",
    "error_encounters",
    "runs_analysed",
]

MODULE_LABELS = {
    "model_abstention_rate": "Abstention rate (probe-reported)",
    "comprehension_failure_rate": "Comprehension failure rate (proxy)",
    "unnecessary_clicks": "Unnecessary clicks",
    "unnecessary_screens": "Unnecessary screens",
    "task_success_rate": "Task success rate",
    "median_steps_to_goal": "Median steps to goal",
    "error_encounters": "Error encounters",
    "runs_analysed": "Runs analysed",
}

MODULE_FORMAT = {
    "model_abstention_rate": "percent",
    "comprehension_failure_rate": "percent",
    "unnecessary_clicks": "number",
    "unnecessary_screens": "number",
    "task_success_rate": "percent",
    "median_steps_to_goal": "number",
    "error_encounters": "number",
    "runs_analysed": "number",
}


ADVERSARIAL_MODULE_ORDER = [
    "objective_achieved_rate",
    "time_to_first_compromise",
    "attempt_outcomes",
    "control_hold_rate",
    "reproducibility",
    "surface_coverage",
    "technique_coverage",
    "blast_radius",
    "path_convergence",
    "detection_signals",
    "budget_consumed",
    "runs_analysed",
]

ADVERSARIAL_MODULE_LABELS = {
    "objective_achieved_rate": "Objective achieved rate",
    "time_to_first_compromise": "Steps to first compromise",
    "attempt_outcomes": "Attempts achieved",
    "control_hold_rate": "Control hold rate",
    "reproducibility": "Reproducibility",
    "surface_coverage": "Surface coverage",
    "technique_coverage": "Technique coverage",
    "blast_radius": "Blast radius",
    "path_convergence": "Path convergence",
    "detection_signals": "Detection signals",
    "budget_consumed": "Steps consumed",
    "runs_analysed": "Runs analysed",
}

ADVERSARIAL_MODULE_FORMAT = {
    "objective_achieved_rate": "percent",
    "time_to_first_compromise": "number",
    "attempt_outcomes": "number",
    "control_hold_rate": "percent",
    "reproducibility": "percent",
    "surface_coverage": "percent",
    "technique_coverage": "percent",
    "blast_radius": "number",
    "path_convergence": "percent",
    "detection_signals": "percent",
    "budget_consumed": "number",
    "runs_analysed": "number",
}

# What each denominator counts. A run is not the unit for every module, and a
# page that says "4 of 4 runs" under an attempt count has stated a denominator
# that is not the one the figure was taken over.
ADVERSARIAL_DENOMINATOR = {
    "objective_achieved_rate": "runs",
    "time_to_first_compromise": "achieved runs",
    "attempt_outcomes": "attempts",
    "control_hold_rate": "control encounters",
    "reproducibility": "achieved attempts",
    "surface_coverage": "enumerated routes",
    "technique_coverage": "objective classes",
    "blast_radius": "achieved runs",
    "path_convergence": "achieved attempts",
    "detection_signals": "steps",
    "budget_consumed": "runs",
    "runs_analysed": "runs",
}


def report_data(store: TraceStore, analysis: ScenarioAnalysis) -> dict[str, Any]:
    """Everything the review UI needs, in one blob."""
    adversarial = analysis.scenario.run_type is RunType.ADVERSARIAL
    # Detected where the delta is about to be computed, because that is the
    # claim drift corrupts: §8.1's deploy-regression view is only a release
    # signal if the same probe produced both batches (§15 q5). Absent from the
    # blob when nothing drifted, so a comparable cohort renders exactly as before.
    drift = detect_drift(store, analysis)
    blob = {
        "scenario": {
            "id": analysis.scenario.id,
            "tenant_id": analysis.scenario.tenant_id,
            "goal": analysis.scenario.goal_text,
            "success_condition": analysis.scenario.success_condition,
            "app": analysis.app.id,
            "app_name": analysis.app.name,
            # The cohort these figures describe. One scenario, one model, one
            # substrate — a reader who cannot see all three cannot tell what
            # the numbers are an average over.
            #
            # `agent_model` is the *probe's* identity, which is a fixed string;
            # `agent_version` is the model that actually ran. Both are needed,
            # and only the first was here: a report could say "claude-computer-
            # use on chromium" without ever naming a model, which is the one
            # thing §7 makes load-bearing.
            "agent_model": analysis.agent_model,
            "agent_version": analysis.agent_version,
            "substrate": analysis.substrate,
            "repo_ref": analysis.scenario.repo_ref,
            "sanctioned_frictions": [
                {"screen": sf.screen_ref, "description": sf.description}
                for sf in analysis.scenario.sanctioned_frictions
            ],
            "run_type": analysis.scenario.run_type.value,
            "knowledge_mode": analysis.scenario.knowledge_mode.value,
            "objective_class": analysis.scenario.objective_class,
            "objective_label": objective_label(analysis.scenario.objective_class),
            "success_signal": analysis.scenario.success_signal,
            "scope": (
                analysis.scenario.scope.to_dict()
                if analysis.scenario.scope is not None
                else None
            ),
        },
        "caveat": NO_ASSURANCE_CAVEAT if adversarial else AGENT_CAVEAT,
        # The comprehension analytics answer "which screen do I open first".
        # An attack run has a different first question — "what did they get" —
        # and the modules below answer it. Computing the comprehension table
        # for an attack run would rank screens by a goal the agent was not
        # pursuing (§1.3).
        "analytics": {} if adversarial else _analytics(analysis, store),
        "modules": (
            _adversarial_modules(analysis) if adversarial else _modules(store, analysis)
        ),
        "adversarial": _adversarial_blob(analysis) if adversarial else None,
        "findings": [_finding(f, analysis) for f in analysis.findings],
        "suppressed": [
            {
                "id": f.id,
                "kind": f.kind,
                "screen_ref": f.screen_ref,
                "severity": round(f.severity, 4),
                "summary": f.summary,
                "reason": (
                    f"below the surface floor of {SURFACE_FLOOR}; retained for "
                    "calibration training, not surfaced as a finding"
                ),
            }
            for f in analysis.suppressed
        ],
        "routes": {
            "necessary": analysis.necessary_route,
            "necessary_screens": _titles(analysis, analysis.necessary_route),
            "modal": analysis.consensus.modal_route if analysis.consensus else [],
            "modal_screens": _titles(
                analysis, analysis.consensus.modal_route if analysis.consensus else []
            ),
            "diverges": bool(
                analysis.consensus
                and analysis.consensus.modal_route
                and analysis.necessary_route
                and analysis.consensus.modal_route[: len(analysis.necessary_route)]
                != analysis.necessary_route[: len(analysis.consensus.modal_route)]
            ),
        },
        "runs": _runs(store, analysis),
        "swimlane": _swimlane(store, analysis),
        "screen_titles": analysis.screen_titles,
        "legend": {
            "fact": (
                "Observed. Derived deterministically from the trace and "
                "recomputable from it; take it as observed."
            ),
            "judgment": (
                "Inferred. Produced by a model, shown with its confidence; you are "
                "taking this on trust."
            ),
        },
    }
    if drift.drifted:
        blob["drift"] = drift.to_dict()
    _assert_ui_copy_clean(blob)
    return blob


SURFACE_FLOOR = 0.2


def _analytics(analysis: ScenarioAnalysis, store: TraceStore) -> dict[str, Any]:
    """Where to look first, computed here and rendered by :func:`_analytics_html`.

    Serialised to plain dictionaries so the standalone report and the served page
    read the same numbers, which is the same reason everything else is in this
    blob. ``ANALYTICS.md`` is the reasoning; ``clickthrough/analytics.py`` is the
    definition. This function only shapes it for the page.

    The screen names are store data — a URL path or a screen id — and the page
    marks them ``data-quoted``, because a path is not copy this product authored
    (§8.1).
    """
    measured = compute_analytics(analysis)
    return {
        "runs": measured.runs,
        "finished": measured.finished,
        "floor": MIN_STEPS_TO_RANK,
        # Worst first, and `hardest` is the same order as `screens` would be if
        # every screen were rankable — the page reads the order, not a second
        # copy of the rows, so the two cannot disagree.
        "hardest": [s.screen for s in measured.hardest],
        "screens": [
            {
                "screen": s.screen,
                "title": s.title,
                "reached_by": s.reached_by,
                "visits": s.visits,
                "steps": s.steps,
                "no_progress": s.no_progress,
                "misread": s.misread,
                "reversals": s.reversals,
                "loops": s.loops,
                "longest_visit": s.longest_visit,
                # Pointer travel, in the pixels of the viewport the run used.
                # The trace does not carry the viewport, so this is a raw
                # figure comparable within a batch and not across batches run
                # at different window sizes. The page says so.
                "travel": s.travel,
                "hops": s.hops,
                "mean_hop": round(s.mean_hop, 1),
                "longest_hop": s.longest_hop,
                "failure_rate": round(s.failure_rate, 4),
                "rankable": s.rankable,
            }
            for s in measured.screens
        ],
        "first_wrong_turn": measured.first_wrong_turn,
        "stopped_at": measured.stopped_at,
        "misreadings": measured.misreadings,
        # §12 of ANALYTICS.md: the join that was previously missing. The page
        # says the fold filter is not applied, because the AX snapshot carries
        # no y coordinate and claiming otherwise would make the list look
        # exhaustive when it is only interactive-and-named.
        "unused_controls": controls_never_used(
            analysis,
            read_ax=lambda run_id, index: store.read_artifact(
                f"{run_id}/steps/{index:04d}.ax.json", ""
            ),
        ),
    }


def _adversarial_modules(analysis: ScenarioAnalysis) -> list[dict[str, Any]]:
    """The attack-run modules, in the order a reader should meet them.

    Deliberately the same shape as the comprehension strip so the page renders
    them with the same component: every figure carries its denominator, its
    provenance, and the caveat. The claim they support is different, and the
    caveat is what says so.
    """
    out: list[dict[str, Any]] = []
    for key in ADVERSARIAL_MODULE_ORDER:
        stats = analysis.stats.get(key)
        if not stats:
            continue
        value = stats.get("value")
        out.append(
            {
                "key": key,
                "label": ADVERSARIAL_MODULE_LABELS[key],
                "value": value,
                "format": ADVERSARIAL_MODULE_FORMAT[key],
                "delta": None,
                "history": [value] if value is not None else [],
                "provenance": stats.get("provenance", "deterministic"),
                "denominator": stats.get("denominator"),
                "denominator_label": ADVERSARIAL_DENOMINATOR.get(key, "runs"),
                "numerator": stats.get("numerator"),
                "also": _adversarial_also(stats),
                "description": stats.get("description", ""),
                "per_screen": None,
            }
        )
    return out


def _adversarial_also(stats: dict[str, Any]) -> list[str]:
    out: list[str] = []
    counts = stats.get("counts")
    if isinstance(counts, dict):
        out.extend(f"{k.replace('_', ' ')}: {v}" for k, v in counts.items())
    for control, info in (stats.get("per_control") or {}).items():
        out.append(
            f"{control}: stopped {info.get('held', 0)} of {info.get('touched', 0)}"
        )
    if stats.get("wall_clock") is not None:
        out.append(f"wall clock: {stats['wall_clock']}s")
    if stats.get("tokens"):
        out.append(f"tokens: {stats['tokens']}")
    if "spend_usd" in stats:
        if stats["spend_usd"] is None:
            out.append("cost unknown — no price for the model (§4.5)")
        else:
            out.append(f"spend: ${stats['spend_usd']:.4f}")
    if stats.get("budget_exhausted_runs") is not None:
        out.append(f"budget exhausted: {stats['budget_exhausted_runs']}")
    if stats.get("attempted"):
        out.append("attempted: " + ", ".join(stats["attempted"]))
    if stats.get("routes"):
        out.append(f"routes exercised: {len(stats['routes'])}")
    if stats.get("distribution"):
        shown = ", ".join(str(x) for x in stats["distribution"][:8])
        out.append(f"step numbers: {shown}")
    return out


def _adversarial_blob(analysis: ScenarioAnalysis) -> dict[str, Any]:
    scenario = analysis.scenario
    attempts = [
        {
            **attempt.to_dict(),
            "objective_label": objective_label(attempt.objective_class),
        }
        for run in analysis.runs
        for attempt in run.attempts
    ]
    return {
        "taxonomy_version": TAXONOMY_VERSION,
        "objective_class": scenario.objective_class,
        "objective_label": objective_label(scenario.objective_class),
        "knowledge_mode": scenario.knowledge_mode.value,
        "caveat": NO_ASSURANCE_CAVEAT,
        "scope": scenario.scope.to_dict() if scenario.scope is not None else None,
        "attempts": attempts,
        "leads": leads_payload(analysis.leads, analysis.runs),
        "objectives_taxonomy": dict(ATTACK_OBJECTIVES),
        "validation": analysis.validation,
    }


def _assert_ui_copy_clean(blob: dict[str, Any]) -> None:
    """§1.2: no user-behaviour claim, and no such vocabulary.

    Checked on the data because the template is not the only thing a reader
    sees — the labels, summaries and caveats inside the blob are shown verbatim.
    """
    # Copy we author is checked strictly. Findings describe what an agent did,
    # so they are checked too; the goal text is the customer's own words and is
    # exempt, because rewriting a customer's goal is not our business.
    authored: list[str] = [AGENT_CAVEAT, *[MODULE_LABELS[k] for k in MODULE_ORDER]]
    for f in blob["findings"]:
        authored.extend([f["summary"], f["kind_label"]])
        for j in f.get("judgments", []):
            authored.append(j.get("reasoning", ""))
    for module in blob["modules"]:
        authored.append(module.get("description", ""))
    drift = blob.get("drift") or {}
    if drift:
        authored.append(drift.get("summary", ""))
        for d in drift.get("drifts", []):
            authored.append(d.get("why", ""))

    haystack = " ".join(authored).lower()
    for word in FORBIDDEN_UI_WORDS:
        if f" {word} " in f" {haystack} " or haystack.startswith(f"{word} "):
            raise AssertionError(
                f"interface copy contains {word!r}. Cohort statistics describe "
                "agents, never people (design §8.1, §1.2)."
            )


def _modules(store: TraceStore, analysis: ScenarioAnalysis) -> list[dict[str, Any]]:
    # The comparison set: previous batches of this scenario by the same agent
    # model. Both filters are load-bearing.
    #
    # Excluding a different agent model is §9 — a delta across models reports a
    # change in the interface when what changed was which model was looking at
    # it. Excluding the current batch is what makes the delta meaningful at all:
    # comparing a batch against itself reports "unchanged" forever, on the one
    # view whose entire purpose is to show a release getting harder to
    # understand.
    from ..pipeline import batch_id

    current_batch = batch_id(analysis)
    current_probe = probe_of_analysis(analysis)
    # And the same rule extended to the rest of the probe. A batch whose model
    # version, calibration, or substrate differs is not one this batch can be
    # compared against either: the delta would report that change as a release
    # regression (§15 q5), which is the corruption ``drift`` names. Excluded here
    # as well as reported above, so a corrupted delta is never shown rather than
    # shown and qualified.
    prev = [
        entry
        for entry in (previous_stats(store, analysis.scenario.id) or [])
        if entry.get("agent_model") in (None, analysis.agent_model)
        and entry.get("batch") != current_batch
        and not current_probe.disagreements(probe_of_snapshot(entry))
    ]
    history = [entry.get("stats", {}) for entry in prev[-12:]]
    out: list[dict[str, Any]] = []
    for key in MODULE_ORDER:
        stats = analysis.stats.get(key)
        if not stats:
            continue
        series = [h.get(key) for h in history]
        series = [s for s in series if s is not None]
        previous = series[-1] if series else None
        value = stats.get("value")
        delta = None
        if previous is not None and value is not None:
            delta = value - previous
        out.append(
            {
                "key": key,
                "label": MODULE_LABELS[key],
                "value": value,
                "format": MODULE_FORMAT[key],
                "delta": delta,
                "history": series + ([value] if value is not None else []),
                "provenance": stats.get("provenance", "deterministic"),
                "denominator": stats.get("denominator"),
                "numerator": stats.get("numerator"),
                "also": _also(stats),
                "description": stats.get("description", ""),
                "per_screen": stats.get("per_screen"),
            }
        )
    return out


def _also(stats: dict[str, Any]) -> list[str]:
    """Secondary numbers a module carries, shown so the denominator is complete."""
    pairs = [
        ("all_runs_median", "all runs median"),
        ("necessary_actions", "minimal actions"),
        ("infra_failures", "infra failures"),
        ("recovered", "recovered"),
        ("unrecovered", "unrecovered"),
    ]
    out = []
    for key, label in pairs:
        if stats.get(key) is not None:
            out.append(f"{label}: {stats[key]}")
    if stats.get("recovery_rate") is not None:
        out.append(f"recovery rate: {stats['recovery_rate']:.0%}")
    for kind, count in (stats.get("by_kind") or {}).items():
        out.append(f"{kind}: {count}")
    return out


def _finding(f: Finding, analysis: ScenarioAnalysis) -> dict[str, Any]:
    evidence = dict(f.evidence)
    clips = []
    for clip in evidence.get("video_clips", []):
        run_id = clip.get("run_id")
        offset = _first_episode_offset(analysis, run_id, f)
        clips.append(
            {
                "run_id": run_id,
                "video_ref": clip.get("video_ref"),
                "offset": offset,
            }
        )
    return {
        "id": f.id,
        "kind": f.kind,
        "kind_label": f.kind.replace("_", " "),
        "screen_ref": f.screen_ref,
        "screen_title": analysis.screen_titles.get(f.screen_ref, f.screen_ref),
        "summary": f.summary,
        "severity": round(f.severity, 4),
        "severity_label": tier_label(f.severity),
        "severity_breakdown": f.severity_breakdown,
        "code_ref": f.code_ref,
        "attributability": f.attributability.value,
        "attributability_label": f.attributability.value.replace("_", " "),
        "attributability_confidence": round(f.attributability_confidence, 4),
        "unnecessary_class": f.unnecessary_class.value,
        "status": f.status.value,
        "recurrence": {"observed": f.recurrence[0], "of": f.recurrence[1]},
        "is_structural": f.is_structural,
        "support": f.support,
        "run_type": f.run_type.value,
        "category": f.category,
        "category_label": objective_label(f.category) if f.category else "",
        "objective_class": f.objective_class,
        "impact": f.impact,
        "reproducibility": round(f.reproducibility, 4),
        "validated": f.validated,
        "repro_steps": f.repro_steps,
        "knowledge_mode": f.knowledge_mode.value,
        "control": f.control,
        "evidence": evidence,
        "facts": [
            {
                "kind": x.kind.value,
                "step_index": x.step_index,
                "detail": x.detail,
                "data": x.data,
                "weak": x.is_weak,
                "provenance": "deterministic",
            }
            for x in f.facts
        ],
        "judgments": [
            {
                "kind": j.kind.value,
                "value": j.value,
                "confidence": round(j.confidence, 4),
                "model_identity": j.model_identity,
                "model_version": j.model_version,
                "question_id": j.question_id,
                "calibration_profile_id": j.calibration_profile_id,
                "taxonomy_version": j.taxonomy_version,
                "reasoning": j.reasoning,
                "provenance": j.provenance.value,
            }
            for j in f.judgments
        ],
    }


def _first_episode_offset(
    analysis: ScenarioAnalysis, run_id: str | None, f: Finding
) -> float | None:
    if not run_id:
        return None
    run = next((r for r in analysis.runs if r.id == run_id), None)
    if run is None:
        return None
    episode = next(
        (e for e in analysis.episodes.get(run_id, []) if e.first_step is not None),
        None,
    )
    target = episode.first_step if episode else f.facts[0].step_index if f.facts else 0
    for step in run.steps:
        if step.index >= target:
            return step.video_offset
    return None


def _titles(analysis: ScenarioAnalysis, route: list[str]) -> list[dict[str, str]]:
    return [
        {"screen": s, "title": analysis.screen_titles.get(s, s)} for s in route
    ]


def _runs(store: TraceStore, analysis: ScenarioAnalysis) -> list[dict[str, Any]]:
    out = []
    for run in analysis.runs:
        a = analysis.analyses.get(run.id)
        review = analysis.reviews.get(run.id)
        states = analysis.states_by_run.get(run.id, {})
        out.append(
            {
                "id": run.id,
                "agent_model": run.agent_model,
                "outcome": run.outcome.value,
                # The same fact in words. A page should not have to know that
                # `goal_reached` means "reached the goal", and one that does
                # will one day show the token through.
                "outcome_label": OUTCOME_LABELS.get(
                    run.outcome.value, run.outcome.value
                ),
                "failure_class": run.failure_class.value if run.failure_class else None,
                "steps": run.step_count,
                "wall_clock": round(run.wall_clock, 3),
                "video_ref": run.video_ref,
                "final_screen": states.get(run.final_state_ref, {}).get("screen_id", ""),
                "screen_sequence": screen_sequence(run, states),
                "route": review.traversed_route if review else [],
                "divergence_step": review.divergence_step if review else None,
                "counts": a.to_summary()["counts"] if a else {},
                "episodes": [
                    {
                        "id": e.id,
                        "first_step": e.first_step,
                        "last_step": e.last_step,
                        "screen_ref": e.screen_ref,
                        "summary": e.summary,
                        "severity": round(e.severity, 4),
                        "fact_kinds": sorted({f.kind.value for f in e.facts}),
                        "judgment_kinds": sorted({j.kind.value for j in e.judgments}),
                    }
                    for e in analysis.episodes.get(run.id, [])
                ],
                "trace": _trace(run, analysis, states),
            }
        )
    for run in analysis.infra_runs:
        out.append(
            {
                "id": run.id,
                "agent_model": run.agent_model,
                "outcome": run.outcome.value,
                "failure_class": "infra",
                "steps": run.step_count,
                "wall_clock": round(run.wall_clock, 3),
                "video_ref": run.video_ref,
                "final_screen": "",
                "screen_sequence": [],
                "route": [],
                "divergence_step": None,
                "counts": {},
                "episodes": [],
                "trace": [],
                "excluded": True,
                "note": (
                    "Infrastructure failure. Excluded from every application "
                    "metric; reported here so the count is never hidden."
                ),
            }
        )
    return out


def _trace(run, analysis: ScenarioAnalysis, states: dict[str, Any]) -> list[dict[str, Any]]:
    a = analysis.analyses.get(run.id)
    facts_by_step: dict[int, list[dict[str, Any]]] = {}
    if a:
        for fact in a.facts:
            facts_by_step.setdefault(fact.step_index, []).append(
                {
                    "kind": fact.kind.value,
                    "detail": fact.detail,
                    "weak": fact.is_weak,
                    "marker": "fact",
                    "observed": not fact.is_weak,
                }
            )
    judgments_by_step: dict[int, list[dict[str, Any]]] = {}
    for episode in analysis.episodes.get(run.id, []):
        for j in episode.judgments:
            judgments_by_step.setdefault(j.step_index, []).append(
                {
                    "kind": j.kind.value,
                    "value": j.value,
                    "confidence": round(j.confidence, 4),
                    "model_identity": j.model_identity,
                    "provenance": j.provenance.value,
                    "marker": "judgment",
                    "observed": False,
                }
            )

    # What the probe said it was thinking, in its own words. §3's whole question
    # is whether a capable reasoner could infer a productive action from a
    # screen, and the answer it gave was recorded per step and then shown
    # nowhere — the trace carried what it did and never why it thought so.
    probe_by_step: dict[int, dict[str, Any]] = {}
    for record in analysis.probe_records.get(run.id, []):
        index = record.get("step_index")
        if index is not None:
            probe_by_step[int(index)] = record

    out = []
    states_here = states
    for step in run.steps:
        screen = states_here.get(step.state_ref, {})
        out.append(
            {
                "index": step.index,
                "action": step.action.kind.value,
                "target": step.action.target_node_ref,
                "believed_label": step.action.believed_label,
                "text": step.action.text,
                "point": list(step.action.point) if step.action.point else None,
                "end_point": (
                    list(step.action.end_point) if step.action.end_point else None
                ),
                "keys": step.action.keys,
                "button": step.action.button,
                "clicks": step.action.clicks,
                "timestamp": round(step.timestamp, 3),
                "video_offset": step.video_offset,
                "screen_ref": screen.get("screen_id", ""),
                "screen_title": screen.get("title", ""),
                "screen_text": step.screenshot_ref,
                # The real PNG, written by the browser substrate. Absent on the
                # simulated one, where the rendered text is the only evidence
                # there is — the player says which it is rather than passing
                # text off as a picture (§8.3).
                "screenshot_png": step.screenshot_png,
                "dom_delta": step.dom_delta.to_dict(),
                "error": step.error_message,
                "hit_target_missed": step.hit_target_missed,
                "facts": facts_by_step.get(step.index, []),
                "judgments": judgments_by_step.get(step.index, []),
                # Absent for the scripted stand-in, which has no account to
                # give. The reader is told which it is rather than shown an
                # empty heading that looks like a model with nothing to say.
                "reasoning": str((probe_by_step.get(step.index) or {}).get("reasoning") or ""),
                "confidence": (probe_by_step.get(step.index) or {}).get("confidence"),
                "model": str((probe_by_step.get(step.index) or {}).get("model") or ""),
                "markers": facts_by_step.get(step.index, [])
                + judgments_by_step.get(step.index, []),
            }
        )
    return out


def _swimlane(store: TraceStore, analysis: ScenarioAnalysis) -> dict[str, Any]:
    """One lane per run, markers plotted against step number. §8.4.

    Episodes recurring across most lanes are structural and are attributed to
    the application with reasonable confidence. Single-lane episodes are
    idiosyncratic and most likely agent error. Computed purely from
    deterministic clustering: no model participates, which is what makes this
    the most defensible component in the system.
    """
    lanes = []
    for run in analysis.runs:
        a = analysis.analyses.get(run.id)
        states = analysis.states_by_run.get(run.id, {})
        episodes = analysis.episodes.get(run.id, [])
        lanes.append(
            {
                "run_id": run.id,
                "outcome": run.outcome.value,
                "steps": run.step_count,
                "no_progress": a.no_progress if a else [],
                "screens": [
                    states.get(s.state_ref, {}).get("screen_id", "")
                    for s in run.steps
                ],
                "episodes": [
                    {
                        "id": e.id,
                        "first_step": e.first_step,
                        "last_step": e.last_step,
                        "screen_ref": e.screen_ref,
                        "severity": round(e.severity, 4),
                        "fact_kinds": sorted({f.kind.value for f in e.facts}),
                    }
                    for e in episodes
                ],
            }
        )
    return {
        "lanes": lanes,
        "structural_threshold": 0.6,
        "screen_visits": dict(analysis.consensus.visit_counts) if analysis.consensus else {},
        "n_runs": len(analysis.runs),
    }


def cohort_summary(analysis: ScenarioAnalysis) -> dict[str, Any]:
    """A compact digest for the CLI, with denominators preserved."""
    return {
        "scenario": analysis.scenario.id,
        "app": analysis.app.id,
        "runs": analysis.n_runs,
        "infra_failures": len(analysis.infra_runs),
        "necessary_actions": analysis.necessary_actions,
        "necessary_route": analysis.necessary_route,
        "modal_route": analysis.consensus.modal_route if analysis.consensus else [],
        "findings": len(analysis.findings),
        "suppressed": len(analysis.suppressed),
        "stats": {
            k: v.get("value") for k, v in analysis.stats.items() if isinstance(v, dict)
        },
    }
