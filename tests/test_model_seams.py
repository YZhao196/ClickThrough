"""The model-backed seams, exercised against a wire-protocol stub.

Three components need a model — the vision probe, the reviewer, and the judge —
and this file is what stops them being scaffolding. Every request here is built
by the real SDK, sent over real HTTP, and parsed from a real response; only the
*responder* is hand-written. So the plumbing is genuinely tested and the model's
judgement is not, which is the same line the design draws everywhere else.

The test that matters most is
``test_the_prompt_never_contains_a_control_ref``. The refs name their own
purpose — ``l.open`` is an "open" control in a way a bare glyph is not — so a
probe shown them would find the unlabelled-icon and hover-hidden defects the
fixture exists to hide, and the comprehension rate would be measured against a
probe that had been quietly told the answers.

Skipped, not passed, when the optional ``anthropic`` extra is absent.
"""

from __future__ import annotations

import unittest

from clickthrough.model.config import ModelConfig, sdk_available
from clickthrough.model.client import (
    ModelClient,
    ModelRefused,
    Usage,
)
from clickthrough.schema import ActionKind
from clickthrough.vlm.anthropic import ACTION_SCHEMA, ClaudeVisionPolicy
from clickthrough.vlm.base import Control, Observation, assert_observation_clean

from tests.stub_model import Reply, StubModel, image_blocks, replies

requires_sdk = unittest.skipUnless(
    sdk_available(), "the optional anthropic extra is not installed"
)


def png_bytes(caption: str | None = None) -> bytes:
    """A structurally valid PNG, optionally carrying a tEXt chunk."""
    out = b"\x89PNG\r\n\x1a\n"
    if caption is not None:
        payload = b"tEXt" + b"note\x00" + caption.encode("utf-8")
        out += len(payload).to_bytes(4, "big") + payload + b"\x00\x00\x00\x00"
    return out + (0).to_bytes(4, "big") + b"IEND" + b"\x00\x00\x00\x00"


_UNSET = object()


def observation(*labels: tuple[str, str], screenshot: object = _UNSET) -> Observation:
    """An observation over ``(ref, label)`` pairs.

    A sentinel rather than ``None`` as the default, so that a test can say "a
    screen with no pixels" and mean it. Conflating the two would have made the
    missing-screenshot case untestable, which is the case that matters.
    """
    return Observation(
        goal_text="Invite a teammate.",
        screen_text="(rendered text)",
        controls=tuple(
            Control(ref=ref, role="button", label=label) for ref, label in labels
        ),
        current_url="/app/team",
        step_index=0,
        screenshot_png=png_bytes() if screenshot is _UNSET else screenshot,
    )


def client_for(stub: StubModel, model: str = "claude-opus-5") -> ModelClient:
    import anthropic

    sdk = anthropic.Anthropic(
        api_key="stub-key", base_url=stub.base_url, max_retries=0, timeout=10.0
    )
    return ModelClient(ModelConfig(model=model, max_tokens=1024), sdk=sdk)


