"""The folder-and-goal path: point it at an app, state a goal, watch it try. §2.1.

This is the product, and the property under test is the one that defines it:
**the agent that does the navigating is told nothing about the application.** It
gets the goal and the screen, and nothing else. Everything here is aimed at that
claim, because it is easy to break by accident and invisible when broken — a
probe handed a tidy list of the page's controls would simply do better, and the
better numbers would look like a better product.

The model is a wire-protocol stub, so what is verified is the path — what the
probe was shown, what it produced, what the trace recorded — and not how well a
model navigates. That distinction is the whole of §1b.

Skipped without the browser and model extras.
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from clickthrough.model.client import ModelClient
from clickthrough.model.config import available as model_available
from clickthrough.orchestrator import Orchestrator, RunPlan
from clickthrough.schema import ActionKind, FailureClass, Outcome, Scenario
from clickthrough.store import TraceStore
from clickthrough.target import LaunchSpec, launch
from clickthrough.vlm.computer_use import ComputerUsePolicy, png_size

from tests.stub_model import StubModel, image_blocks, replies, scripted

try:
    from clickthrough.runner.playwright_browser import available as browser_available
except ImportError:  # pragma: no cover
    browser_available = lambda: False  # noqa: E731

DEMO_APP = pathlib.Path(__file__).resolve().parent.parent / "fixtures" / "demo_app"
GOAL = "Create a workspace"

requires_both = unittest.skipUnless(
    browser_available() and model_available(),
    "the browser and model extras are both required",
)

CLICK = (
    '{"action": "click", "x": 240, "y": 380, "text": "", "scroll_delta": 0, '
    '"target": "Get started", "reasoning": "the goal is to create something", '
    '"confidence": 0.8}'
)
DONE = (
    '{"action": "done", "x": 0, "y": 0, "text": "", "scroll_delta": 0, '
    '"target": "", "reasoning": "the workspace exists", "confidence": 0.9}'
)


@requires_both
class ExploreRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Static HTML, so the launcher serves the folder itself: no Node, no
        # network, and the point under test is the run, not a toolchain.
        cls.target = launch(LaunchSpec(folder=DEMO_APP))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.target.stop()

    def _run(self, replies: list[str], runs: int = 1):
        import anthropic

        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root / "runs")
        scenario = Scenario(
            id="explore-create-a-workspace",
            tenant_id="local",
            goal_text=GOAL,
            success_condition="A workspace exists.",
        )
        with StubModel(scripted(*replies)) as stub:
            sdk = anthropic.Anthropic(
                api_key="stub-key", base_url=stub.base_url, max_retries=0, timeout=20.0
            )
            client = ModelClient(sdk=sdk)

            def factory(_app):
                from clickthrough.runner.playwright_browser import PlaywrightBrowser

                return PlaywrightBrowser(
                    None,
                    self.target.base_url,
                    store=store,
                    record_video=False,
                    headless=True,
                )

            report = Orchestrator(store, factory).execute(
                RunPlan(
                    scenario=scenario,
                    app=None,
                    policy_factory=lambda: ComputerUsePolicy(client),
                    n_runs=runs,
                    start_url=self.target.base_url + "/",
                )
            )
            return store, report, stub, client

    def test_a_model_that_answers_in_prose_is_an_infrastructure_failure(self) -> None:
        """The bug the first real run found, at the level it was found at.

        A reply carrying no action used to fall through to the click branch,
        where ``_int(None)`` made it a click at (0, 0): a step in the trace,
        recorded as evidence, that changed nothing. A cohort of those is a
        report saying the agent could not infer a productive action on any
        screen — the strongest finding this tool can make — when the truth is
        that the model never answered. It is a harness fault, so it has to be
        classified as one and kept out of every application metric.
        """
        store, report, _, _ = self._run(["I would click the button at (240, 380)."])
        self.assertEqual(report.app_runs, 0, "a non-answer became an application run")
        self.assertEqual(report.infra_runs, 1)
        run = store.load_run(report.run_ids[0])
        self.assertIs(run.failure_class, FailureClass.INFRA)
        notes = " ".join(run.notes)
        self.assertIn("ProbeUnusable", notes)
        # The reply is quoted, so an operator can see the endpoint answered in
        # prose rather than going looking for a fault in their application.
        self.assertIn("I would click the button", notes)

    # -- the wall ---------------------------------------------------------

    def test_the_probe_is_told_nothing_about_the_application(self) -> None:
        """The product's defining property, and the easiest thing to break.

        The page's own markup, and its text as *text*, must not appear in what
        the model is sent. The words are on the screen and the model sees them —
        in the image. Seeing them as a machine-readable listing is a different
        thing, and it is the difference between measuring what an ignorant agent
        can find and measuring what a well-briefed one can.
        """
        _, _, stub, _ = self._run([CLICK, DONE])
        prompts = "\n".join(stub.prompt_texts())
        for source_artifact in (
            "<html", "<!DOCTYPE", "<a ", "class=", "href=", "<style",
        ):
            self.assertNotIn(
                source_artifact, prompts, f"the prompt leaked markup: {source_artifact!r}"
            )
        # The control's own label is on the screen, so the image carries it —
        # but *we* must never have supplied it. Checked on the first request,
        # where the only possible source would be us; later requests contain the
        # agent's own account of what it did, which is its memory, not our hint.
        self.assertNotIn("Get started", stub.prompt_texts()[0])

    def test_the_probe_is_sent_the_goal_and_an_image(self) -> None:
        _, _, stub, _ = self._run([CLICK, DONE])
        prompt = stub.last_prompt_text()
        self.assertIn(GOAL, prompt)
        self.assertTrue(image_blocks(stub.requests[0]), "no screenshot was sent")

    def test_the_probe_is_told_the_size_of_the_image_it_is_answering_about(self) -> None:
        # It answers in image pixels, so it has to be told what those pixels
        # are — otherwise a coordinate is a number with no frame of reference.
        _, _, stub, _ = self._run([CLICK, DONE])
        png = image_blocks(stub.requests[0])[0]["source"]["data"]
        import base64

        width, height = png_size(base64.b64decode(png))
        self.assertGreater(width, 0)
        self.assertIn(f"{width} x {height} pixels", stub.requests[0] and stub.prompt_texts()[0])

    # -- the run ----------------------------------------------------------

    def test_a_coordinate_click_is_recorded_as_a_coordinate(self) -> None:
        store, report, _, _ = self._run([CLICK, DONE])
        run = store.load_run(report.run_ids[0])
        click = next(s for s in run.steps if s.action.kind is ActionKind.CLICK)
        self.assertEqual(click.action.point, (240, 380))
        # A point and a ref are different claims. Nothing invented a ref for a
        # click that was made at an address.
        self.assertIsNone(click.action.target_node_ref)
        self.assertEqual(click.action.believed_label, "Get started")

    def test_the_click_point_survives_a_write_and_read(self) -> None:
        store, report, _, _ = self._run([CLICK, DONE])
        raw = json.loads((store.root / report.run_ids[0] / "run.json").read_text("utf-8"))
        points = [
            s["action"].get("point")
            for s in raw["steps"]
            if s["action"].get("point")
        ]
        self.assertEqual(points, [[240, 380]])

    def test_declaring_completion_is_a_reached_goal(self) -> None:
        # The probe has no goal URL to compare against, so it declares
        # completion and the claim is recorded for the reviewer to check (§4.1).
        store, report, _, _ = self._run([CLICK, DONE])
        run = store.load_run(report.run_ids[0])
        self.assertIs(run.outcome, Outcome.GOAL_REACHED)
        self.assertIs(run.steps[-1].action.kind, ActionKind.DONE)

    def test_abandoning_is_not_reaching_the_goal(self) -> None:
        abandon = (
            '{"action": "abandon", "x": 0, "y": 0, "text": "", "scroll_delta": 0, '
            '"target": "", "reasoning": "nothing here", "confidence": 0.3}'
        )
        store, report, _, _ = self._run([abandon])
        run = store.load_run(report.run_ids[0])
        self.assertIs(run.outcome, Outcome.ABANDONED)

    def test_the_run_captures_screenshots_of_the_page_it_was_shown(self) -> None:
        store, report, _, _ = self._run([CLICK, DONE])
        run = store.load_run(report.run_ids[0])
        pngs = [s.screenshot_png for s in run.steps if s.screenshot_png]
        self.assertTrue(pngs)
        data = (store.root / pngs[0]).read_bytes()
        width, height = png_size(data)
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)

    def test_the_trace_records_where_each_run_ended(self) -> None:
        store, report, _, _ = self._run([CLICK, DONE], runs=2)
        self.assertEqual(len(report.run_ids), 2)
        for run_id in report.run_ids:
            run = store.load_run(run_id)
            self.assertTrue(run.final_state_ref, "a run with no ending state")

    def test_the_scenario_is_persisted_with_the_goal_the_user_typed(self) -> None:
        store, _, _, _ = self._run([CLICK, DONE])
        saved = store.load_scenario("explore-create-a-workspace")
        self.assertEqual(saved.goal_text, GOAL)
        self.assertIsNone(saved.app_ref)


@requires_both
class TheProbesOwnAccount(unittest.TestCase):
    """What the probe says it did, recorded for the model-derived metric (§3)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.target = launch(LaunchSpec(folder=DEMO_APP))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.target.stop()

    def test_each_step_leaves_a_record_naming_what_it_aimed_at(self) -> None:
        import anthropic

        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root / "runs")
        scenario = Scenario(id="s", tenant_id="t", goal_text=GOAL, success_condition="x")
        with StubModel(scripted(CLICK, DONE)) as stub:
            client = ModelClient(
                sdk=anthropic.Anthropic(
                    api_key="k", base_url=stub.base_url, max_retries=0, timeout=20.0
                )
            )
            from clickthrough.runner.playwright_browser import PlaywrightBrowser

            Orchestrator(
                store,
                lambda _app: PlaywrightBrowser(
                    None, self.target.base_url, store=store, record_video=False
                ),
            ).execute(
                RunPlan(
                    scenario=scenario,
                    app=None,
                    policy_factory=lambda: ComputerUsePolicy(client),
                    n_runs=1,
                    start_url=self.target.base_url + "/",
                )
            )
        run = store.load_run("s-claude-computer-use-chromium-00")
        raw = store.read_artifact(f"{run.id}/steps/0000.probe.json", "")
        record = json.loads(raw)
        self.assertEqual(record["point"], [240, 380])
        self.assertEqual(record["target"], "Get started")
        self.assertFalse(record["abstained"])


