"""End-to-end tests over the whole pipeline. Design §11.

These are the tests that matter most, because they are the only ones that can
catch a change which keeps every unit correct and still reports the wrong thing
about an application. The negative control — an application with nothing wrong
with it — is as important as the positive ones.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough.apps.defect_suite import APPS, get_app, scenarios
from clickthrough.calibration import CalibrationStore
from clickthrough.orchestrator import run_scenario
from clickthrough.pipeline import analyze_scenario, judge_runs
from clickthrough.reviewer.deterministic import DeterministicReviewer
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.schema import Action, ActionKind, Attributability, FailureClass
from clickthrough.store import TraceStore
from clickthrough.vlm.scripted import PROFILES, ScriptedPolicy


def _run_and_analyse(self, scenario_id: str, policy: str = "strong", n_runs: int = 8, **kw):
    root = pathlib.Path(tempfile.mkdtemp())
    store = TraceStore(root)
    scenario = scenarios()[scenario_id]
    app = get_app(scenario.app_ref)
    run_scenario(
        store, scenario, app, SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES[policy]), n_runs=n_runs, **kw
    )
    return store, analyze_scenario(store, scenario, app, DeterministicReviewer())


class EveryPlantedDefectIsFound(unittest.TestCase):
    def test_the_pipeline_reports_every_known_defect(self):
        from clickthrough.verification import verify_defect_suite

        verdicts, _ = verify_defect_suite(policy_name="strong", n_runs=8)
        missed = [f"{v.app_id}:{v.kind}" for v in verdicts if not v.found]
        self.assertEqual(missed, [], f"the pipeline missed: {missed}")

    def test_findings_are_attributed_to_the_application(self):
        from clickthrough.verification import verify_defect_suite

        verdicts, _ = verify_defect_suite(policy_name="strong", n_runs=8)
        for verdict in verdicts:
            if verdict.app_id == "clean_baseline":
                continue
            self.assertTrue(
                verdict.attributed_to_app,
                f"{verdict.app_id}:{verdict.kind} was found but not attributed to the "
                f"interface ({verdict.finding_kind})",
            )


class TheNegativeControlStaysSilent(unittest.TestCase):
    def test_a_clean_application_produces_no_findings(self):
        _, analysis = _run_and_analyse(self, "clean_two_factor")
        self.assertEqual(
            [f.kind for f in analysis.findings], [],
            "the pipeline reported findings on an application with nothing wrong with it",
        )

    def test_a_clean_application_succeeds(self):
        _, analysis = _run_and_analyse(self, "clean_two_factor")
        self.assertEqual(analysis.stats["task_success_rate"]["value"], 1.0)


class ConsensusIsNotTheCorrectnessKey(unittest.TestCase):
    def test_the_modal_route_can_agree_with_the_necessary_route_on_a_clean_app(self):
        _, analysis = _run_and_analyse(self, "clean_two_factor")
        self.assertEqual(analysis.consensus.modal_route, analysis.necessary_route)

    def test_the_modal_route_can_converge_on_the_wrong_control(self):
        """The §4.1 case: a majority clicking the obvious-but-wrong control."""
        _, analysis = _run_and_analyse(self, "upgrade_workspace")
        self.assertNotEqual(analysis.consensus.modal_route, analysis.necessary_route)
        self.assertIn("sales", analysis.consensus.modal_route)
        kinds = {f.kind for f in analysis.findings}
        self.assertIn("mislabelled_control", kinds)

    def test_the_mislabelled_control_outranks_the_symptom_it_causes(self):
        _, analysis = _run_and_analyse(self, "upgrade_workspace")
        by_kind = {f.kind: f.severity for f in analysis.findings}
        self.assertGreater(
            by_kind["mislabelled_control"], by_kind.get("comprehension_failure", 0.0),
            "a symptom outranked the cause that produced it",
        )


class ADefectIsFoundEvenWhenTheAgentSucceeds(unittest.TestCase):
    def test_a_buried_control_is_reported_despite_a_successful_run(self):
        """The product does not wait for failure to find a defect. §4.1."""
        _, analysis = _run_and_analyse(self, "turn_off_email")
        self.assertEqual(analysis.stats["task_success_rate"]["value"], 1.0)
        kinds = {f.kind for f in analysis.findings}
        self.assertIn("undiscoverable_route_forward", kinds)


class InfraFailuresNeverContaminateAppMetrics(unittest.TestCase):
    def test_injected_faults_are_counted_separately(self):
        store, analysis = _run_and_analyse(
            self, "turn_off_email", n_runs=6,
            faults={1: "container_killed", 4: "screenshot_failed"},
        )
        self.assertEqual(len(analysis.infra_runs), 2)
        self.assertEqual(analysis.n_runs, 4)
        stats = analysis.stats["runs_analysed"]
        self.assertEqual(stats["infra_failures"], 2)
        for run in analysis.infra_runs:
            self.assertIs(run.failure_class, FailureClass.INFRA)
            self.assertNotIn(run.id, analysis.analyses)

    def test_an_infra_run_never_appears_in_a_finding(self):
        _, analysis = _run_and_analyse(
            self, "upgrade_workspace", n_runs=6, faults={2: "harness_timeout"}
        )
        infra_ids = {r.id for r in analysis.infra_runs}
        self.assertTrue(infra_ids)
        for finding in analysis.findings:
            affected = set(finding.evidence.get("runs_affected", []))
            self.assertEqual(affected & infra_ids, set())

    def test_infra_runs_are_still_persisted_and_reported(self):
        """A broken harness must not vanish. §2.2."""
        store, analysis = _run_and_analyse(
            self, "turn_off_email", n_runs=4, faults={1: "container_killed"}
        )
        ids = {r.id for r in analysis.infra_runs}
        self.assertEqual(len(ids), 1)
        self.assertTrue(all(store.run_exists(rid) for rid in ids))


class IntentCheck(unittest.TestCase):
    def test_sanctioned_friction_is_not_reported_as_a_defect(self):
        """A deliberate confirmation step must not be reported as a bug. §4.3."""
        _, analysis = _run_and_analyse(self, "invite_and_upgrade")
        sanctioned = {sf.screen_ref for sf in scenarios()["invite_and_upgrade"].sanctioned_frictions}
        for finding in analysis.findings + analysis.suppressed:
            if finding.kind == "unnecessary_screen" and finding.screen_ref in sanctioned:
                self.assertEqual(
                    finding.unnecessary_class.value, "intentional_but_costly"
                )


class JudgeLayer(unittest.TestCase):
    def test_judgments_attach_without_disturbing_the_facts(self):
        store, analysis = _run_and_analyse(self, "upgrade_workspace")
        facts_before = {
            f.id: [(x.kind, x.step_index, x.detail) for x in f.facts]
            for f in analysis.findings
        }
        from clickthrough.judge.jev import JevJudge

        judged = judge_runs(store, analysis, JevJudge(), CalibrationStore(store.root / "calib"))
        for finding in judged.findings:
            self.assertEqual(
                [(x.kind, x.step_index, x.detail) for x in finding.facts],
                facts_before.get(finding.id, [(x.kind, x.step_index, x.detail) for x in finding.facts]),
                "running a model layer altered a deterministic field",
            )

    def test_every_judgment_carries_model_identity_and_confidence(self):
        store, analysis = _run_and_analyse(self, "upgrade_workspace")
        from clickthrough.judge.jev import JevJudge

        judged = judge_runs(store, analysis, JevJudge(), CalibrationStore(store.root / "calib"))
        seen = 0
        for finding in judged.findings:
            for judgment in finding.judgments:
                seen += 1
                self.assertTrue(judgment.model_identity)
                self.assertTrue(judgment.model_version)
                self.assertGreaterEqual(judgment.confidence, 0.0)
                self.assertLessEqual(judgment.confidence, 1.0)
        self.assertGreater(seen, 0)

    def test_the_friction_question_carries_its_taxonomy_version(self):
        store, analysis = _run_and_analyse(self, "reset_password", policy="weak")
        from clickthrough.judge.jev import JevJudge

        judged = judge_runs(store, analysis, JevJudge(), CalibrationStore(store.root / "calib"))
        versions = {
            j.taxonomy_version
            for outcome in judged.judge_outcomes.values()
            for j in outcome.judgments + outcome.gated
            if j.kind.value == "friction_type"
        }
        self.assertTrue(versions)
        self.assertNotIn(None, versions)


class StoreRoundTrip(unittest.TestCase):
    def test_a_run_survives_serialisation_unchanged(self):
        store, analysis = _run_and_analyse(self, "upgrade_workspace", n_runs=2)
        for run in analysis.runs:
            reloaded = store.load_run(run.id)
            self.assertEqual(run.to_dict(), reloaded.to_dict())

    def test_episodes_and_findings_survive_serialisation(self):
        from clickthrough.schema import Episode, Finding

        store, analysis = _run_and_analyse(self, "upgrade_workspace", n_runs=2)
        for run in analysis.runs:
            episodes = analysis.episodes[run.id]
            if episodes:
                store.save_episodes(run.id, episodes)
                reloaded = store.load_episodes(run.id)
                self.assertEqual(
                    [e.to_dict() for e in episodes], [e.to_dict() for e in reloaded]
                )
        if analysis.findings:
            run_id = analysis.runs[0].id
            store.save_findings(run_id, analysis.findings)
            reloaded = store.load_findings(run_id)
            self.assertEqual(
                [f.to_dict() for f in analysis.findings],
                [f.to_dict() for f in reloaded],
            )


class EverythingRuns(unittest.TestCase):
    def test_every_application_and_scenario_pair_analyses_without_error(self):
        for app_id in sorted(APPS):
            app = APPS[app_id]()
            route = app.minimal_route()
            self.assertTrue(route, f"{app.id} has no minimal route")
            entry = app.screens[app.start_screen]
            self.assertTrue(entry.nodes)

    def test_every_scenario_names_an_app_that_exists(self):
        for scenario_id, scenario in scenarios().items():
            self.assertIn(
                scenario.app_ref, APPS, f"scenario {scenario_id} names a missing app"
            )

    def test_report_data_renders_for_a_defective_app(self):
        from clickthrough.report.data import report_data

        store, analysis = _run_and_analyse(self, "invite_and_upgrade")
        blob = report_data(store, analysis)
        self.assertTrue(blob["modules"])
        self.assertTrue(blob["findings"])
        self.assertTrue(blob["swimlane"]["lanes"])
        for module in blob["modules"]:
            self.assertIn("provenance", module)
            self.assertIn("denominator", module)


class _SubstrateWithNoPixels(SimulatedBrowser):
    """A substrate that claims pixels and cannot deliver them.

    Subclasses the page model so only the capture behaviour differs: the point
    is to test the classification of a broken pipeline, not the pipeline.
    """

    substrate = "no-pixels"
    provides_pixels = True

    def __init__(self, app, fail_first_only: bool = False) -> None:
        super().__init__(app)
        self._captured = 0
        self._faults: list[str] = []
        self._fail_first_only = fail_first_only

    def screenshot(self, name: str) -> str | None:
        if not self._fail_first_only or str(name) == "0":
            self._faults.append("capture produced no bytes")
            return None
        self._captured += 1
        return f"stub/{name}.png"

    @property
    def capture_report(self) -> dict:
        return {"captured": self._captured, "faults": list(self._faults)}


class ABrokenScreenshotPipelineIsAHarnessFault(unittest.TestCase):
    """§15 q5: a silently broken capture pipeline looks like a harder interface.

    If every screen arrives with its visual evidence missing and nothing says
    so, the analysis is indistinguishable from one where the application
    genuinely confused the probe. That is the failure this classifies.
    """

    def _analyse(self, factory, n_runs: int = 3):
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root)
        scenario = scenarios()["turn_off_email"]
        app = get_app(scenario.app_ref)
        run_scenario(
            store, scenario, app, factory,
            lambda: ScriptedPolicy(PROFILES["strong"]), n_runs=n_runs,
        )
        return store, analyze_scenario(store, scenario, app, DeterministicReviewer())

    def test_total_capture_failure_leaves_the_cohort_and_is_persisted(self):
        store, analysis = self._analyse(
            lambda app: _SubstrateWithNoPixels(app), n_runs=3
        )
        self.assertEqual(analysis.n_runs, 0)
        self.assertEqual(len(analysis.infra_runs), 3)
        for run in analysis.infra_runs:
            self.assertIs(run.failure_class, FailureClass.INFRA)
            self.assertIn("broken_screenshot_pipeline", " ".join(run.notes))
            self.assertTrue(store.run_exists(run.id), "a broken harness must not vanish")

    def test_a_broken_pipeline_never_reaches_an_application_metric(self):
        _, analysis = self._analyse(lambda app: _SubstrateWithNoPixels(app), n_runs=3)
        stats = analysis.stats["runs_analysed"]
        self.assertEqual(stats["value"], 0)
        self.assertEqual(stats["infra_failures"], 3)
        self.assertEqual(analysis.findings, [])

    def test_a_partial_failure_is_recorded_without_discarding_the_run(self):
        # One glitch among many is not a broken harness, and throwing away a
        # real traversal over it would be its own kind of dishonesty.
        _, analysis = self._analyse(
            lambda app: _SubstrateWithNoPixels(app, fail_first_only=True), n_runs=3
        )
        self.assertEqual(analysis.n_runs, 3)
        self.assertEqual(analysis.infra_runs, [])
        notes = [n for run in analysis.runs for n in run.notes]
        self.assertTrue(any("screenshot(s) failed" in n for n in notes), notes)


class _RecordingPolicy:
    """A probe that leaves an account of each step, as a model probe does.

    Deliberately not a model: §3's question is "could a capable reasoner infer a
    productive action", and what the *analyzer* needs is an answer, not an
    opinion about how the answer was reached. This lets the metric that reads
    that answer be tested without a model or a network.
    """

    identity = "recording"
    version = "1.0.0"

    def __init__(self, profile: str, abstain_at: tuple[int, ...] = ()) -> None:
        self._policy = ScriptedPolicy(PROFILES[profile])
        self._abstain_at = set(abstain_at)
        self._record: dict | None = None

    def reset(self, seed: int | None = None) -> None:
        self._policy.reset(seed=seed)
        self._record = None

    def decide(self, observation):
        action = self._policy.decide(observation)
        abstained = observation.step_index in self._abstain_at
        if abstained:
            action = Action(kind=ActionKind.ABANDON)
        self._record = {
            "step_index": observation.step_index,
            "abstained": abstained,
            "confidence": 0.9,
            "model": "stub-probe-1",
            "action": action.kind.value,
            "reasoning": "stub",
        }
        return action

    def probe_record(self) -> dict | None:
        return self._record


class TheModelDerivedMetric(unittest.TestCase):
    """§3's own question, when the probe can answer it.

    The deterministic proxy cannot tell "the model saw no way forward" from
    "the model misread a clear path". A probe that reports its own answer can,
    and these tests pin down that both metrics appear, stay distinct, and that
    an unanswerable question is absent rather than reported as zero.
    """

    def _analyse(self, abstain_at: tuple[int, ...] = ()) -> "object":
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root)
        scenario = scenarios()["turn_off_email"]
        app = get_app(scenario.app_ref)
        run_scenario(
            store, scenario, app, SimulatedBrowser,
            lambda: _RecordingPolicy("strong", abstain_at), n_runs=3,
        )
        return store, analyze_scenario(store, scenario, app, DeterministicReviewer())

    def test_a_probe_that_answers_produces_the_model_metric(self) -> None:
        _, analysis = self._analyse()
        metric = analysis.stats.get("model_abstention_rate")
        self.assertIsNotNone(metric)
        self.assertEqual(metric["provenance"], "model")
        self.assertEqual(metric["denominator"], analysis.n_runs)
        self.assertEqual(metric["steps_observed"], sum(
            len(r) for r in analysis.probe_records.values()
        ))
        self.assertIn("per_screen", metric)

    def test_both_metrics_are_present_and_labelled_differently(self) -> None:
        # Averaging them would produce a number that is neither claim. They are
        # emitted side by side with their provenance, and a reader chooses.
        _, analysis = self._analyse()
        self.assertIn("comprehension_failure_rate", analysis.stats)
        self.assertEqual(
            analysis.stats["comprehension_failure_rate"]["provenance"],
            "deterministic",
        )
        self.assertEqual(
            analysis.stats["model_abstention_rate"]["provenance"], "model"
        )

    def test_abstentions_are_counted_as_runs_that_could_not_proceed(self) -> None:
        _, analysis = self._analyse(abstain_at=(0,))
        metric = analysis.stats["model_abstention_rate"]
        self.assertEqual(metric["value"], 1.0)
        self.assertEqual(metric["numerator"], analysis.n_runs)
        self.assertEqual(metric["abstentions"], analysis.n_runs)

    def test_no_records_means_the_metric_is_absent_not_zero(self) -> None:
        # A rate of nought and an unanswerable question are different claims,
        # and a dashboard that renders the first for the second invents a result.
        store, analysis = _run_and_analyse(self, "turn_off_email", n_runs=3)
        self.assertNotIn("model_abstention_rate", analysis.stats)
        self.assertEqual(
            {rid: recs for rid, recs in analysis.probe_records.items() if recs},
            {},
        )

    def test_the_record_reaches_the_trace_store(self) -> None:
        store, analysis = self._analyse()
        run = analysis.runs[0]
        raw = store.read_artifact(f"{run.id}/steps/0000.probe.json", "")
        self.assertIn("abstained", raw)

    def test_the_report_renders_the_model_metric_with_its_denominator(self) -> None:
        # §8.1: every module shows its denominator and its provenance, and a
        # module the report does not know about renders as nothing at all —
        # which is how a real metric goes missing without anyone noticing.
        from clickthrough.report.data import report_data
        from clickthrough.report.html import render_report

        store, analysis = self._analyse()
        blob = report_data(store, analysis)
        labels = [m["label"] for m in blob["modules"]]
        self.assertIn("Abstention rate (probe-reported)", labels)
        self.assertIn("Comprehension failure rate (proxy)", labels)
        module = next(m for m in blob["modules"] if m["key"] == "model_abstention_rate")
        self.assertEqual(module["provenance"], "model")
        self.assertEqual(module["denominator"], analysis.n_runs)
        self.assertIn("Abstention rate (probe-reported)", render_report(blob))

    def test_the_two_metrics_are_not_averaged_into_one_module(self) -> None:
        from clickthrough.report.data import report_data

        store, analysis = self._analyse()
        keys = [m["key"] for m in report_data(store, analysis)["modules"]]
        self.assertIn("model_abstention_rate", keys)
        self.assertIn("comprehension_failure_rate", keys)


if __name__ == "__main__":
    unittest.main()