@requires_sdk
class TestTheClient(unittest.TestCase):
    def test_a_reply_is_parsed_and_priced(self) -> None:
        with StubModel(replies("hello")) as stub:
            client = client_for(stub)
            reply = client.complete(system="s", content="c")
        self.assertEqual(reply.text, "hello")
        self.assertEqual(reply.model_version, "claude-opus-5")
        self.assertEqual(reply.usage.input_tokens, 120)
        # 120 input at $5/1M plus 40 output at $25/1M.
        self.assertAlmostEqual(reply.cost_usd, 120 * 5e-6 + 40 * 25e-6, places=8)
        self.assertTrue(reply.request_id.startswith("req_stub_"))

    def test_cost_accumulates_across_calls(self) -> None:
        with StubModel(replies("{}")) as stub:
            client = client_for(stub)
            client.complete(system="s", content="one")
            client.complete(system="s", content="two")
        report = client.spend_report()
        self.assertEqual(report["calls"], 2)
        self.assertEqual(report["tokens"]["input_tokens"], 240)
        self.assertGreater(report["cost_usd"], 0)

    def test_an_unknown_model_reports_tokens_and_no_price(self) -> None:
        with StubModel(replies("{}")) as stub:
            client = client_for(stub, model="a-model-nobody-priced")
            reply = client.complete(system="s", content="c")
        self.assertIsNone(reply.cost_usd)
        self.assertFalse(client.spend_report()["priced"])

    def test_a_refusal_is_raised_rather_than_answered(self) -> None:
        # §9: an answer must never appear in the report under a model identity
        # that did not give it, so a declined request is a recorded refusal and
        # not a quiet re-ask.
        with StubModel(lambda _r: Reply(stop_reason="refusal", refusal_category="cyber")) as stub:
            client = client_for(stub)
            with self.assertRaises(ModelRefused) as ctx:
                client.complete(system="s", content="c")
        self.assertIn("cyber", str(ctx.exception))

    def test_a_structured_request_carries_its_schema(self) -> None:
        with StubModel(replies('{"action": "abstain"}')) as stub:
            client = client_for(stub)
            reply = client.complete(system="s", content="c", schema=ACTION_SCHEMA)
        sent = stub.requests[-1]
        fmt = sent["output_config"]["format"]
        self.assertEqual(fmt["type"], "json_schema")
        self.assertEqual(fmt["schema"]["additionalProperties"], False)
        self.assertEqual(reply.data, {"action": "abstain"})

    def test_the_system_prompt_is_marked_cacheable(self) -> None:
        # Every step of every run re-sends the same system text; §4.5 makes the
        # reviewer a cost centre, and an uncached stable prefix is money.
        with StubModel(replies("{}")) as stub:
            client_for(stub).complete(system="stable text", content="c")
        system = stub.requests[-1]["system"]
        self.assertEqual(system[0]["cache_control"], {"type": "ephemeral"})

    def test_an_image_is_sent_as_an_image_block(self) -> None:
        with StubModel(replies("{}")) as stub:
            client_for(stub).complete(system="s", content="c", images=[png_bytes()])
        blocks = image_blocks(stub.requests[-1])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["source"]["media_type"], "image/png")
        self.assertTrue(blocks[0]["source"]["data"])

    def test_effort_is_sent_for_a_model_that_takes_it(self) -> None:
        with StubModel(replies("{}")) as stub:
            client_for(stub).complete(system="s", content="c")
        self.assertEqual(stub.requests[-1]["output_config"]["effort"], "high")

    def test_effort_is_omitted_for_a_model_that_rejects_it(self) -> None:
        # Haiku 4.5 errors on the effort parameter; sending it would be a 400.
        with StubModel(replies("{}")) as stub:
            client_for(stub, model="claude-haiku-4-5").complete(system="s", content="c")
        self.assertNotIn("effort", stub.requests[-1].get("output_config", {}))

    def test_an_api_error_surfaces_rather_than_being_swallowed(self) -> None:
        import anthropic

        with StubModel(lambda _r: Reply(status=400, error_message="bad schema")) as stub:
            with self.assertRaises(anthropic.BadRequestError):
                client_for(stub).complete(system="s", content="c")