@requires_both
class TheEndpointIsCheckedBeforeAnythingStarts(unittest.TestCase):
    """A run whose endpoint cannot answer in the probe's shape starts nothing.

    The cost of finding that out should be one cheap call — not somebody's
    application booting, a browser launching, and a run being paid for. The
    folder this points at does not exist, so a preflight that did *not* run
    would fail as a launch error instead; that is what lets this test tell the
    two apart rather than merely asserting a message.
    """

    def test_it_refuses_before_launching_the_application(self) -> None:
        import os
        from unittest import mock

        from clickthrough.runapp import RunUnavailable, execute_explore

        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root / "runs")
        scenario = Scenario(id="s", tenant_id="t", goal_text=GOAL, success_condition="x")
        with StubModel(replies("done — the connection is working.")) as stub:
            env = {
                "ANTHROPIC_API_KEY": "stub-key",
                "ANTHROPIC_BASE_URL": stub.base_url,
                # Hermetic: a provider stored in the real home (Ollama, say)
                # would otherwise win over the stub and make this test depend
                # on what is running on the machine.
                "CLICKTHROUGH_PROVIDER": "anthropic",
                "CLICKTHROUGH_HOME": str(root / "home"),
            }
            with mock.patch.dict(os.environ, env, clear=False):
                with self.assertRaises(RunUnavailable) as caught:
                    execute_explore(
                        store, scenario, folder=root / "no-such-application", agents=1
                    )
        message = str(caught.exception)
        self.assertIn("does not honour the requested output schema", message)
        self.assertIn("Nothing was started", message)


