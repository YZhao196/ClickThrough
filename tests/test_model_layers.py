"""The reviewer and judge layers, exercised against a wire-protocol stub.

Same line as ``test_model_seams.py``: the request is built by the real SDK and
sent over real HTTP, so the plumbing is tested and the model's judgement is not.

The property under test here is the one that keeps the architecture sound —
**the model layer may not originate an observation.** §4.1 makes source and
routing the correctness key precisely because a model reading a description will
invent a coherent story, and §5 makes facts and opinions separate types so the
facts stand even if every model is wrong. A reviewer that could create a finding
would be a model deciding what happened.

Skipped, not passed, when the optional ``anthropic`` extra is absent.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest
from unittest.mock import patch

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.judge.base import JudgeRequest, QuestionKind, QuestionSpec
from clickthrough.judge.jev_api import ClaudeJudge
from clickthrough.judge.taxonomy import ABSTAIN
from clickthrough.model.client import ModelClient
from clickthrough.model.config import ModelConfig, sdk_available
from clickthrough.orchestrator import run_scenario
from clickthrough.pipeline import (
    analyze_scenario,
    build_review_input,
    load_states,
)
from clickthrough.reviewer.deterministic import DeterministicReviewer
from clickthrough.reviewer.llm import ClaudeReviewer
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.schema import Attributability, Provenance
from clickthrough.store import TraceStore
from clickthrough.vlm.scripted import PROFILES, ScriptedPolicy

from tests.stub_model import Reply, StubModel, replies, scripted

requires_sdk = unittest.skipUnless(
    sdk_available(), "the optional anthropic extra is not installed"
)


def client_for(stub: StubModel) -> ModelClient:
    import anthropic

    sdk = anthropic.Anthropic(
        api_key="stub-key", base_url=stub.base_url, max_retries=0, timeout=10.0
    )
    return ModelClient(ModelConfig(), sdk=sdk)


class ReviewFixture(unittest.TestCase):
    """One analysed run of the buried-control scenario, to review for real."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = pathlib.Path(tempfile.mkdtemp())
        cls.store = TraceStore(cls.root / "runs")
        cls.scenario = scenarios()["turn_off_email"]
        cls.app = get_app(cls.scenario.app_ref)
        run_scenario(
            cls.store,
            cls.scenario,
            cls.app,
            SimulatedBrowser,
            lambda: ScriptedPolicy(PROFILES["strong"]),
            n_runs=1,
        )
        cls.analysis = analyze_scenario(
            cls.store, cls.scenario, cls.app, DeterministicReviewer()
        )
        cls.a_run = cls.analysis.runs[0]
        cls.states = load_states(cls.store, cls.a_run.id)

    def review_input(self):
        return build_review_input(
            self.store,
            self.scenario,
            self.app,
            self.a_run,
            self.analysis.analyses[self.a_run.id],
            self.analysis.episodes.get(self.a_run.id, []),
            self.states,
        )

    def rule_findings(self):
        return DeterministicReviewer().review(self.review_input()).findings


