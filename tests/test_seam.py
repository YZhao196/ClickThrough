"""The determinism seam, tested as a type system. Design §5.

If every model in the pipeline were wrong, the facts and the video would still
stand. That property is worth exactly as much as the enforcement behind it, so
these tests try to launder a model output into a deterministic field and assert
that the container refuses.
"""

from __future__ import annotations

import unittest

from clickthrough.schema import (
    Action,
    ActionKind,
    Episode,
    Fact,
    FactKind,
    Finding,
    Judgment,
    JudgmentKind,
    Provenance,
    Run,
    Step,
)


def a_judgment(**overrides) -> Judgment:
    kwargs = dict(
        kind=JudgmentKind.STEP_PLAUSIBILITY,
        step_index=0,
        value="no",
        confidence=0.7,
        model_identity="test-model",
        model_version="1.0.0",
        question_id="q",
        provenance=Provenance.JUDGE,
    )
    kwargs.update(overrides)
    return Judgment(**kwargs)


def an_episode() -> Episode:
    return Episode(id="e1", run_id="r1", first_step=0, last_step=2)


class FactCannotBeAModelOutput(unittest.TestCase):
    def test_fact_refuses_a_model_provenance(self):
        with self.assertRaises(ValueError):
            Fact(kind=FactKind.DEAD_END, step_index=0, provenance=Provenance.JUDGE)

    def test_fact_defaults_to_deterministic(self):
        self.assertIs(
            Fact(kind=FactKind.DEAD_END, step_index=0).provenance,
            Provenance.DETERMINISTIC,
        )


class JudgmentCannotBeDeterministic(unittest.TestCase):
    def test_judgment_refuses_deterministic_provenance(self):
        with self.assertRaises(ValueError):
            a_judgment(provenance=Provenance.DETERMINISTIC)

    def test_judgment_requires_model_identity_and_version(self):
        with self.assertRaises(ValueError):
            a_judgment(model_identity="")
        with self.assertRaises(ValueError):
            a_judgment(model_version="")

    def test_judgment_requires_a_confidence_in_range(self):
        with self.assertRaises(ValueError):
            a_judgment(confidence=1.4)
        with self.assertRaises(ValueError):
            a_judgment(confidence=-0.1)


class EpisodesSeparateTheTwo(unittest.TestCase):
    def test_episode_refuses_a_model_fact(self):
        episode = an_episode()
        with self.assertRaises(ValueError):
            episode.add_fact(
                Fact(kind=FactKind.DEAD_END, step_index=0, provenance=Provenance.REVIEWER)
            )

    def test_episode_refuses_a_deterministic_judgment(self):
        episode = an_episode()
        with self.assertRaises(ValueError):
            episode.attach_judgment(a_judgment(provenance=Provenance.DETERMINISTIC))

    def test_episode_accepts_both_from_the_right_writers(self):
        episode = an_episode()
        episode.add_fact(Fact(kind=FactKind.DEAD_END, step_index=1))
        episode.attach_judgment(a_judgment(step_index=1))
        self.assertEqual(len(episode.facts), 1)
        self.assertEqual(len(episode.judgments), 1)
        self.assertEqual(episode.fact_kinds, {FactKind.DEAD_END})


class FindingsSeparateTheTwo(unittest.TestCase):
    def test_finding_refuses_a_model_fact(self):
        with self.assertRaises(ValueError):
            Finding(
                id="f", tenant_id="t", kind="k", screen_ref="s", summary="x",
                severity=0.5,
                facts=[Fact(kind=FactKind.DEAD_END, step_index=0,
                            provenance=Provenance.JUDGE)],
            )

    def test_finding_refuses_a_deterministic_judgment(self):
        with self.assertRaises(ValueError):
            Finding(
                id="f", tenant_id="t", kind="k", screen_ref="s", summary="x",
                severity=0.5,
                judgments=[a_judgment(provenance=Provenance.DETERMINISTIC)],
            )


class WeakSignalsAreDemoted(unittest.TestCase):
    def test_weak_kinds_are_flagged(self):
        self.assertTrue(
            Fact(kind=FactKind.OFF_PATH_STEP, step_index=0).is_weak
        )
        self.assertTrue(Fact(kind=FactKind.LONG_DWELL, step_index=0).is_weak)
        self.assertFalse(Fact(kind=FactKind.DEAD_END, step_index=0).is_weak)


class NothingIsWrittenIntoADeterministicField(unittest.TestCase):
    """The whole-pipeline version: re-analysis must reproduce identical facts.

    A model that leaked into a deterministic field would break this, because the
    second pass would not have the model's output available to reproduce.
    """

    def test_reanalysis_is_bit_identical(self):
        from clickthrough.analyzer import analyze_run

        run = Run(
            id="r", scenario_id="s", agent_model="m", started_at="now",
            steps=[
                Step(run_id="r", index=0, action=Action(_k()), timestamp=0.0),
            ],
        )
        first = analyze_run(run)
        second = analyze_run(run)
        self.assertEqual(
            [(f.kind, f.step_index, f.detail) for f in first.facts],
            [(f.kind, f.step_index, f.detail) for f in second.facts],
        )


def _k():
    return ActionKind.CLICK


if __name__ == "__main__":
    unittest.main()
