"""The judge layer's mandatory rules. Design §6.3.

These are described in the spec as following directly from independent
measurement and as *not tuning knobs*. A rule that is not enforced is a
preference, so each one is tested by trying to break it.
"""

from __future__ import annotations

import unittest

from clickthrough.judge.base import (
    JudgeAnswer,
    JudgeRequest,
    JudgeResponse,
    QuestionKind,
    QuestionSpec,
    to_judgments,
    validate_response,
)
from clickthrough.judge.jev import JevJudge, friction_question, stall_question
from clickthrough.judge.taxonomy import (
    ABSTAIN,
    FRICTION_TAXONOMY_V1,
    FrozenTaxonomy,
    Option,
    release,
)
from clickthrough.schema import JudgmentKind, Provenance

K = QuestionKind


def noul(**kw) -> QuestionSpec:
    base = dict(id="q", kind=K.NOUL, prompt="Is this action plausible?", family="noul")
    base.update(kw)
    return QuestionSpec(**base)


class Rule1AtomicQuestionsOnly(unittest.TestCase):
    def test_a_compound_question_is_refused(self):
        with self.assertRaises(ValueError) as ctx:
            noul(prompt="Is this plausible and also is the goal reachable?")
        self.assertIn("compound", str(ctx.exception))

    def test_a_two_part_question_is_refused(self):
        with self.assertRaises(ValueError):
            noul(prompt="Was the control visible as well as enabled?")


class Rule2AbstainIsAlwaysAnOption(unittest.TestCase):
    def test_a_noul_question_offers_abstain(self):
        self.assertIn(ABSTAIN, {o.value for o in noul().options()})

    def test_an_enumerated_choice_offers_abstain(self):
        spec = stall_question([0, 3, 7])
        values = {o.value for o in spec.options()}
        self.assertIn(ABSTAIN, values)
        self.assertIn("step_3", values)

    def test_a_taxonomy_without_abstain_is_refused(self):
        naked = FrozenTaxonomy(
            name="naked", release="naked-v1",
            options=(Option("a", "A"), Option("b", "B")), includes_abstain=False,
        )
        with self.assertRaises(ValueError):
            QuestionSpec(
                id="q", kind=K.CHOICE, prompt="Which applies?", family="choice",
                taxonomy=naked,
            )

    def test_the_friction_taxonomy_includes_abstain(self):
        self.assertIn(ABSTAIN, FRICTION_TAXONOMY_V1.values)


class Rule3NoArithmeticCountingDatesOrThresholds(unittest.TestCase):
    def test_a_counting_question_is_refused(self):
        with self.assertRaises(ValueError):
            noul(prompt="How many steps did the model take?")

    def test_a_threshold_comparison_is_refused(self):
        with self.assertRaises(ValueError):
            noul(prompt="Was the dwell time greater than the median?")

    def test_a_date_comparison_is_refused(self):
        with self.assertRaises(ValueError):
            noul(prompt="Did this failure happen before the release?")

    def test_the_stall_step_is_asked_as_a_choice_not_a_count(self):
        spec = stall_question([2, 5])
        self.assertIs(spec.kind, K.CHOICE)
        self.assertEqual(spec.enumerated, ("step_2", "step_5"))

    def test_the_real_question_set_satisfies_every_rule(self):
        for spec in (noul(prompt="Is this action a plausible attempt?"),
                     friction_question(), stall_question([1])):
            spec_options = {o.value for o in spec.options()}
            self.assertIn(ABSTAIN, spec_options)


class Rule4NoSingleScoreForSeverity(unittest.TestCase):
    def test_the_seam_exposes_no_score_primitive(self):
        import clickthrough.judge as judge_pkg

        names = [n for n in dir(judge_pkg) if "score" in n.lower()]
        self.assertEqual(names, [], "the judge seam must expose no score primitive")

    def test_severity_is_composed_elsewhere(self):
        from clickthrough.severity import FINDING_KIND_MULTIPLIER, compose

        self.assertTrue(FINDING_KIND_MULTIPLIER)
        self.assertTrue(callable(compose))


