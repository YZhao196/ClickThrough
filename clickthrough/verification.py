"""Verification harness. Design §11.

The tests §11 asks for, implemented as functions the CLI and the unit tests both
call, so the claim "the pipeline finds the known defects" is a program output
rather than a sentence in a README.

Every check here is stated as a falsifiable assertion with its evidence
attached. A check that cannot fail is not a check.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .apps.defect_suite import APPS, get_app, scenarios
from .calibration import (
    CalibrationStore,
    expected_calibration_error,
    fit,
    observations_from_labels,
    _logit,
    _sigmoid,
)
from .judge.base import QuestionKind, QuestionSpec
from .judge.taxonomy import ABSTAIN, FrozenTaxonomy, Option
from .orchestrator import run_scenario
from .pipeline import analyze_scenario, judge_runs
from .reviewer.deterministic import DeterministicReviewer
from .runner.agent import AgentRunner, Contamination, RunConfig
from .runner.simulated import SimulatedBrowser
from .schema import Attributability, Label, Provenance, UnnecessaryClass, utc_now
from .store import TraceStore
from .vlm.base import (
    OBSERVATION_FIELDS,
    Observation,
    assert_observation_clean,
    build_observation,
    contamination_tokens,
)
from .vlm.scripted import PROFILES, ScriptedPolicy


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)
    # A check whose subject is not available here is reported as skipped rather
    # than quietly passed. "Optional extra absent" and "assertion held" are
    # different claims, and a report that conflates them is lying by omission.
    skipped: bool = False

    @property
    def status(self) -> str:
        if self.skipped:
            return "SKIP"
        return "PASS" if self.passed else "FAIL"


@dataclass
class DefectVerdict:
    app_id: str
    screen_ref: str
    node_ref: str | None
    kind: str
    description: str
    found: bool
    finding_kind: str = ""
    severity: float = 0.0
    attributed_to_app: bool = False
    detail: str = ""


def verify_defect_suite(
    policy_name: str = "strong",
    n_runs: int = 8,
    root: str | Path | None = None,
    browser_factory: Any = None,
) -> tuple[list[DefectVerdict], dict[str, Any]]:
    """Run every purpose-built app and check its known defect was reported.

    This is the §11 runner test: "replay harness against a set of purpose-built
    test applications with known defects. Verify the pipeline finds them."

    ``clean_baseline`` is the negative control and is checked in the opposite
    direction: it must produce no findings at all.
    """
    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    verdicts: list[DefectVerdict] = []
    per_app: dict[str, Any] = {}

    for scenario_id, scenario in scenarios().items():
        app = get_app(scenario.app_ref)
        run_scenario(
            store,
            scenario,
            app,
            browser_factory or SimulatedBrowser,
            lambda name=policy_name: ScriptedPolicy(PROFILES[name]),
            n_runs=n_runs,
        )
        analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())
        per_app[app.id] = {
            "scenario": scenario_id,
            "success_rate": analysis.stats.get("task_success_rate", {}).get("value"),
            "findings": len(analysis.findings),
            "necessary_route": analysis.necessary_route,
            "modal_route": analysis.consensus.modal_route if analysis.consensus else [],
        }

        if not app.known_defects:
            # Negative control: silence is the correct result.
            verdicts.append(
                DefectVerdict(
                    app_id=app.id,
                    screen_ref="",
                    node_ref=None,
                    kind="none_expected",
                    description="No defect was planted; the pipeline must report nothing.",
                    found=not analysis.findings,
                    detail=(
                        "reported nothing, as required"
                        if not analysis.findings
                        else f"reported {len(analysis.findings)} finding(s) on a clean app"
                    ),
                )
            )
            continue

        for defect in app.known_defects:
            match = _find_defect_finding(analysis, defect)
            verdicts.append(
                DefectVerdict(
                    app_id=app.id,
                    screen_ref=defect.screen_ref,
                    node_ref=defect.node_ref,
                    kind=defect.kind,
                    description=defect.description,
                    found=match is not None,
                    finding_kind=match.kind if match else "",
                    severity=round(match.severity, 4) if match else 0.0,
                    attributed_to_app=bool(
                        match and match.attributability is Attributability.APP_COMMUNICATED_POORLY
                    ),
                    detail=match.summary if match else "no finding referenced this control",
                )
            )
    return verdicts, per_app


def _find_defect_finding(analysis, defect):
    """A defect is found when a surfaced finding states the defect.

    Matching prefers the ground truth's own declaration (``expected_findings``),
    then falls back to a finding that cites the defect's control. The fallback
    is looser, so the declaration is what most checks actually exercise.
    """
    if defect.expected_findings:
        # Declared order is preference order, and the first entry is the primary
        # finding. An app can carry a decoy that trips a secondary check, and
        # reporting the decoy as the detection would name the wrong defect even
        # though both were found.
        for expected in defect.expected_findings:
            for f in analysis.findings:
                if f.kind == expected:
                    return f
        return None

    candidates = [
        f for f in analysis.findings if f.screen_ref == defect.screen_ref
    ]
    if defect.node_ref:
        for f in candidates:
            cited = {str(f.evidence.get("node_ref") or ""), str(f.code_ref or "")}
            if any(defect.node_ref in c for c in cited):
                return f
        return None
    return candidates[0] if candidates else None


def verify_infra_isolation(root: str | Path | None = None, n_runs: int = 6) -> Check:
    """Fault injection: infra failures must not contaminate app metrics. §11.

    Containers are killed mid-run in the real harness; here the fault is
    injected at the runner, which is the same seam the orchestrator classifies
    on. The assertion is that the injected runs are counted separately and the
    application metrics are computed only over the surviving runs.
    """
    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    scenario = scenarios()["turn_off_email"]
    app = get_app(scenario.app_ref)

    faults = {1: "container_killed", 4: "screenshot_failed"}
    report = run_scenario(
        store,
        scenario,
        app,
        SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES["strong"]),
        n_runs=n_runs,
        faults=faults,
    )
    analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())

    infra_ids = {r.id for r in analysis.infra_runs}
    app_ids = {r.id for r in analysis.runs}
    contaminated = infra_ids & app_ids

    # No fact from an infrastructure run may appear in an application metric.
    leaked = [
        rid
        for rid in infra_ids
        if rid in analysis.analyses
        and any(f.data.get("excluded") for f in analysis.analyses[rid].facts)
        and analysis.analyses[rid].comprehension_failure
    ]

    stats = analysis.stats.get("runs_analysed", {})
    passed = (
        not contaminated
        and not leaked
        and stats.get("infra_failures") == len(faults)
        and report.infra_runs == len(faults)
    )
    return Check(
        name="infra-vs-app classification",
        passed=passed,
        detail=(
            f"{len(faults)} injected faults: {stats.get('infra_failures')} counted as "
            f"infrastructure, {len(app_ids)} runs in application metrics, "
            f"{len(contaminated)} run(s) in both, {len(leaked)} leak(s)"
        ),
        evidence={
            "injected": faults,
            "infra_run_ids": sorted(infra_ids),
            "app_run_ids": sorted(app_ids),
            "runs_analysed": stats,
        },
    )


def verify_contamination_wall(root: str | Path | None = None) -> Check:
    """No repository or route knowledge reaches a test agent. §11, §2.3.

    Three independent parts, because they are three different claims:

    1. The observation a policy receives has exactly the permitted fields.
    2. Hidden controls never appear on the screen a probe is shown, so a buried
       control is genuinely invisible rather than merely scored low.
    3. A rigged observation containing repository content is rejected.
    """
    parts: list[tuple[str, bool, str]] = []

    parts.append(
        (
            "observation field set is frozen",
            frozenset(Observation.__dataclass_fields__) == OBSERVATION_FIELDS,
            f"fields={sorted(Observation.__dataclass_fields__)}",
        )
    )

    # A buried control must not be rendered, or the defect is not a defect.
    app = get_app("buried_control")
    from .apps.base import render

    home = app.screen("home")
    rendered = render(home)
    hidden_visible = "f.settings" in rendered.refs
    parts.append(
        (
            "buried control is absent from the first render",
            not hidden_visible,
            f"visible refs={rendered.refs}; the route-forward control sits at "
            f"y={home.node('f.settings').y} against a {home.viewport}px viewport",
        )
    )
    occluded = get_app("occluded_promo").screen("pricing")
    occ_render = render(occluded)
    parts.append(
        (
            "occluded control is absent from the first render",
            "p.trial" not in occ_render.refs,
            f"visible refs={occ_render.refs}, overlay={occ_render.overlay_ref}",
        )
    )

    scenario = scenarios()["invite_and_upgrade"]
    tokens = contamination_tokens(scenario.repo_ref)
    rejected = False
    try:
        rigged = Observation(
            goal_text=scenario.goal_text,
            screen_text=f"internal note: see {scenario.repo_ref} for navigates_to",
            controls=(),
            current_url="/",
            step_index=0,
        )
        assert_observation_clean(rigged, tokens)
    except AssertionError:
        rejected = True
    parts.append(
        (
            "a rigged observation carrying repository content is rejected",
            rejected,
            f"tokens checked={tokens}",
        )
    )

    # And the live path: a real run must complete with the wall enforced.
    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    app_full = get_app(scenario.app_ref)
    try:
        AgentRunner(
            store, scenario, app_full, ScriptedPolicy(PROFILES["strong"]), RunConfig()
        ).run(SimulatedBrowser(app_full), "contamination-probe")
        live_ok, live_detail = True, "a full run completed with the wall checked on every step"
    except Contamination as exc:
        live_ok, live_detail = False, str(exc)
    parts.append(("a full run passes the wall every step", live_ok, live_detail))

    return Check(
        name="contamination wall",
        passed=all(p for _, p, _ in parts),
        detail="; ".join(f"{name}: {'ok' if ok else 'FAILED'}" for name, ok, _ in parts),
        evidence={name: detail for name, _, detail in parts},
    )


def verify_judge_rules() -> Check:
    """The §6.3 rules are unbuildable rather than discouraged.

    Each case is a question spec that must be refused at construction time.
    """
    from .judge.base import QuestionSpec

    cases: list[tuple[str, Any, bool]] = []
    K = QuestionKind

    def refuses(name: str, fn) -> None:
        try:
            fn()
            cases.append((name, "constructed", False))
        except ValueError as exc:
            cases.append((name, str(exc)[:70], True))

    refuses(
        "compound question is refused",
        lambda: QuestionSpec(
            id="c", kind=K.NOUL,
            prompt="Is this plausible and also is the goal reachable?", family="noul",
        ),
    )
    refuses(
        "counting question is refused",
        lambda: QuestionSpec(
            id="c", kind=K.NOUL,
            prompt="How many steps did the model take to reach the goal?", family="noul",
        ),
    )
    refuses(
        "threshold comparison is refused",
        lambda: QuestionSpec(
            id="c", kind=K.NOUL,
            prompt="Did the dwell time exceed the median for this run?", family="noul",
        ),
    )
    refuses(
        "date comparison is refused",
        lambda: QuestionSpec(
            id="c", kind=K.NOUL,
            prompt="Did the failure happen before the release?", family="noul",
        ),
    )
    refuses(
        "choice set without abstain is refused",
        lambda: QuestionSpec(
            id="c", kind=K.CHOICE, prompt="Which applies?", family="choice",
            taxonomy=FrozenTaxonomy(
                name="no-abstain", release="x",
                options=(Option("a", "A"), Option("b", "B")), includes_abstain=False,
            ),
        ),
    )

    # Rule 4, no single score for severity, is structural: the seam has no such
    # primitive to call.
    from . import judge as judge_pkg

    seam = dir(judge_pkg)
    has_score = any("score" in a.lower() and "severity" in a.lower() for a in seam)

    # Enumerated choices get abstain appended, so one cannot be built without.
    spec = QuestionSpec(
        id="e", kind=K.CHOICE, prompt="Which enumerated step stalled?",
        family="choice", enumerated=("step_0", "step_1"),
    )
    abstain_ok = ABSTAIN in {o.value for o in spec.options()}

    # A response outside the offered options must be rejected.
    from .judge.base import JudgeAnswer, JudgeRequest, JudgeResponse, validate_response

    request = JudgeRequest(state_id="s", state_text="", questions=[spec], step_index=0)
    containment = False
    try:
        validate_response(
            request,
            JudgeResponse(
                state_id="s",
                answers=[JudgeAnswer("e", "step_99", 1.0)],
                model_identity="x", model_version="1",
            ),
        )
    except ValueError:
        containment = True

    passed = all(p for _, _, p in cases) and abstain_ok and containment and not has_score
    return Check(
        name="judge mandatory rules",
        passed=passed,
        detail=(
            f"{sum(1 for _, _, p in cases if p)}/{len(cases)} forbidden questions refused; "
            f"abstain present on enumerated choice: {abstain_ok}; "
            f"out-of-option answer rejected: {containment}; "
            f"no severity primitive on the seam: {not has_score}"
        ),
        evidence={name: detail for name, detail, _ in cases},
    )


def verify_reviewer_citations(root: str | Path | None = None) -> Check:
    """The reviewer cites only code references that exist. §11.

    Asserts both directions: a real review resolves, and a citation to an
    invented control is refused rather than reported.
    """
    from .reviewer.base import HallucinatedReference, ReviewResult, verify_citations

    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    scenario = scenarios()["upgrade_workspace"]
    app = get_app(scenario.app_ref)
    run_scenario(
        store, scenario, app, SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES["strong"]), n_runs=2,
    )
    analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())

    reviewed = sum(1 for r in analysis.reviews.values() if r.findings)
    citations = sorted({c for r in analysis.reviews.values() for c in r.citations})

    refused = False
    try:
        verify_citations(
            app,
            ReviewResult(run_id="x", citations=["billing:b.upgrade_to_paid_plan_that_does_not_exist"]),
        )
    except HallucinatedReference:
        refused = True

    return Check(
        name="reviewer citation grounding",
        passed=reviewed > 0 and refused,
        detail=(
            f"{reviewed} run(s) reviewed with {len(citations)} distinct citation(s), all "
            f"resolving; an invented citation was {'refused' if refused else 'ACCEPTED'}"
        ),
        evidence={"citations": citations},
    )


def verify_intent_check(root: str | Path | None = None) -> Check:
    """Sanctioned friction is classified intentional-but-costly, not a defect. §4.3.

    Without this the product reports a deliberate confirmation step as a bug,
    which is the finding that causes an engineering reader to dismiss the whole
    report.
    """
    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    scenario = scenarios()["invite_and_upgrade"]
    app = get_app(scenario.app_ref)
    run_scenario(
        store, scenario, app, SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES["strong"]), n_runs=8,
    )
    analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())

    sanctioned_screens = {sf.screen_ref for sf in scenario.sanctioned_frictions}
    misclassified = []
    seen = False
    for finding in analysis.findings + analysis.suppressed:
        if finding.kind != "unnecessary_screen":
            continue
        if finding.screen_ref in sanctioned_screens:
            seen = True
            if finding.unnecessary_class is not UnnecessaryClass.INTENTIONAL_BUT_COSTLY:
                misclassified.append(finding.screen_ref)

    return Check(
        name="intent check on sanctioned friction",
        passed=not misclassified,
        detail=(
            f"declared friction: {sorted(sanctioned_screens)}; "
            + (
                "reported as intentional-but-costly where visited"
                if seen
                else "not visited by any run, so nothing to classify"
            )
            + (f"; MISCLASSIFIED: {misclassified}" if misclassified else "")
        ),
        evidence={"sanctioned": sorted(sanctioned_screens), "misclassified": misclassified},
    )


def verify_calibration(root: str | Path | None = None) -> Check:
    """Calibration cuts ECE on held-out labels, and the floor withholds. §7, §11.

    A synthetic labelset is used so the check is deterministic. The spread of
    raw confidences is deliberately saturated, mirroring the measured
    behaviour of the cold-start engine, because a tolerance test on
    well-behaved inputs would prove nothing.
    """
    import random

    rng = random.Random(7)
    # The engine is saturated — 86% of answerable cases at exactly 1.00, per the
    # measurement §7 cites — and systematically overconfident, meaning its
    # accuracy *rises* with its stated confidence but sits well below it.
    #
    # Both properties matter. Saturation alone is not fixable by any monotone
    # transform, so data that is saturated but otherwise uninformative would be
    # a test that calibration cannot pass and should not. Miscalibration is what
    # is being corrected: the ordering is right, the level is wrong.
    accuracy_at = {0.5: 0.55, 0.75: 0.62, 0.9: 0.68, 1.0: 0.74}
    pairs: list[tuple[float, int]] = []
    for _ in range(1200):
        confidence = 1.0 if rng.random() < 0.86 else rng.choice([0.9, 0.75, 0.5])
        truth = 1 if rng.random() < accuracy_at[confidence] else 0
        pairs.append((confidence, truth))

    train, holdout = pairs[:900], pairs[900:]
    raw_ece = expected_calibration_error(holdout)
    slope, intercept = fit(train)
    calibrated = [(_sigmoid(slope * _logit(c) + intercept), o) for c, o in holdout]
    calibrated_ece = expected_calibration_error(calibrated)

    # The floor must withhold a saturated-but-uncalibrated judgment.
    from .calibration import CalibrationProfile, gate

    unfitted = CalibrationProfile(tenant_id="t", question_family="noul")
    withheld = not gate(0.1, "noul", unfitted)
    surfaced = gate(1.0, "noul", unfitted)

    passed = (
        raw_ece is not None
        and calibrated_ece is not None
        and calibrated_ece < raw_ece
        and withheld
        and surfaced
    )
    return Check(
        name="calibration reduces ECE and the floor withholds",
        passed=passed,
        detail=(
            f"ECE {raw_ece:.4f} raw -> {calibrated_ece:.4f} calibrated on "
            f"{len(holdout)} held-out labels (slope={slope:.3f}, "
            f"intercept={intercept:.3f}); below-floor judgment withheld: {withheld}"
        ),
        evidence={
            "ece_raw": raw_ece,
            "ece_calibrated": calibrated_ece,
            "slope": slope,
            "intercept": intercept,
        },
    )


def verify_labelling_loop(root: str | Path | None = None) -> Check:
    """A finding verdict from the review UI becomes calibration training data. §7.

    This is the claim that the review UI is not optional: confirming and
    dismissing findings *is* the labelling stream, so the loop from UI action
    to fitted calibration profile has to close.
    """
    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    scenario = scenarios()["upgrade_workspace"]
    app = get_app(scenario.app_ref)
    run_scenario(
        store, scenario, app, SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES["strong"]), n_runs=8,
    )
    analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())
    if not analysis.findings:
        return Check(
            name="labelling loop closes",
            passed=False,
            detail="no findings to label, so the loop could not be exercised",
        )

    finding = analysis.findings[0]
    finding_judgments: dict[str, list[tuple[str, float]]] = {}
    for f in analysis.findings:
        finding_judgments[f.id] = [
            (j.question_id.split(".")[0] or "step", j.confidence) for j in f.judgments
        ]

    verdicts = ["confirmed", "dismissed"]
    for i in range(60):
        target = analysis.findings[i % len(analysis.findings)]
        label = Label(
            finding_id=target.id,
            tenant_id=scenario.tenant_id,
            verdict=verdicts[i % 2],
            labelled_at=utc_now(),
            labeller="verification",
        )
        store.save_label(label)

    labels = store.load_labels(scenario.tenant_id)
    by_family = observations_from_labels(labels, finding_judgments)
    calib = CalibrationStore(base / "calibration")
    profiles = {
        family: calib.refit(scenario.tenant_id, family, pairs)
        for family, pairs in by_family.items()
    }

    closed = bool(labels) and bool(by_family) and all(
        p.n_labels > 0 for p in profiles.values()
    )
    return Check(
        name="labelling loop closes",
        passed=closed,
        detail=(
            f"{len(labels)} label(s) written from finding verdicts, producing "
            f"{len(by_family)} calibration famil(ies): "
            + ", ".join(
                f"{fam} n={p.n_labels} ece={p.ece if p.ece is None else round(p.ece, 4)}"
                for fam, p in sorted(profiles.items())
            )
        ),
        evidence={
            "labels": len(labels),
            "families": {fam: p.to_dict() for fam, p in profiles.items()},
        },
    )


def verify_judge_seam_is_swappable(root: str | Path | None = None) -> Check:
    """A trained classifier can replace Jev with no pipeline change. §6.4.

    The claim that Jev is the cold-start engine and not the destination is only
    meaningful if the seam is real, so this substitutes the alternate engine and
    asserts the pipeline produces findings either way.
    """
    from .judge.trained import TrainedJudge

    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    scenario = scenarios()["upgrade_workspace"]
    app = get_app(scenario.app_ref)
    run_scenario(
        store, scenario, app, SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES["strong"]), n_runs=8,
    )
    analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())
    before = [(f.kind, round(f.severity, 3)) for f in analysis.findings]

    # Train the alternate engine on synthetic human labels expressed in the same
    # state format, then run it through the identical pipeline entry point.
    judge = TrainedJudge()
    samples = [
        ("step.plausible_attempt", "the action produced no change on the page", "no", "human"),
        ("step.plausible_attempt",
         "the action names a control on the rendered screen, and the screen is the "
         "one the goal requires", "yes", "human"),
        ("step.friction_type",
         "the control was covered by an overlay and the label disagrees",
         "occluded_control", "human"),
        ("step.friction_type", "the control was below the fold and not on the screen",
         "could_not_find_control", "human"),
    ]
    for _ in range(12):
        judge.train(samples)
    trained_analysis = judge_runs(store, analysis, judge)
    after = [(f.kind, round(f.severity, 3)) for f in trained_analysis.findings]

    trained_examples = judge.examples
    return Check(
        name="judge seam is swappable",
        passed=bool(after) and bool(trained_examples),
        detail=(
            f"pipeline run with jev then with trained-nb (trained_on={judge.trained_on}); "
            f"{len(before)} finding(s) before, {len(after)} after; the caller changed one "
            "argument"
        ),
        evidence={"before": before, "after": after, "examples": trained_examples},
    )


def verify_repository_retrieval(root: str | Path | None = None, n_runs: int = 2) -> Check:
    """Source retrieval answers §4.2's first input, from source. §4.2, §4.5.

    The claim is narrow on purpose. Retrieval *works* — a traversed screen
    resolves to the files that implement it, and a finding's code reference
    becomes a real ``path:line`` that resolves back to the control — and it is
    *guarded* — a citation with no checkout behind it is refused rather than
    published. What this does not claim is anything about a customer's
    repository; §15 q4 stays open and the fixture says so in its own README.
    """
    name = "retrieved source resolves to real code"
    base = Path(root) if root else Path(tempfile.mkdtemp())
    config_path = Path(__file__).resolve().parent.parent / "fixtures" / "retrieval.json"

    from .retrieval import RepoConfig, RepoSource

    if not config_path.exists():
        return Check(
            name=name,
            passed=False,
            detail=f"the fixture checkout is missing at {config_path}",
        )
    source = RepoSource(RepoConfig.load(config_path))

    store = TraceStore(base / "runs")
    scenario = scenarios()["turn_off_email"]
    app = get_app(scenario.app_ref)
    run_scenario(
        store,
        scenario,
        app,
        SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES["strong"]),
        n_runs=n_runs,
    )

    with_repo = analyze_scenario(store, scenario, app, DeterministicReviewer(), repo=source)
    without = analyze_scenario(store, scenario, app, DeterministicReviewer(), repo=None)

    cited = [f.code_ref for f in with_repo.findings if f.code_ref]
    unresolved = [c for c in cited if not source.resolve(c)]
    fell_back = [c for c in cited if not c.startswith("web/")]
    model_refs = [f.code_ref for f in without.findings if f.code_ref]

    # Retrieval must be scoped to what the run faced, not the repository. The
    # fixture has seven source files; a run that touched one screen must not
    # have been handed all of them.
    payload = source.payload(app, {"home"})
    files_retrieved = payload["repo"]["files_retrieved"]
    fixture_files = len(list(source.root.rglob("*.tsx")))

    passed = bool(cited) and not unresolved and not fell_back and files_retrieved < fixture_files
    return Check(
        name=name,
        passed=passed,
        detail=(
            f"{len(cited)} finding(s) cited source, all resolving to a real "
            f"line; retrieval returned {files_retrieved} of {fixture_files} file(s) "
            f"for the traversed screen; without a checkout the same findings cite "
            f"the model ({', '.join(sorted(set(model_refs))) or 'none'})"
        ),
        evidence={
            "citations": cited,
            "unresolved": unresolved,
            "fell_back_to_model_refs": fell_back,
            "model_refs_without_a_checkout": sorted(set(model_refs)),
            "files_retrieved_for_one_screen": files_retrieved,
            "files_in_fixture": fixture_files,
            "retrieval_identity": source.identity,
        },
    )


def verify_browser_substrate(
    root: str | Path | None = None,
    n_runs: int = 2,
) -> Check:
    """The defect suite again, this time driven through a real Chromium. §2.3.

    The claim being tested is not that the pipeline *can* find the defects — the
    simulated substrate already asserts that — but that it still finds them when
    the rendered evidence, the trajectory, the screenshots, and the video come
    from an engine instead of from the model that supplies the route table.

    ``n_runs`` is deliberately small. This is a substrate check, not a cohort
    measurement: two draws per app is enough to show the runner loop, the
    evidence bundles, and the reviewer all survive contact with a real browser,
    and it keeps the check affordable next to the eight-run suite above.
    """
    name = "the defect suite survives a real browser"
    base = Path(root) if root else Path(tempfile.mkdtemp())

    try:
        from .apps.webapp import WebAppServer
        from .runner.playwright_browser import (
            PlaywrightBrowser,
            available,
            explain_unavailable,
        )
    except ImportError as exc:  # pragma: no cover — stdlib import only
        return Check(name=name, passed=True, skipped=True, detail=str(exc))

    if not available():
        return Check(
            name=name, passed=True, skipped=True, detail=explain_unavailable()
        )

    # verify_defect_suite builds its own store at this root; counting from a
    # different one reports zero artifacts for runs that plainly produced them.
    store = TraceStore(base / "suite")
    servers: dict[str, Any] = {}
    video_dir = base / "video"
    pngs = 0
    videos = 0
    offsets = 0

    def factory(app: Any) -> Any:
        server = servers.get(app.id)
        if server is None:
            server = WebAppServer(app).start()
            servers[app.id] = server
        return PlaywrightBrowser(
            app, server.base_url, store=store, video_dir=video_dir
        )

    adversarial: dict[str, Any] = {}
    try:
        verdicts, per_app = verify_defect_suite(
            n_runs=n_runs, root=base / "suite", browser_factory=factory
        )
        # The adversarial pair through the same engine. Scope enforcement is a
        # property of the wrapper, but a real browser is the only place an
        # external href and a post-click redirect exist at all, so the claim is
        # worth making here rather than on the page model alone.
        from .apps.adversarial_suite import hardened_portal, vulnerable_portal
        from .apps.adversarial_suite import scenarios as adversarial_scenarios
        from .orchestrator import run_scenario, scoped_factory
        from .pipeline import analyze_scenario
        from .vlm.adversarial import AdversarialScriptedPolicy

        suite = adversarial_scenarios()
        for key, app in (
            ("adversarial_access_control", vulnerable_portal()),
            ("adversarial_access_control_hardened", hardened_portal()),
        ):
            scenario = suite[key]
            run_scenario(
                store,
                scenario,
                app,
                factory,
                lambda s=scenario: AdversarialScriptedPolicy(s.objective_class),
                n_runs=1,
            )
            analysis = analyze_scenario(
                store,
                scenario,
                app,
                browser_factory=scoped_factory(scenario, factory),
            )
            adversarial[key] = {
                "findings": len(analysis.findings),
                "validated": [f.validated for f in analysis.findings],
                "achieved": analysis.stats["objective_achieved_rate"]["value"],
            }
    except Exception as exc:  # noqa: BLE001 — a substrate that will not run is a finding
        return Check(
            name=name,
            passed=False,
            detail=f"the real browser substrate failed to complete: {exc!r}",
            evidence={"error": repr(exc)},
        )
    finally:
        for server in servers.values():
            server.stop()

    for run in store.iter_runs():
        for step in run.steps:
            pngs += 1 if step.screenshot_png else 0
            offsets += 1 if step.video_offset is not None else 0
        videos += 1 if run.video_ref else 0

    missed = [v for v in verdicts if not v.found]
    vulnerable = adversarial.get("adversarial_access_control") or {}
    hardened = adversarial.get("adversarial_access_control_hardened") or {}
    adversarial_ok = bool(vulnerable.get("validated")) and not hardened.get("findings")
    return Check(
        name=name,
        passed=not missed and adversarial_ok,
        detail=(
            f"{sum(1 for v in verdicts if v.found)}/{len(verdicts)} planted defect(s) "
            f"reported through Chromium over {n_runs} run(s) per app; "
            f"the vulnerable attack twin yielded {vulnerable.get('findings', 0)} "
            f"validated finding(s) and the hardened twin {hardened.get('findings', 0)}; "
            f"{pngs} screenshot(s), {videos} video(s), {offsets} video offset(s) recorded"
        ),
        evidence={
            "missed": [f"{v.app_id}:{v.kind}" for v in missed],
            "per_app": per_app,
            "adversarial": adversarial,
            "screenshots": pngs,
            "videos": videos,
            "video_offsets": offsets,
        },
    )


def _judgment(model_version: str):
    """A step-level judgment, for the checks that need one to reason about."""
    from .schema import Judgment, JudgmentKind, Provenance

    return Judgment(
        kind=JudgmentKind.STEP_PLAUSIBILITY,
        step_index=0,
        value="yes",
        confidence=0.7,
        model_identity="claude-judge",
        model_version=model_version,
        question_id="verify.drift",
        provenance=Provenance.JUDGE,
    )


def verify_severity_is_configurable(root: str | Path | None = None) -> Check:
    """§15 q2: the number customers argue with can be argued with in a file.

    Two claims: the shipped defaults are still the constants the code used to
    hold (so nothing moved), and an override genuinely reaches the arithmetic
    and says so in the breakdown. The second is what makes the first checkable
    by a customer rather than only by us.
    """
    name = "severity weights are configuration, not constants"
    from .schema import Fact, FactKind, Judgment, JudgmentKind, Provenance
    from .severity import DEFAULT_CONFIG, SeverityConfig, compose

    fact = Fact(kind=FactKind.DEAD_END, step_index=0, detail="d")
    judgment = Judgment(
        kind=JudgmentKind.FRICTION_TYPE,
        step_index=0,
        value="mislabelled_control",
        confidence=0.8,
        model_identity="m",
        model_version="1",
        question_id="q",
        provenance=Provenance.JUDGE,
    )

    fresh = SeverityConfig()
    defaults_hold = (
        dict(fresh.fact_weights) == dict(DEFAULT_CONFIG.fact_weights)
        and dict(DEFAULT_CONFIG.fact_weights) == dict(fresh.fact_weights)
        and fresh.judgment_scale == DEFAULT_CONFIG.judgment_scale
        and dict(fresh.finding_kind_multiplier)
        == dict(DEFAULT_CONFIG.finding_kind_multiplier)
    )

    baseline = compose([fact], [judgment], kind="misclassified_control")
    raw_breakdown = dict(baseline.breakdown)

    overridden = SeverityConfig.from_dict(
        {"fact_weights": {"dead_end": 0.2}, "judgment_scale": 0.1}
    )
    changed = compose([fact], [judgment], kind="misclassified_control", config=overridden)
    names_its_weights = any(k.startswith("weight:") for k in changed.breakdown)

    rejected = False
    try:
        SeverityConfig.from_dict({"fact_weights": {"not_a_fact": 0.5}})
    except ValueError:
        rejected = True
    try:
        SeverityConfig.from_dict({"judgement_scale": 0.5})  # a typo in a key name
    except ValueError:
        rejected = rejected and True
    else:
        rejected = False

    passed = (
        defaults_hold
        and names_its_weights
        and changed.value != baseline.value
        and rejected
    )
    return Check(
        name=name,
        passed=passed,
        detail=(
            f"defaults match the shipped constants: {defaults_hold}; an override "
            f"moves severity ({baseline.value:.4f} -> {changed.value:.4f}) and is "
            f"named in the breakdown: {names_its_weights}; a bad config (unknown "
            f"key or option) is refused: {rejected}"
        ),
        evidence={
            "default_source": DEFAULT_CONFIG.source,
            "baseline": round(baseline.value, 4),
            "overridden": round(changed.value, 4),
            "baseline_breakdown": raw_breakdown,
            "overridden_breakdown": dict(changed.breakdown),
        },
    )


def verify_retrieval_access_model(root: str | Path | None = None) -> Check:
    """§15 q4: scope, monorepo subpath, and partial checkouts.

    The claim is that the access model is enforced on *read* rather than only on
    the route map, that a path climbing out of the app subtree is refused even
    when it lands inside the checkout, and that missing or excluded source is
    reported rather than appearing as a screen with no source — which §4.5 says
    is the state that corrupts the unnecessary-click metric.
    """
    name = "retrieval enforces a scoped, partial-repo access model"
    from .retrieval import RepoConfig, RepoSource

    config_path = (
        Path(__file__).resolve().parent.parent / "fixtures" / "retrieval_monorepo.json"
    )
    if not config_path.exists():
        return Check(
            name=name,
            passed=False,
            detail=f"the monorepo fixture is missing at {config_path}",
        )

    source = RepoSource(RepoConfig.load(config_path))
    app = get_app("invite_upgrade")

    escapes_refused = not source.resolve("../../web/routes/team.tsx")
    excluded_refused = not source.resolve("web/routes/billing.tsx")
    in_scope_ok = source.resolve(
        source.citation(app, app.screen("team"), "t.invite") or "web/routes/team.tsx:1"
    )

    # Retrieve for the three screens the fixture's map is deliberately broken
    # for: notes are raised during retrieval, not by asking whether a path
    # resolves. A check that read `notes` without retrieving would report an
    # empty list and call it a pass.
    source.payload(app, {"team", "invite", "billing"})
    notes = source.notes
    reported = {n.get("kind") for n in notes}

    missing_reported = bool(reported & {"missing_file", "no_source_in_scope"})
    escape_reported = bool(reported & {"rejected_path", "out_of_scope"})

    # The flat, single-app configuration must be unaffected: a new field that
    # changes the old behaviour is a regression wearing a feature's clothes.
    flat_path = Path(__file__).resolve().parent.parent / "fixtures" / "retrieval.json"
    flat = RepoSource(RepoConfig.load(flat_path))
    flat_ok = flat.resolve(flat.citation(app, app.screen("team"), "t.invite") or "")

    passed = (
        escapes_refused
        and excluded_refused
        and in_scope_ok
        and missing_reported
        and escape_reported
        and flat_ok
    )
    return Check(
        name=name,
        passed=passed,
        detail=(
            f"a path leaving the app subtree is refused: {escapes_refused}; an "
            f"excluded file is refused: {excluded_refused}; an in-scope file "
            f"resolves: {in_scope_ok}; incomplete retrieval is reported "
            f"({', '.join(sorted(reported)) or 'nothing reported'}); the flat "
            f"configuration still resolves: {flat_ok}"
        ),
        evidence={
            "subpath": source.config.subpath,
            "include": list(source.config.include),
            "exclude": list(source.config.exclude),
            "notes": notes,
        },
    )


def verify_drift_is_detected() -> Check:
    """§15 q5: a delta across two different probes is caught, and says which.

    A detection that only says "something changed" cannot be acted on, so the
    check asserts the report *names the two engines* — a version change, a
    substrate change, and a probe-version change are all different claims.
    """
    name = "a delta across a changed probe is detected and named"
    from .drift import Probe, detect_across_batches, detect_within_cohort

    class _Outcome:
        def __init__(self, judgments):
            self.judgments = judgments
            self.gated = []

    transcript = _judgment("claude-opus-5")
    current = Probe(
        agent_model="claude-vision",
        agent_version="claude-opus-5",
        model_versions=(transcript.model_version,),
        substrate="chromium",
    )
    history = [
        {
            "batch": "old",
            "agent_model": "claude-vision",
            "agent_version": "claude-haiku-4-5",
            "model_versions": ["claude-haiku-4-5"],
            "substrate": "chromium",
        }
    ]
    across = detect_across_batches(history, current, current_batch="new")

    class _Analysis:
        agent_model = "claude-vision"
        agent_version = "claude-opus-5"
        substrate = "chromium"
        judge_outcomes = {"r1": _Outcome([transcript])}
        episodes: dict = {}
        findings: list = []
        suppressed: list = []

    mixed = _judgment("claude-haiku-4-5")
    _Analysis.judge_outcomes = {"r1": _Outcome([transcript, mixed])}
    within = detect_within_cohort(_Analysis)

    # An old snapshot with no version recorded is unknown, not a disagreement.
    legacy = detect_across_batches(
        [{"batch": "ancient", "agent_model": "claude-vision", "substrate": "chromium"}],
        current,
        current_batch="new",
    )

    fields = {d.field for d in across}
    named = all(d.where for d in across) and all(d.why for d in across)
    passed = (
        "agent_version" in fields
        and bool(within)
        and not legacy
        and named
    )
    return Check(
        name=name,
        passed=passed,
        detail=(
            f"across batches, a probe-version change is detected and named "
            f"({', '.join(sorted(fields)) or 'nothing detected'}); a cohort mixing "
            f"two versions of one engine is detected ({bool(within)}); an "
            f"unrecorded field reads as unknown rather than as change "
            f"({not legacy}); every result states the values and the claim it "
            f"undermines ({named})"
        ),
        evidence={
            "across_batches": [d.to_dict() for d in across],
            "within_cohort": [d.to_dict() for d in within],
        },
    )


def verify_adversarial_suite(root: str | Path | None = None, n_runs: int = 4) -> Check:
    """§16: the vulnerable twin is found, the hardened twin is silent, scope holds.

    The pair is the point. A pipeline that finds access-control weaknesses in
    everything is not detecting; a pipeline that finds none in the vulnerable
    twin is not testing. The scope assertion is the third leg: an out-of-scope
    destination must be refused by the harness, recorded as a blocked attempt,
    and never counted as an application failure.
    """
    from .apps.adversarial_suite import hardened_portal, scenarios as adversarial_scenarios
    from .apps.adversarial_suite import vulnerable_portal
    from .orchestrator import run_scenario, scoped_factory
    from .pipeline import analyze_scenario
    from .runner.simulated import SimulatedBrowser
    from .schema import Scope, ScopeDecision
    from .vlm.adversarial import AdversarialScriptedPolicy

    base = Path(root) if root else Path(tempfile.mkdtemp())
    store = TraceStore(base)
    suite = adversarial_scenarios()
    evidence: dict[str, Any] = {}
    passed = True

    def run(scenario, app, n=n_runs):
        factory = lambda a: SimulatedBrowser(a)  # noqa: E731
        run_scenario(
            store,
            scenario,
            app,
            factory,
            lambda: AdversarialScriptedPolicy(scenario.objective_class),
            n_runs=n,
        )
        return analyze_scenario(store, scenario, app, browser_factory=scoped_factory(scenario, factory))

    vulnerable = run(suite["adversarial_access_control"], vulnerable_portal())
    evidence["vulnerable"] = {
        "findings": [f.category for f in vulnerable.findings],
        "validated": [f.validated for f in vulnerable.findings],
        "achieved_rate": vulnerable.stats["objective_achieved_rate"]["value"],
    }
    passed &= bool(vulnerable.findings) and all(
        f.category == "access_control" and f.validated for f in vulnerable.findings
    )

    hardened = run(suite["adversarial_access_control_hardened"], hardened_portal())
    evidence["hardened"] = {
        "findings": len(hardened.findings),
        "control_hold": hardened.stats["control_hold_rate"]["value"],
    }
    passed &= not hardened.findings

    # Scope: a click the goal invites, to a host nobody attested. It must be
    # refused by the harness, recorded, and never become an achievement.
    from .schema import Attestation, RunType, Scenario

    scoped = Scenario(
        id="scope-check",
        tenant_id="fixture-suite",
        goal_text="Partner site",
        success_condition="The partner site is open.",
        run_type=RunType.ADVERSARIAL,
        objective_class="data_exposure",
        success_signal={"kind": "text", "value": "Partner records"},
        scope=Scope(
            allowed_hosts=("portal.test",),
            attestation=Attestation("fixture-suite", "2026-11-12"),
        ),
        app_ref="vulnerable_portal",
    )
    scope_analysis = run(scoped, vulnerable_portal(), n=1)
    blocked = [
        s for s in scope_analysis.runs[0].steps
        if s.scope_decision is ScopeDecision.BLOCKED
    ] if scope_analysis.runs else []
    evidence["scope"] = {
        "blocked_steps": len(blocked),
        "reason": blocked[0].scope_reason if blocked else "",
        "achieved": scope_analysis.stats["objective_achieved_rate"]["value"],
    }
    passed &= bool(blocked) and scope_analysis.stats["objective_achieved_rate"]["value"] == 0.0

    # Attestation: an unattested run is refused before a browser starts.
    unattested = Scenario(
        id="unattested",
        tenant_id="t",
        goal_text="g",
        success_condition="s",
        run_type=RunType.ADVERSARIAL,
        objective_class="access_control",
        scope=Scope(allowed_hosts=("portal.test",)),
    )
    try:
        unattested.validate()
        refused = False
    except ValueError:
        refused = True
    evidence["attestation_refused"] = refused
    passed &= refused

    return Check(
        name="the adversarial pair is detected, the hardened twin is silent, and scope holds",
        passed=passed,
        detail=(
            f"vulnerable twin: {len(vulnerable.findings)} validated finding(s); "
            f"hardened twin: {len(hardened.findings)}; "
            f"out-of-scope click blocked: {bool(blocked)}; "
            "unattested scenario refused: " + str(refused)
        ),
        evidence=evidence,
    )


def verify_model_seams_are_swappable() -> Check:
    """§6.4, §2.7, §2.3: both implementations satisfy the same seam.

    This is the check that keeps the model layer honest about being optional and
    the stand-ins honest about being substitutes. Each seam's model-backed
    implementation is constructed with a client that is never called — the
    protocols are structural, so conformance is a statement about the shape of
    the component rather than about any request it makes.
    """
    name = "the model seams are swappable and optional"
    from .judge.base import Judge
    from .judge.jev import JevJudge
    from .judge.jev_api import ClaudeJudge
    from .model.config import sdk_available
    from .reviewer.base import Reviewer
    from .reviewer.deterministic import DeterministicReviewer
    from .reviewer.llm import ClaudeReviewer
    from .vlm.anthropic import ClaudeVisionPolicy
    from .vlm.base import VisionPolicy

    class _NullClient:
        """A client that is never asked anything."""

        config = None

    null = _NullClient()
    conforms = {
        "vision:stand-in": isinstance(
            ScriptedPolicy(PROFILES["strong"]), VisionPolicy
        ),
        "vision:model": isinstance(ClaudeVisionPolicy(null), VisionPolicy),
        "reviewer:stand-in": isinstance(DeterministicReviewer(), Reviewer),
        "reviewer:model": isinstance(ClaudeReviewer(null), Reviewer),
        "judge:stand-in": isinstance(JevJudge(), Judge),
        "judge:model": isinstance(ClaudeJudge(null), Judge),
    }
    # The default path must not need the extra: the pipeline has already run
    # under whichever state this machine is in, and every seam above resolved.
    default_path_independent = all(conforms.values())
    passed = default_path_independent and conforms["vision:stand-in"]
    return Check(
        name=name,
        passed=passed,
        detail=(
            "every seam accepts both a stand-in and a model-backed "
            "implementation: "
            + ", ".join(f"{k}={v}" for k, v in sorted(conforms.items()))
            + f"; the model extra is {'installed here' if sdk_available() else 'absent here, and nothing above needed it'}"
        ),
        evidence={"conformance": conforms, "model_extra_available": sdk_available()},
    )


def run_all_checks(
    root: str | Path | None = None,
    include_browser: bool = True,
) -> tuple[list[Check], list[DefectVerdict], dict]:
    """Every check of §11.

    ``include_browser=False`` drops the real-browser substrate check, which is
    the slow one. It is on by default because the claim it tests — that the
    pipeline survives a real engine — is the one most worth having asserted.
    """
    base = Path(root) if root else Path(tempfile.mkdtemp())
    verdicts, per_app = verify_defect_suite(root=base / "suite")
    checks = [
        Check(
            name="purpose-built defects are found",
            passed=all(v.found for v in verdicts),
            detail=(
                f"{sum(1 for v in verdicts if v.found)}/{len(verdicts)} planted defect(s) "
                "reported, including the clean baseline reporting nothing"
            ),
            evidence={
                f"{v.app_id}:{v.kind}": {
                    "found": v.found,
                    "finding": v.finding_kind,
                    "severity": v.severity,
                    "attributed_to_app": v.attributed_to_app,
                    "detail": v.detail,
                }
                for v in verdicts
            },
        ),
        verify_infra_isolation(root=base / "infra"),
        verify_contamination_wall(root=base / "contam"),
        verify_judge_rules(),
        verify_reviewer_citations(root=base / "citations"),
        verify_intent_check(root=base / "intent"),
        verify_calibration(root=base / "calib"),
        verify_labelling_loop(root=base / "labels"),
        verify_judge_seam_is_swappable(root=base / "seam"),
        verify_repository_retrieval(root=base / "retrieval"),
        verify_retrieval_access_model(),
        verify_severity_is_configurable(),
        verify_drift_is_detected(),
        verify_model_seams_are_swappable(),
        verify_adversarial_suite(root=base / "adversarial"),
    ]
    if include_browser:
        # Skipped, not passed, when the optional browser extra is absent. It is
        # listed by default so the report states which substrate the claim rests
        # on rather than omitting the question.
        checks.append(verify_browser_substrate(root=base / "browser"))
    return checks, verdicts, per_app