@requires_sdk
class TestTheReviewerAddsOpinionOnly(ReviewFixture):
    def test_it_originates_no_finding(self) -> None:
        expected = len(self.rule_findings())
        self.assertGreater(expected, 0, "the fixture must produce findings")
        with StubModel(replies('{"judgments": []}')) as stub:
            result = ClaudeReviewer(client_for(stub)).review(self.review_input())
        self.assertEqual(len(result.findings), expected)

    def test_a_judgment_about_a_finding_that_does_not_exist_creates_nothing(self) -> None:
        expected = {f.id for f in self.rule_findings()}
        payload = (
            '{"judgments": [{"finding_id": "invented-finding", '
            '"attributability": "agent_erred", "confidence": 0.9, '
            '"reasoning": "the agent should have known", "code_reference": ""}]}'
        )
        with StubModel(replies(payload)) as stub:
            result = ClaudeReviewer(client_for(stub)).review(self.review_input())
        self.assertEqual({f.id for f in result.findings}, expected)

    def test_it_attaches_a_judgment_with_reviewer_provenance(self) -> None:
        target = self.rule_findings()[0]
        payload = (
            '{"judgments": [{"finding_id": "%s", '
            '"attributability": "agent_erred", "confidence": 0.8, '
            '"reasoning": "the control was on screen and enabled", '
            '"code_reference": ""}]}' % target.id
        )
        with StubModel(replies(payload)) as stub:
            result = ClaudeReviewer(client_for(stub)).review(self.review_input())
        finding = next(f for f in result.findings if f.id == target.id)
        # The rules reviewer attaches its own judgments too, so what is new is
        # one carrying the model's identity rather than a count.
        added = [
            j for j in finding.judgments if j.model_identity == "claude-reviewer"
        ]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0].kind.value, "attributability")
        self.assertEqual(added[0].value, "agent_erred")
        self.assertIs(added[0].provenance, Provenance.REVIEWER)
        self.assertTrue(added[0].question_id)
        # Facts are untouched: the opinions went somewhere else. §5.
        self.assertEqual(len(finding.facts), len(target.facts))
        self.assertEqual(
            [f.detail for f in finding.facts], [f.detail for f in target.facts]
        )

    def test_the_model_can_overrule_the_rules_attribution(self) -> None:
        target = self.rule_findings()[0]
        payload = (
            '{"judgments": [{"finding_id": "%s", '
            '"attributability": "indeterminate", "confidence": 0.9, '
            '"reasoning": "the render does not settle it", '
            '"code_reference": ""}]}' % target.id
        )
        with StubModel(replies(payload)) as stub:
            result = ClaudeReviewer(client_for(stub)).review(self.review_input())
        finding = next(f for f in result.findings if f.id == target.id)
        self.assertIs(finding.attributability, Attributability.INDETERMINATE)

    def test_a_low_confidence_abstention_leaves_the_rules_call_standing(self) -> None:
        # A model that abstained weakly has not actually reached a view, and
        # silently downgrading the rules reviewer's attribution to `indeterminate`
        # would lose information rather than add it.
        target = self.rule_findings()[0]
        before = target.attributability
        payload = (
            '{"judgments": [{"finding_id": "%s", '
            '"attributability": "indeterminate", "confidence": 0.1, '
            '"reasoning": "unclear", "code_reference": ""}]}' % target.id
        )
        with StubModel(replies(payload)) as stub:
            result = ClaudeReviewer(client_for(stub)).review(self.review_input())
        finding = next(f for f in result.findings if f.id == target.id)
        self.assertIs(finding.attributability, before)

    def test_a_hallucinated_citation_is_discarded_not_published(self) -> None:
        # §4.5: an invented route corrupts the metric it is paying for, and a
        # report that cites invented code loses the reader it was written for.
        target = self.rule_findings()[0]
        before = target.code_ref
        payload = (
            '{"judgments": [{"finding_id": "%s", '
            '"attributability": "app_communicated_poorly", "confidence": 0.8, '
            '"reasoning": "r", "code_reference": "web/routes/invented.tsx:42"}]}'
            % target.id
        )
        with StubModel(replies(payload)) as stub:
            reviewer = ClaudeReviewer(client_for(stub))
            result = reviewer.review(self.review_input())
        finding = next(f for f in result.findings if f.id == target.id)
        self.assertEqual(finding.code_ref, before)
        self.assertEqual(reviewer.rejected_citations, ["web/routes/invented.tsx:42"])
        self.assertTrue(any("does not resolve" in n for n in result.notes))

    def test_a_cohort_with_no_findings_makes_no_request(self) -> None:
        class NoFindings(DeterministicReviewer):
            def review(self, review_input):  # noqa: D102 (test double)
                result = super().review(review_input)
                result.findings = []
                return result

        with StubModel(replies("{}")) as stub:
            result = ClaudeReviewer(client_for(stub), rules=NoFindings()).review(
                self.review_input()
            )
        self.assertEqual(stub.requests, [])
        self.assertEqual(result.findings, [])

    def test_the_prompt_carries_all_three_fixed_inputs(self) -> None:
        with StubModel(replies('{"judgments": []}')) as stub:
            ClaudeReviewer(client_for(stub)).review(self.review_input())
            prompt = stub.last_prompt_text()
        self.assertIn("retrieved_source", prompt)
        self.assertIn("route_table", prompt)
        self.assertIn("rendered_evidence", prompt)