class Rule5TaxonomiesAreFrozenAndVersioned(unittest.TestCase):
    def test_the_version_is_bound_to_the_option_wording(self):
        original = FRICTION_TAXONOMY_V1.version
        edited = FrozenTaxonomy(
            name="friction_type", release="friction-v1",
            options=FRICTION_TAXONOMY_V1.options[:-1]
            + (Option("reworded", "Different words entirely."),),
        )
        self.assertNotEqual(original, edited.version)

    def test_a_released_version_cannot_be_overwritten(self):
        with self.assertRaises(ValueError):
            release(FRICTION_TAXONOMY_V1)

    def test_options_are_immutable(self):
        with self.assertRaises(Exception):
            FRICTION_TAXONOMY_V1.options = ()


class Rule6Batching(unittest.TestCase):
    def test_a_batch_may_not_repeat_a_question(self):
        spec = noul()
        with self.assertRaises(ValueError):
            JudgeRequest(state_id="s", state_text="", questions=[spec, spec])

    def test_a_batch_is_bounded(self):
        specs = [noul(id=f"q{i}") for i in range(9)]
        with self.assertRaises(ValueError):
            JudgeRequest(state_id="s", state_text="", questions=specs)

    def test_one_request_carries_many_questions_against_one_state(self):
        request = JudgeRequest(
            state_id="s", state_text="state",
            questions=[noul(id="a"), noul(id="b"), friction_question()],
        )
        response = JevJudge().answer(request)
        self.assertEqual(len(response.answers), 3)


class ResponsesAreContained(unittest.TestCase):
    def test_an_answer_outside_the_options_is_rejected(self):
        request = JudgeRequest(
            state_id="s", state_text="", questions=[stall_question([0, 1])]
        )
        with self.assertRaises(ValueError):
            validate_response(
                request,
                JudgeResponse(
                    state_id="s",
                    answers=[JudgeAnswer("run.first_stall_step", "step_99", 1.0)],
                    model_identity="x", model_version="1",
                ),
            )

    def test_a_missing_answer_is_rejected(self):
        request = JudgeRequest(state_id="s", state_text="", questions=[noul(id="a")])
        with self.assertRaises(ValueError):
            validate_response(
                request,
                JudgeResponse(state_id="s", answers=[], model_identity="x", model_version="1"),
            )

    def test_a_well_formed_response_passes(self):
        request = JudgeRequest(state_id="s", state_text="", questions=[noul(id="a")])
        validate_response(
            request,
            JudgeResponse(
                state_id="s",
                answers=[JudgeAnswer("a", "yes", 0.5)],
                model_identity="x", model_version="1",
            ),
        )


class JudgmentsCarryProvenance(unittest.TestCase):
    def test_conversions_are_marked_as_judge_output(self):
        request = JudgeRequest(
            state_id="s", state_text="", questions=[friction_question()]
        )
        response = JudgeResponse(
            state_id="s",
            answers=[JudgeAnswer("step.friction_type", "occluded_control", 0.9)],
            model_identity="test", model_version="2",
        )
        judgments = to_judgments(
            request, response, JudgmentKind.FRICTION_TYPE, step_index=4
        )
        judgment = judgments[0]
        self.assertIs(judgment.provenance, Provenance.JUDGE)
        self.assertEqual(judgment.model_identity, "test")
        self.assertEqual(judgment.model_version, "2")
        self.assertEqual(judgment.taxonomy_version, FRICTION_TAXONOMY_V1.version)
        self.assertEqual(judgment.step_index, 4)


class TheEngineAbstains(unittest.TestCase):
    def test_an_unmatchable_state_yields_abstain(self):
        request = JudgeRequest(
            state_id="s",
            state_text="nothing here resembles any option wording whatsoever",
            questions=[friction_question()],
        )
        response = JevJudge().answer(request)
        self.assertEqual(response.answers[0].value, ABSTAIN)

    def test_a_matchable_state_yields_a_taxonomy_value(self):
        request = JudgeRequest(
            state_id="s",
            state_text="the control was covered by an overlay and the page behind it "
                       "was obscured",
            questions=[friction_question()],
        )
        response = JevJudge().answer(request)
        self.assertEqual(response.answers[0].value, "occluded_control")

    def test_a_stall_question_picks_an_enumerated_step(self):
        request = JudgeRequest(
            state_id="s",
            state_text=(
                "ENUMERATED STEPS:\n"
                "step_0: click on 'Get started'\n"
                "step_1: click on 'Products' produced no change on the page (no progress)\n"
                "step_2: click on 'Pricing' produced no change on the page (no progress)\n"
            ),
            questions=[stall_question([0, 1, 2])],
        )
        response = JevJudge().answer(request)
        self.assertEqual(response.answers[0].value, "step_1")


if __name__ == "__main__":
    unittest.main()