class AnAnswerThatIsNotAnAction(unittest.TestCase):
    """A reply with no usable action fails. It never becomes a click.

    Checked at the probe rather than only end to end, because this is the one
    seam where a plumbing fault could be published as a finding about an
    interface — and it needs no browser, since nothing here should ever get
    that far.
    """

    def _observation(self):
        from clickthrough.vlm.base import Observation

        # A header `png_size` can read, so the probe believes it was shown a
        # screen of known size. Nothing here decodes the image.
        png = (
            b"\x89PNG\r\n\x1a\n"
            + (4).to_bytes(4, "big")
            + b"IHDR"
            + (800).to_bytes(4, "big")
            + (600).to_bytes(4, "big")
        )
        return Observation(
            goal_text="Create a workspace",
            screen_text="",
            controls=(),
            current_url="http://localhost/",
            step_index=0,
            screenshot_png=png,
        )

    def _policy(self, *, data, text="", stop_reason=""):
        from clickthrough.model.client import ModelReply
        from clickthrough.vlm.computer_use import ComputerUsePolicy

        class _Config:
            model = "stub-model"

        class _Client:
            config = _Config()

            def complete(self, **_kwargs):
                return ModelReply(
                    text=text,
                    data=data,
                    model_version="stub-model",
                    stop_reason=stop_reason,
                    cost_usd=0.0,
                )

        return ComputerUsePolicy(_Client())

    def test_an_empty_reply_cut_off_by_the_token_ceiling_says_so(self) -> None:
        """The actionable failure: raise the cap, do not retry.

        Found by a 34-step run against a live site that died here. The probe
        used to pass max_tokens=2048 while the configured ceiling was 16000, so
        a step whose thinking ran long spent the budget before writing anything.
        The message named the symptom — "The reply was: (empty)" — and not the
        cause, which is the difference between a five-second fix and a hunt.
        """
        from clickthrough.vlm.computer_use import ProbeUnusable

        policy = self._policy(data=None, text="", stop_reason="max_tokens")
        with self.assertRaises(ProbeUnusable) as caught:
            policy.decide(self._observation())
        message = str(caught.exception)
        self.assertIn("token ceiling", message)
        self.assertIn("CLICKTHROUGH_MAX_TOKENS", message)

    def test_a_reply_with_no_action_raises_rather_than_clicking(self) -> None:
        from clickthrough.vlm.computer_use import ProbeUnusable

        policy = self._policy(data=None, text="I would click the button at (240, 380).")
        with self.assertRaises(ProbeUnusable) as caught:
            policy.decide(self._observation())
        message = str(caught.exception)
        self.assertIn("no usable action", message)
        self.assertIn("I would click the button", message)

    def test_an_unknown_verb_is_not_read_as_a_click(self) -> None:
        from clickthrough.vlm.computer_use import ProbeUnusable

        policy = self._policy(data={"action": "press", "x": 240, "y": 380})
        with self.assertRaises(ProbeUnusable):
            policy.decide(self._observation())

    def test_an_empty_object_is_not_read_as_a_click(self) -> None:
        from clickthrough.vlm.computer_use import ProbeUnusable

        policy = self._policy(data={})
        with self.assertRaises(ProbeUnusable):
            policy.decide(self._observation())

    def test_a_real_click_is_still_a_click(self) -> None:
        policy = self._policy(
            data={"action": "click", "x": 240, "y": 380, "target": "Get started"}
        )
        action = policy.decide(self._observation())
        self.assertIs(action.kind, ActionKind.CLICK)
        self.assertEqual(action.point, (240, 380))

    def test_abandoning_stays_an_abstention_and_not_a_failure(self) -> None:
        """The model saying it sees no way forward is evidence, not a fault.

        The distinction the failure exists to protect: one is a statement about
        the screen, the other is not a statement at all.
        """
        policy = self._policy(
            data={"action": "abandon", "reasoning": "nothing here leads there"}
        )
        action = policy.decide(self._observation())
        self.assertIs(action.kind, ActionKind.ABANDON)


if __name__ == "__main__":
    unittest.main()
