"""Severity weights as configuration. Design §8.2, §15 q2, §8.1.

Two obligations are tested here. First, the defaults must not move: the
composition is pinned to the numbers this repo ships, so a customer who loads
nothing sees exactly the severities every figure in the report was produced
with. Second, a customer must be able to argue with a number by editing a file:
a loaded config changes a severity, records the weights it applied, and a bad
file fails loudly rather than composing a wrong number that looks
authoritative.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from clickthrough.schema import (
    Attributability,
    Fact,
    FactKind,
    Judgment,
    JudgmentKind,
    Provenance,
)
from clickthrough.severity import (
    DEFAULT_CONFIG,
    ENV_SEVERITY_CONFIG,
    FACT_WEIGHTS,
    FINDING_KIND_MULTIPLIER,
    JUDGMENT_SCALE,
    JUDGMENT_WEIGHTS,
    RECURRENCE_CEILING,
    RECURRENCE_FLOOR,
    SeverityConfig,
    compose,
    compose_episode_judgment_penalty,
)

FIXTURE = pathlib.Path(__file__).resolve().parent.parent / "fixtures" / "severity.json"


def fact(kind: FactKind, step: int = 0) -> Fact:
    return Fact(kind=kind, step_index=step)


def judgment(
    kind: JudgmentKind,
    value: str,
    confidence: float = 1.0,
    provenance: Provenance = Provenance.JUDGE,
) -> Judgment:
    return Judgment(
        kind=kind,
        step_index=0,
        value=value,
        confidence=confidence,
        model_identity="test",
        model_version="1",
        question_id="q",
        provenance=provenance,
    )


def write_config(data, tmp: pathlib.Path) -> pathlib.Path:
    path = tmp / "severity.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class TheDefaultsAreTheShippedConstants(unittest.TestCase):
    def test_default_config_equals_the_module_constants(self):
        self.assertEqual(dict(DEFAULT_CONFIG.fact_weights), FACT_WEIGHTS)
        self.assertEqual(dict(DEFAULT_CONFIG.judgment_weights), JUDGMENT_WEIGHTS)
        self.assertEqual(
            dict(DEFAULT_CONFIG.finding_kind_multiplier), FINDING_KIND_MULTIPLIER
        )
        self.assertEqual(DEFAULT_CONFIG.judgment_scale, JUDGMENT_SCALE)
        self.assertEqual(DEFAULT_CONFIG.recurrence_floor, RECURRENCE_FLOOR)
        self.assertEqual(DEFAULT_CONFIG.recurrence_ceiling, RECURRENCE_CEILING)
        self.assertEqual(DEFAULT_CONFIG.source, "defaults")

    def test_the_config_is_frozen_and_its_mappings_are_read_only(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            DEFAULT_CONFIG.judgment_scale = 0.5  # type: ignore[misc]
        with self.assertRaises(TypeError):
            DEFAULT_CONFIG.fact_weights[FactKind.DEAD_END] = 0.1  # type: ignore[index]

    def test_the_default_composition_is_pinned(self):
        """Values hand-computed from the constants above; a move is a regression."""
        self.assertAlmostEqual(compose([fact(FactKind.DEAD_END)]).value, 0.60, places=6)
        combined = compose([fact(FactKind.ERROR_UNRECOVERED), fact(FactKind.DEAD_END)])
        self.assertAlmostEqual(combined.value, 0.98, places=6)
        symptom = compose([fact(FactKind.DEAD_END)], kind="comprehension_failure")
        self.assertAlmostEqual(symptom.value, 0.33, places=6)
        judged = compose(
            [], [judgment(JudgmentKind.FRICTION_TYPE, "mislabelled_control")]
        )
        self.assertAlmostEqual(judged.value, 0.80 * JUDGMENT_SCALE, places=6)
        together = compose(
            [fact(FactKind.ERROR_UNRECOVERED)],
            [judgment(JudgmentKind.FRICTION_TYPE, "mislabelled_control")],
        )
        self.assertAlmostEqual(together.value, 1 - (0.05 * (1 - 0.68)), places=6)

    def test_recurrence_uses_the_shipped_floor_and_ceiling(self):
        structural = compose([fact(FactKind.DEAD_END)], recurrence=(7, 8))
        self.assertAlmostEqual(structural.value, 0.60, places=6)
        incidental = compose([fact(FactKind.DEAD_END)], recurrence=(4, 8))
        self.assertAlmostEqual(incidental.value, 0.60 * (0.6 + 0.4 * 0.5), places=6)


class TheActiveWeightsAreVisible(unittest.TestCase):
    """§8.1: a number states its provenance. A line number is not provenance."""

    def test_every_term_carries_the_weight_that_produced_it(self):
        severity = compose(
            [fact(FactKind.DEAD_END)],
            [judgment(JudgmentKind.FRICTION_TYPE, "mislabelled_control")],
            kind="comprehension_failure",
        )
        self.assertEqual(severity.breakdown["weight:fact:dead_end"], 0.60)
        self.assertEqual(
            severity.breakdown["weight:judgment:friction_type=mislabelled_control"],
            0.80,
        )
        self.assertEqual(severity.breakdown["weight:judgment_scale"], JUDGMENT_SCALE)
        self.assertEqual(severity.breakdown["kind:comprehension_failure"], 0.55)
        self.assertEqual(severity.weights_source, "defaults")

    def test_the_weight_and_the_sum_are_both_present(self):
        severity = compose([fact(FactKind.DEAD_END), fact(FactKind.DEAD_END)])
        self.assertEqual(severity.breakdown["weight:fact:dead_end"], 0.60)
        self.assertAlmostEqual(severity.breakdown["fact:dead_end"], 1.20, places=6)

    def test_the_breakdown_serialises_with_the_source(self):
        severity = compose([fact(FactKind.DEAD_END)])
        blob = severity.to_dict()
        self.assertEqual(blob["weights_source"], "defaults")
        self.assertTrue(all(isinstance(v, float) for v in blob["breakdown"].values()))


class LoadingOverridesTheDefaults(unittest.TestCase):
    def test_a_partial_file_overrides_only_its_keys(self):
        config = SeverityConfig.load(FIXTURE)
        self.assertEqual(config.fact_weights[FactKind.CONSOLE_ERROR], 0.30)
        self.assertEqual(config.fact_weights[FactKind.ERROR_UNRECOVERED], 0.95)
        self.assertEqual(
            config.judgment_weights[(JudgmentKind.FRICTION_TYPE, "slow_response")], 0.05
        )
        self.assertEqual(config.finding_kind_multiplier["comprehension_failure"], 0.50)
        self.assertEqual(config.judgment_scale, 0.80)
        self.assertEqual(config.recurrence_floor, 0.60)
        self.assertEqual(config.recurrence_ceiling, RECURRENCE_CEILING)
        self.assertEqual(config.source, str(FIXTURE))

    def test_the_loaded_weights_change_the_severity_and_name_their_source(self):
        config = SeverityConfig.load(FIXTURE)
        input_facts = [fact(FactKind.CONSOLE_ERROR)]
        input_judgments = [judgment(JudgmentKind.FRICTION_TYPE, "slow_response")]
        loaded = compose(
            input_facts, input_judgments, kind="comprehension_failure", config=config
        )
        # console_error 0.30, then slow_response 0.05 * 0.80 = 0.04 OR'd in,
        # then the comprehension-failure multiplier 0.50.
        expected = (1 - (1 - 0.30) * (1 - 0.04)) * 0.50
        self.assertAlmostEqual(loaded.value, expected, places=6)
        self.assertEqual(loaded.weights_source, str(FIXTURE))
        default = compose(
            input_facts, input_judgments, kind="comprehension_failure"
        )
        self.assertNotAlmostEqual(loaded.value, default.value, places=4)

    def test_from_env_uses_the_defaults_when_unset_and_the_file_when_set(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(ENV_SEVERITY_CONFIG, None)
            self.assertIs(SeverityConfig.from_env(), DEFAULT_CONFIG)
        with mock.patch.dict(os.environ, {ENV_SEVERITY_CONFIG: str(FIXTURE)}):
            severity = compose([fact(FactKind.CONSOLE_ERROR)])
            self.assertEqual(severity.weights_source, str(FIXTURE))
            self.assertEqual(severity.breakdown["weight:fact:console_error"], 0.30)

    def test_to_dict_round_trips(self):
        reloaded = SeverityConfig.from_dict(DEFAULT_CONFIG.to_dict())
        self.assertEqual(dict(reloaded.fact_weights), FACT_WEIGHTS)
        self.assertEqual(
            dict(reloaded.finding_kind_multiplier), FINDING_KIND_MULTIPLIER
        )
        self.assertEqual(reloaded.source, "defaults")

    def test_the_judgment_penalty_uses_the_loaded_scale(self):
        config = SeverityConfig.load(FIXTURE)
        penalty = compose_episode_judgment_penalty(
            [judgment(JudgmentKind.FRICTION_TYPE, "slow_response")], config=config
        )
        self.assertAlmostEqual(penalty, 0.05 * 0.80, places=6)


class ABadConfigFailsLoudly(unittest.TestCase):
    """A typo that is ignored produces a wrong severity that looks authoritative."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())

    def test_unknown_top_level_key(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.from_dict({"weight": 1.0})
        self.assertIn("unknown severity config key", str(ctx.exception))

    def test_unknown_fact_kind(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.from_dict({"fact_weights": {"dead_ends": 0.5}})
        self.assertIn("unknown fact kind", str(ctx.exception))

    def test_unknown_judgment_kind(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.from_dict({"judgment_weights": {"vibes=bad": 0.5}})
        self.assertIn("unknown judgment kind", str(ctx.exception))

    def test_unknown_judgment_option_is_a_typo_not_a_silent_miss(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.from_dict(
                {"judgment_weights": {"friction_type=mislabelled_contorl": 0.5}}
            )
        self.assertIn("unknown friction_type option", str(ctx.exception))

    def test_unknown_finding_kind(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.from_dict({"finding_kind_multiplier": {"vibes": 0.5}})
        self.assertIn("unknown finding kind", str(ctx.exception))

    def test_malformed_judgment_key(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.from_dict({"judgment_weights": {"slow_response": 0.5}})
        self.assertIn("kind=value", str(ctx.exception))

    def test_non_numeric_values(self):
        for value in ("high", True, None, [1], {"x": 1}):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    SeverityConfig.from_dict({"fact_weights": {"dead_end": value}})

    def test_out_of_range_weights(self):
        cases = [
            {"fact_weights": {"dead_end": 1.5}},
            {"fact_weights": {"dead_end": -0.1}},
            {"judgment_weights": {"friction_type=slow_response": -1.5}},
            {"judgment_scale": 1.2},
            {"finding_kind_multiplier": {"comprehension_failure": 1.5}},
            {"recurrence_ceiling": 1.5},
        ]
        for data in cases:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    SeverityConfig.from_dict(data)

    def test_recurrence_floor_above_ceiling(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.from_dict({"recurrence_floor": 0.9, "recurrence_ceiling": 0.5})
        self.assertIn("recurrence_floor", str(ctx.exception))

    def test_a_file_that_is_not_json_fails(self):
        path = self.tmp / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.load(path)
        self.assertIn("not valid JSON", str(ctx.exception))

    def test_a_missing_file_fails(self):
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.load(self.tmp / "absent.json")
        self.assertIn("could not be read", str(ctx.exception))

    def test_a_file_that_is_not_an_object_fails(self):
        path = write_config([1, 2, 3], self.tmp)
        with self.assertRaises(ValueError) as ctx:
            SeverityConfig.load(path)
        self.assertIn("JSON object", str(ctx.exception))

    def test_from_env_raises_on_a_bad_file(self):
        path = write_config({"fact_weights": {"typo_kind": 0.5}}, self.tmp)
        with mock.patch.dict(os.environ, {ENV_SEVERITY_CONFIG: str(path)}):
            with self.assertRaises(ValueError):
                compose([fact(FactKind.DEAD_END)])


if __name__ == "__main__":
    unittest.main()