@requires_sdk
class TestTheVisionProbe(unittest.TestCase):
    def test_the_prompt_never_contains_a_control_ref(self) -> None:
        """The refs name their own purpose. A probe shown them is not inferring."""
        with StubModel(replies('{"action": "click", "control_index": 1, "text": "", '
                               '"scroll_delta": 0, "reasoning": "r", "confidence": 0.9}')) as stub:
            policy = ClaudeVisionPolicy(client_for(stub))
            policy.decide(
                observation(
                    ("t.invite", "Invite a teammate"),
                    ("d.bell", ""),
                    ("l.open", "Open"),
                )
            )
            prompt = stub.last_prompt_text()
        for ref in ("t.invite", "d.bell", "l.open"):
            self.assertNotIn(ref, prompt, f"the prompt leaked the ref {ref!r}")
        # The affordances themselves are legitimate — an accessibility tree
        # gives a real agent the same thing.
        self.assertIn("Invite a teammate", prompt)
        self.assertIn("(no accessible name)", prompt)

    def test_it_maps_the_chosen_index_back_to_the_right_ref(self) -> None:
        with StubModel(replies('{"action": "click", "control_index": 2, "text": "", '
                               '"scroll_delta": 0, "reasoning": "r", "confidence": 0.8}')) as stub:
            policy = ClaudeVisionPolicy(client_for(stub), vary_ordering=False)
            action = policy.decide(
                observation(("a.first", "First"), ("b.second", "Second"))
            )
        self.assertIs(action.kind, ActionKind.CLICK)
        self.assertEqual(action.target_node_ref, "b.second")
        # §3: retained so a human can verify the agent read the screen it was
        # shown, and so a mislabelled control can be attributed.
        self.assertEqual(action.believed_label, "Second")

    def test_abstaining_ends_the_run(self) -> None:
        with StubModel(replies('{"action": "abstain", "control_index": 0, "text": "", '
                               '"scroll_delta": 0, "reasoning": "nothing fits", '
                               '"confidence": 0.2}')) as stub:
            policy = ClaudeVisionPolicy(client_for(stub))
            action = policy.decide(observation(("a.one", "One")))
        self.assertIs(action.kind, ActionKind.ABANDON)
        self.assertTrue(policy.probe_record()["abstained"])

    def test_an_out_of_range_index_counts_as_an_abstention(self) -> None:
        # The probe named a control that is not on the screen. That is the same
        # measurement as saying so — no productive action was inferred — and
        # recording it as a click on nothing would invent a hit-target miss.
        with StubModel(replies('{"action": "click", "control_index": 9, "text": "", '
                               '"scroll_delta": 0, "reasoning": "r", "confidence": 0.9}')) as stub:
            policy = ClaudeVisionPolicy(client_for(stub))
            action = policy.decide(observation(("a.one", "One")))
        self.assertIs(action.kind, ActionKind.ABANDON)
        self.assertEqual(policy.probe_record()["unresolved_index"], 9)

    def test_scrolling_is_a_scroll(self) -> None:
        with StubModel(replies('{"action": "scroll", "control_index": 0, "text": "", '
                               '"scroll_delta": 700, "reasoning": "r", "confidence": 0.5}')) as stub:
            policy = ClaudeVisionPolicy(client_for(stub))
            action = policy.decide(observation(("a.one", "One")))
        self.assertIs(action.kind, ActionKind.SCROLL)
        self.assertEqual(action.scroll_delta, 700)

    def test_typing_carries_the_text_it_invented(self) -> None:
        with StubModel(replies('{"action": "type", "control_index": 1, '
                               '"text": "ada@example.com", "scroll_delta": 0, '
                               '"reasoning": "r", "confidence": 0.7}')) as stub:
            policy = ClaudeVisionPolicy(client_for(stub), vary_ordering=False)
            action = policy.decide(observation(("f.email", "Their email")))
        self.assertIs(action.kind, ActionKind.TYPE)
        self.assertEqual(action.text, "ada@example.com")

    def test_a_missing_screenshot_is_refused_rather_than_faked(self) -> None:
        # Falling back to the rendered text would report a better comprehension
        # rate than the deployment can achieve, which is the failure this whole
        # component exists to remove.
        with StubModel(replies("{}")) as stub:
            policy = ClaudeVisionPolicy(client_for(stub))
            with self.assertRaises(RuntimeError) as ctx:
                policy.decide(observation(("a.one", "One"), screenshot=None))
            self.assertIn("screenshot", str(ctx.exception))
            self.assertEqual(stub.requests, [], "no request should have been made")

    def test_the_listing_order_varies_across_runs(self) -> None:
        # N runs must be N draws (§3), and this model exposes no sampling
        # control. Order is presentation, not knowledge, so it is the one thing
        # that can legitimately vary.
        payload = ('{"action": "click", "control_index": 1, "text": "", '
                   '"scroll_delta": 0, "reasoning": "r", "confidence": 0.5}')
        controls = tuple(
            (f"c.{i}", f"Control {i}") for i in range(6)
        )
        with StubModel(replies(payload)) as stub:
            policy = ClaudeVisionPolicy(client_for(stub))
            seen = set()
            for seed in range(4):
                policy.reset(seed=seed)
                policy.decide(observation(*controls))
                seen.add(
                    tuple(
                        line.strip()
                        for line in stub.last_prompt_text().splitlines()
                        if line.strip().startswith(tuple("123456789"))
                    )
                )
        self.assertGreater(len(seen), 1, "the seed did not vary the listing")

    def test_every_run_asks_the_same_question(self) -> None:
        # Varying presentation must not vary the *information*: the goal, the
        # screen, and the affordance set are identical across runs.
        payload = ('{"action": "click", "control_index": 1, "text": "", '
                   '"scroll_delta": 0, "reasoning": "r", "confidence": 0.5}')
        with StubModel(replies(payload)) as stub:
            policy = ClaudeVisionPolicy(client_for(stub))
            for seed in (1, 2, 3):
                policy.reset(seed=seed)
                policy.decide(observation(("a.one", "One"), ("b.two", "Two")))
            prompts = stub.prompt_texts()
        for prompt in prompts:
            self.assertIn("Invite a teammate.", prompt)
            self.assertIn("/app/team", prompt)
            self.assertIn("One", prompt)
            self.assertIn("Two", prompt)


class TestTheWallOnPixels(unittest.TestCase):
    """A byte channel is a channel. It gets its own guard."""

    def test_a_screenshot_carrying_a_route_in_its_metadata_is_refused(self) -> None:
        rigged = png_bytes(caption="see minimal path for the expected action")
        with self.assertRaises(AssertionError) as ctx:
            assert_observation_clean(observation(("a.one", "One"), screenshot=rigged))
        self.assertIn("metadata", str(ctx.exception))

    def test_a_screenshot_carrying_a_repository_token_is_refused(self) -> None:
        rigged = png_bytes(caption="source is github.com/northwind/app")
        with self.assertRaises(AssertionError):
            assert_observation_clean(
                observation(("a.one", "One"), screenshot=rigged),
                forbidden=["github.com/northwind/app"],
            )

    def test_an_ordinary_screenshot_passes(self) -> None:
        assert_observation_clean(observation(("a.one", "One"), screenshot=png_bytes()))


class TestUsageArithmetic(unittest.TestCase):
    def test_cache_reads_are_discounted_and_writes_are_not(self) -> None:
        usage = Usage(
            input_tokens=0,
            cache_creation_input_tokens=1000,
            cache_read_input_tokens=1000,
        )
        cost = usage.cost_usd((5.00, 25.00))
        expected = 1000 * 5e-6 * 1.25 + 1000 * 5e-6 * 0.10
        self.assertAlmostEqual(cost, expected, places=8)

    def test_an_unpriced_model_yields_no_dollars(self) -> None:
        self.assertIsNone(Usage(input_tokens=10).cost_usd(None))


if __name__ == "__main__":
    unittest.main()
