"""Drift detection. Design §15 q5.

The hazard is concrete: §8.1's statistics strip shows a delta against the
previous batch and reads it as a deploy-regression view. These tests assert that
the model-version half of that hazard is detected from stored traces alone, that
the detection names the two engines rather than saying "something changed", and
that a comparable cohort renders exactly as it did before any of this existed.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.drift import (
    Probe,
    detect,
    detect_across_batches,
    detect_within_cohort,
    probe_of_analysis,
    probe_of_snapshot,
    snapshot_probe_fields,
)
from clickthrough.pipeline import ScenarioAnalysis, save_snapshot
from clickthrough.report.data import report_data
from clickthrough.schema import (
    Episode,
    Finding,
    Judgment,
    JudgmentKind,
    Outcome,
    Run,
)
from clickthrough.store import TraceStore

SCENARIO = "turn_off_email"


def _judgment(identity: str, version: str, profile: str | None = None) -> Judgment:
    return Judgment(
        kind=JudgmentKind.FRICTION_TYPE,
        step_index=0,
        value="occluded_control",
        confidence=0.7,
        model_identity=identity,
        model_version=version,
        question_id="q",
        calibration_profile_id=profile,
    )


def _finding(judgment: Judgment) -> Finding:
    return Finding(
        id=f"f-{judgment.model_version}",
        tenant_id="t",
        kind="k",
        screen_ref="home",
        summary="s",
        severity=0.5,
        judgments=[judgment],
    )


def _run(run_id: str, started: str, model: str = "scripted-strong") -> Run:
    return Run(
        id=run_id,
        scenario_id=SCENARIO,
        agent_model=model,
        substrate="simulated",
        started_at=started,
        ended_at=started,
        outcome=Outcome.GOAL_REACHED,
    )


def _analysis(
    run: Run | None = None,
    judgments: list[Judgment] | None = None,
    stat: float | None = None,
    model: str = "scripted-strong",
    substrate: str = "simulated",
) -> ScenarioAnalysis:
    scenario = scenarios()[SCENARIO]
    analysis = ScenarioAnalysis(scenario=scenario, app=get_app(scenario.app_ref))
    analysis.agent_model = model
    analysis.substrate = substrate
    analysis.runs = [run] if run else []
    analysis.findings = [_finding(j) for j in (judgments or [])]
    if stat is not None:
        analysis.stats = {
            "task_success_rate": {
                "value": stat,
                "denominator": 8,
                "provenance": "deterministic",
                "description": "Runs reaching the goal, across N.",
            }
        }
    return analysis


class ProbeDisagreement(unittest.TestCase):
    def test_identical_probes_agree(self):
        p = Probe(agent_model="m", model_versions=("1.0.0",), substrate="simulated")
        self.assertEqual(p.disagreements(p), ())

    def test_a_blank_field_is_unknown_not_a_change(self):
        # An old snapshot never recorded a version; that is a gap, not a drift.
        old = Probe(agent_model="m", substrate="simulated")
        new = Probe(agent_model="m", model_versions=("2.0.0",), substrate="simulated")
        self.assertEqual(new.disagreements(old), ())

    def test_a_version_change_is_a_disagreement(self):
        a = Probe(agent_model="m", model_versions=("1.0.0",))
        b = Probe(agent_model="m", model_versions=("2.0.0",))
        self.assertEqual(a.disagreements(b), ("model_version",))

    def test_a_substrate_change_is_a_disagreement(self):
        a = Probe(agent_model="m", substrate="simulated")
        b = Probe(agent_model="m", substrate="playwright")
        self.assertEqual(a.disagreements(b), ("substrate",))

    def test_an_agent_model_change_is_a_disagreement(self):
        a = Probe(agent_model="strong")
        b = Probe(agent_model="weak")
        self.assertEqual(a.disagreements(b), ("agent_model",))


class WithinCohort(unittest.TestCase):
    def test_one_engine_at_two_versions_is_named_with_its_runs(self):
        scenario = scenarios()[SCENARIO]
        analysis = ScenarioAnalysis(scenario=scenario, app=get_app(scenario.app_ref))
        analysis.agent_model = "scripted-strong"
        analysis.episodes = {
            "run-1": [
                Episode(
                    id="e1", run_id="run-1", first_step=0, last_step=1,
                    judgments=[_judgment("jev", "1.0.0")],
                )
            ],
            "run-2": [
                Episode(
                    id="e2", run_id="run-2", first_step=0, last_step=1,
                    judgments=[_judgment("jev", "2.0.0")],
                )
            ],
        }
        drifts = detect_within_cohort(analysis)
        self.assertEqual(len(drifts), 1)
        drift = drifts[0]
        self.assertEqual(drift.field, "model_version")
        self.assertEqual(drift.values, ("1.0.0", "2.0.0"))
        self.assertEqual(drift.locus, "within_cohort")
        self.assertEqual(drift.where["model_identity"], "jev")
        self.assertEqual(drift.where["runs_by_value"]["1.0.0"], ["run-1"])
        self.assertEqual(drift.where["runs_by_value"]["2.0.0"], ["run-2"])
        self.assertTrue(drift.why)

    def test_reviewer_and_judge_are_two_engines_by_design(self):
        # §5, §3.2: a cohort legitimately carries reviewer opinions and judge
        # opinions, whose versions differ. That is not drift and must not be
        # reported as though one engine changed under the batch.
        scenario = scenarios()[SCENARIO]
        analysis = ScenarioAnalysis(scenario=scenario, app=get_app(scenario.app_ref))
        analysis.agent_model = "scripted-strong"
        analysis.findings = [
            _finding(_judgment("rules-reviewer", "1.0.0")),
            _finding(_judgment("jev", "2.0.0")),
        ]
        self.assertEqual(detect_within_cohort(analysis), [])

    def test_two_calibration_profiles_under_one_engine_are_reported(self):
        scenario = scenarios()[SCENARIO]
        analysis = ScenarioAnalysis(scenario=scenario, app=get_app(scenario.app_ref))
        analysis.agent_model = "scripted-strong"
        analysis.findings = [
            _finding(_judgment("jev", "1.0.0", profile="pilot-a")),
            _finding(_judgment("jev", "1.0.0", profile="pilot-b")),
        ]
        drifts = detect_within_cohort(analysis)
        self.assertEqual([d.field for d in drifts], ["calibration_profile_id"])


class AcrossBatches(unittest.TestCase):
    def test_a_version_change_across_batches_names_both_batches(self):
        history = [
            {"scenario_id": SCENARIO, "agent_model": "m", "substrate": "simulated",
             "batch": "b1", "model_versions": ["1.0.0"]},
        ]
        current = Probe(agent_model="m", model_versions=("2.0.0",), substrate="simulated")
        drifts = detect_across_batches(history, current, current_batch="b2")
        self.assertEqual(len(drifts), 1)
        drift = drifts[0]
        self.assertEqual(drift.field, "model_version")
        self.assertEqual(drift.values, ("1.0.0", "2.0.0"))
        self.assertEqual(drift.where["current_batch"], "b2")
        self.assertEqual(drift.where["prior_batches"], {"b1": ["1.0.0"]})
        self.assertIn("1.0.0", drift.describe())
        self.assertIn("2.0.0", drift.describe())

    def test_the_current_batch_is_not_compared_with_itself(self):
        history = [
            {"scenario_id": SCENARIO, "agent_model": "m", "substrate": "simulated",
             "batch": "b1", "model_versions": ["1.0.0"]},
        ]
        current = Probe(agent_model="m", model_versions=("1.0.0",), substrate="simulated")
        self.assertEqual(detect_across_batches(history, current, current_batch="b1"), [])

    def test_a_snapshot_without_versions_is_not_a_drift(self):
        history = [
            {"scenario_id": SCENARIO, "agent_model": "m", "substrate": "simulated",
             "batch": "b1"},
        ]
        current = Probe(agent_model="m", model_versions=("2.0.0",), substrate="simulated")
        self.assertEqual(detect_across_batches(history, current, current_batch="b2"), [])


class SnapshotFields(unittest.TestCase):
    def test_the_probe_fields_are_read_from_the_judgments(self):
        analysis = _analysis(
            run=_run("r", "2026-01-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "3.1.4", profile="pilot-a")],
        )
        fields = snapshot_probe_fields(analysis)
        self.assertEqual(fields["model_versions"], ["3.1.4"])
        self.assertEqual(fields["calibration_profiles"], ["pilot-a"])

    def test_probe_of_snapshot_reads_the_recorded_fields(self):
        probe = probe_of_snapshot(
            {"agent_model": "m", "substrate": "s", "model_versions": ["1.0.0", "1.0.1"]}
        )
        self.assertEqual(probe.model_versions, ("1.0.0", "1.0.1"))
        self.assertEqual(probe.agent_model, "m")


class DetectionReadsStoredHistory(unittest.TestCase):
    def _store(self) -> TraceStore:
        return TraceStore(pathlib.Path(tempfile.mkdtemp()))

    def test_a_model_version_change_between_batches_is_detected(self):
        store = self._store()
        first = _analysis(
            run=_run("r1", "2026-01-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")],
        )
        save_snapshot(store, first)
        second = _analysis(
            run=_run("r2", "2026-02-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "2.0.0")],
        )
        save_snapshot(store, second)

        report = detect(store, second)
        self.assertTrue(report.drifted)
        self.assertIn("model_version", report.fields())
        self.assertTrue(report.corrupts_delta())

    def test_a_single_batch_does_not_drift(self):
        store = self._store()
        analysis = _analysis(
            run=_run("r1", "2026-01-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")],
        )
        save_snapshot(store, analysis)
        report = detect(store, analysis)
        self.assertFalse(report.drifted)
        self.assertFalse(report.corrupts_delta())


class ReportSeam(unittest.TestCase):
    def _store(self) -> TraceStore:
        return TraceStore(pathlib.Path(tempfile.mkdtemp()))

    def test_a_comparable_batch_keeps_its_delta_and_reports_no_drift(self):
        store = self._store()
        save_snapshot(store, _analysis(
            run=_run("r1", "2026-01-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")], stat=0.2,
        ))
        second = _analysis(
            run=_run("r2", "2026-02-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")], stat=0.5,
        )
        save_snapshot(store, second)
        blob = report_data(store, second)

        self.assertNotIn("drift", blob)
        module = next(m for m in blob["modules"] if m["key"] == "task_success_rate")
        self.assertAlmostEqual(module["delta"], 0.3)

    def test_a_version_change_suppresses_the_delta_and_is_reported(self):
        store = self._store()
        save_snapshot(store, _analysis(
            run=_run("r1", "2026-01-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")], stat=0.2,
        ))
        save_snapshot(store, _analysis(
            run=_run("r2", "2026-02-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")], stat=0.5,
        ))
        third = _analysis(
            run=_run("r3", "2026-03-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "2.0.0")], stat=0.9,
        )
        save_snapshot(store, third)
        blob = report_data(store, third)

        self.assertIn("drift", blob)
        self.assertTrue(blob["drift"]["drifted"])
        self.assertIn("model_version", blob["drift"]["summary"])
        # The delta is not shown, because both prior batches were a different
        # probe: showing it would report the model change as a release change.
        for module in blob["modules"]:
            self.assertIsNone(module["delta"])

    def test_a_substrate_change_suppresses_the_delta(self):
        store = self._store()
        save_snapshot(store, _analysis(
            run=_run("r1", "2026-01-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")], stat=0.2,
        ))
        second = _analysis(
            run=_run("r2", "2026-02-01T00:00:00+00:00"),
            judgments=[_judgment("jev", "1.0.0")], stat=0.5,
            substrate="playwright",
        )
        save_snapshot(store, second)
        blob = report_data(store, second)

        self.assertIn("drift", blob)
        self.assertIn("substrate", blob["drift"]["summary"])


if __name__ == "__main__":
    unittest.main()