@requires_sdk
class TestTheJudge(unittest.TestCase):
    def request(self) -> JudgeRequest:
        return JudgeRequest(
            state_id="s1",
            state_text="Screen: Team. The agent clicked [Invite a teammate].",
            questions=[
                QuestionSpec(
                    id="step.plausible_attempt",
                    kind=QuestionKind.NOUL,
                    prompt="Is this action a plausible attempt at the stated goal?",
                    family="noul",
                ),
                QuestionSpec(
                    id="step.goal_reachable",
                    kind=QuestionKind.NOUL,
                    prompt="Is the goal still reachable from this state?",
                    family="noul",
                ),
            ],
            step_index=3,
        )

    def test_answers_map_back_to_their_questions(self) -> None:
        payload = (
            '{"answers": ['
            '{"question_id": "step.plausible_attempt", "value": "yes", '
            '"confidence": 0.8, "reasoning": "the label answers the goal"},'
            '{"question_id": "step.goal_reachable", "value": "yes", '
            '"confidence": 0.7, "reasoning": "a route exists"}]}'
        )
        with StubModel(replies(payload)) as stub:
            response = ClaudeJudge(client_for(stub)).answer(self.request())
        by_id = {a.question_id: a for a in response.answers}
        self.assertEqual(by_id["step.plausible_attempt"].value, "yes")
        self.assertEqual(by_id["step.goal_reachable"].confidence, 0.7)
        self.assertEqual(response.model_identity, "claude-judge")

    def test_a_value_outside_the_options_becomes_an_abstention(self) -> None:
        # §13.2: containment means it cannot return an answer outside the
        # options — not that the answer is true. A well-typed wrong decision
        # produces no error at all, so this is checked rather than trusted.
        payload = (
            '{"answers": ['
            '{"question_id": "step.plausible_attempt", "value": "probably", '
            '"confidence": 0.9, "reasoning": "r"},'
            '{"question_id": "step.goal_reachable", "value": "yes", '
            '"confidence": 0.5, "reasoning": "r"}]}'
        )
        with StubModel(replies(payload)) as stub:
            response = ClaudeJudge(client_for(stub)).answer(self.request())
        by_id = {a.question_id: a for a in response.answers}
        self.assertEqual(by_id["step.plausible_attempt"].value, ABSTAIN)

    def test_an_unanswered_question_is_an_abstention_not_a_hole(self) -> None:
        payload = '{"answers": [{"question_id": "step.plausible_attempt", "value": "yes", "confidence": 0.6, "reasoning": "r"}]}'
        with StubModel(replies(payload)) as stub:
            response = ClaudeJudge(client_for(stub)).answer(self.request())
        by_id = {a.question_id: a for a in response.answers}
        self.assertEqual(by_id["step.goal_reachable"].value, ABSTAIN)
        self.assertEqual(by_id["step.goal_reachable"].confidence, 0.0)

    def test_the_schema_constrains_the_value_to_the_options_offered(self) -> None:
        with StubModel(replies('{"answers": []}')) as stub:
            ClaudeJudge(client_for(stub)).answer(self.request())
        schema = stub.requests[-1]["output_config"]["format"]["schema"]
        enum = schema["properties"]["answers"]["items"]["properties"]["value"]["enum"]
        self.assertIn("yes", enum)
        self.assertIn("no", enum)
        self.assertIn(ABSTAIN, enum)
        self.assertEqual(
            sorted(
                schema["properties"]["answers"]["items"]["properties"]["question_id"][
                    "enum"
                ]
            ),
            ["step.goal_reachable", "step.plausible_attempt"],
        )

    def test_all_questions_travel_in_one_request(self) -> None:
        # §6.3 rule 6: one request, one state, many independent questions.
        with StubModel(replies('{"answers": []}')) as stub:
            ClaudeJudge(client_for(stub)).answer(self.request())
        self.assertEqual(len(stub.requests), 1)
        prompt = stub.last_prompt_text()
        self.assertIn("step.plausible_attempt", prompt)
        self.assertIn("step.goal_reachable", prompt)

    def test_the_profile_is_scoped_to_the_engine_and_its_version(self) -> None:
        # §7: a model change moves calibration errors, so reusing one engine's
        # calibration for another applies a correction fitted to different
        # errors. The profile id is what makes that impossible.
        with StubModel(replies('{"answers": []}')) as stub:
            judge = ClaudeJudge(client_for(stub))
        self.assertEqual(judge.profile_id(), "claude-judge@claude-opus-5")

    def test_an_empty_batch_makes_no_request(self) -> None:
        with StubModel(replies('{"answers": []}')) as stub:
            response = ClaudeJudge(client_for(stub)).answer(
                JudgeRequest(state_id="s", state_text="", questions=[])
            )
        self.assertEqual(stub.requests, [])
        self.assertEqual(response.answers, [])


