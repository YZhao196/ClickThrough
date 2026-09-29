"""What a run that fails part-way keeps. §2.2.

Found by aiming a run at a live site: the endpoint returned an empty reply at
step 34, and the run was recorded as "0 steps, crashed" while thirty-four step
artifacts sat on disk unread.

The failure *class* was right. A probe that cannot answer is not evidence about
the application, and classifying it as infrastructure is what stops a plumbing
fault being published as an interface finding. But discarding the traversal was
the same mistake in the opposite direction: the report said nothing had
happened, on a run that had reached thirty-four screens and taken thirty-four
actions. Both halves of that are tested here.

No extras needed: the simulated substrate is enough to make a run that fails
after answering for a while.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.orchestrator import run_scenario
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.schema import Action, ActionKind, FailureClass, Outcome
from clickthrough.store import TraceStore


class _AnswersThenStops:
    """A stand-in that answers for a while and then cannot."""

    identity = "answers-then-stops"
    version = "test"
    modality = "text"

    def __init__(self, answer_for: int) -> None:
        self.answer_for = answer_for
        self.answered = 0

    def reset(self, seed: int | None = None) -> None:
        self.answered = 0

    def decide(self, observation: object) -> Action:
        if self.answered >= self.answer_for:
            raise RuntimeError("the endpoint returned nothing")
        self.answered += 1
        return Action(kind=ActionKind.SCROLL, scroll_delta=400)


class ARunThatFailsPartWay(unittest.TestCase):
    def _run(self, answer_for: int):
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root / "runs")
        scenario = scenarios()["turn_off_email"]
        app = get_app(scenario.app_ref or "")
        report = run_scenario(
            store,
            scenario,
            app,
            SimulatedBrowser,
            lambda: _AnswersThenStops(answer_for),
            n_runs=1,
        )
        return store, report

    def test_the_steps_it_took_first_are_kept(self) -> None:
        """A run that answered three times before failing did that much."""
        store, report = self._run(answer_for=3)
        run = store.load_run(report.run_ids[0])
        self.assertIs(run.failure_class, FailureClass.INFRA)
        self.assertIs(run.outcome, Outcome.CRASHED)
        self.assertGreaterEqual(
            len(run.steps),
            3,
            "the run was recorded as having done nothing, which is not what it did",
        )
        self.assertTrue(
            any("kept" in note for note in run.notes),
            f"the notes do not say the steps survived: {run.notes}",
        )

    def test_a_run_that_never_answered_is_still_infrastructure(self) -> None:
        """The classification must not be weakened by the steps being kept."""
        store, report = self._run(answer_for=0)
        run = store.load_run(report.run_ids[0])
        self.assertIs(run.failure_class, FailureClass.INFRA)
        self.assertEqual(report.app_runs, 0, "an infrastructure run entered the cohort")
        self.assertEqual(run.steps, [])

    def test_the_kept_steps_are_not_counted_as_application_evidence(self) -> None:
        """The point of the classification, restated for the partial case.

        Keeping the traversal must not smuggle a harness fault into the
        application metrics — the run is still excluded, however much it did.
        """
        store, report = self._run(answer_for=5)
        self.assertEqual(report.infra_runs, 1)
        self.assertEqual(report.app_runs, 0)


if __name__ == "__main__":
    unittest.main()