@requires_sdk
class TheEndpointCheck(unittest.TestCase):
    """Whether an endpoint can run a probe at all, asked before a run starts.

    The failure this exists for was found by pointing the product at a real
    gateway: it accepts a schema-constrained request, answers it, and returns
    prose instead of the object. Every step of a run then fails — correctly, via
    ``ProbeUnusable`` — but only after somebody's application and a browser have
    been started to discover it, and after a run has been paid for.
    """

    def setUp(self) -> None:
        # The image's colour and shape are random per check; these fixtures
        # answer red/square.
        patcher = patch(
            "clickthrough.model.client._new_vision_question",
            return_value=("red", "square"),
        )
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_both_capabilities_passing_is_what_ok_means(self) -> None:
        with StubModel(
            scripted(
                '{"action": "done", "reasoning": "ready"}',
                '{"colour": "red", "shape": "square"}',
            )
        ) as stub:
            check = client_for(stub).check_endpoint()
        self.assertTrue(check.structured_ok, check.detail)
        self.assertTrue(check.vision_ok, check.detail)
        self.assertTrue(check.ok, check.detail)

    def test_prose_where_the_schema_asked_for_an_object_fails(self) -> None:
        with StubModel(replies("done — the connection is working.")) as stub:
            check = client_for(stub).check_endpoint()
        self.assertFalse(check.ok)
        self.assertFalse(check.structured_ok)
        self.assertIn("does not honour the requested output schema", check.detail)
        # The reply is quoted, because it is the thing that tells an operator
        # the endpoint is the problem and the probe is not.
        self.assertIn("connection is working", check.reply_text)

    def test_an_object_without_the_field_every_step_needs_fails(self) -> None:
        with StubModel(replies('{"something": "else"}')) as stub:
            check = client_for(stub).check_endpoint()
        self.assertFalse(check.ok)
        self.assertFalse(check.structured_ok)

    def test_an_endpoint_that_cannot_see_fails_even_though_it_answers(self) -> None:
        """The failure that would have been published as an interface finding.

        A gateway that accepts an image block and drops it leaves the probe
        blind. Every step then abstains, and a run of abstentions is a report
        saying nobody could navigate an application that is perfectly
        navigable. It is invisible from the reply — the model answers
        confidently either way — so it is asked for a random shape it cannot see.
        """
        with StubModel(
            scripted(
                '{"action": "done", "reasoning": "ready"}',
                '{"colour": "blue", "shape": "circle"}',  # not the red square
            )
        ) as stub:
            check = client_for(stub).check_endpoint()
        self.assertTrue(check.structured_ok, "the endpoint did answer structurally")
        self.assertFalse(check.vision_ok)
        self.assertFalse(check.ok, "answering is not seeing")
        self.assertIn("does not deliver images", check.detail)
        self.assertIn("blue", check.vision_answer)

    def test_a_model_that_says_it_cannot_see_fails_the_check(self) -> None:
        with StubModel(
            scripted(
                '{"action": "done", "reasoning": "ready"}',
                "I can't see the image you've attached.",
            )
        ) as stub:
            check = client_for(stub).check_endpoint()
        self.assertFalse(check.vision_ok)
        self.assertFalse(check.ok)

    def test_the_check_names_the_model_that_actually_answered(self) -> None:
        """A gateway that answers under another name is worth seeing.

        The configured model was `claude-opus-5` and the endpoint served
        `deepseek-v4-pro`; every provenance claim downstream inherits that, so
        the check reports both rather than only the one that was asked for.
        """
        both = '{"action": "done", "reasoning": "x", "colour": "red", "shape": "square"}'
        with StubModel(lambda _r: Reply(text=both, model="deepseek-v4-pro")) as stub:
            check = client_for(stub).check_endpoint()
        self.assertTrue(check.ok, check.detail)
        self.assertEqual(check.model_identity, ModelConfig().model)
        self.assertEqual(check.model_version, "deepseek-v4-pro")

    def test_an_unreachable_endpoint_is_a_failed_check_not_a_traceback(self) -> None:
        """The caller's next move is the same either way; a traceback is worse."""
        import anthropic

        client = ModelClient(
            ModelConfig(),
            sdk=anthropic.Anthropic(
                api_key="k", base_url="http://127.0.0.1:9", max_retries=0, timeout=2.0
            ),
        )
        check = client.check_endpoint()
        self.assertFalse(check.ok)
        self.assertIn("could not be reached", check.detail)


if __name__ == "__main__":
    unittest.main()
