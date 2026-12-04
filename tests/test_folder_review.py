"""The reviewer for an application nobody has a model of, exercised on a stub.

Same line as ``test_model_layers.py``: the request is built by the real SDK and
sent over real HTTP, so the plumbing is tested and the model's judgement is not.

The properties under test are the ones that keep §2.7 sound on the folder path:

- **The model may not originate an observation.** A step it names that the run
  did not take creates nothing (§4.1, §5).
- **A citation is resolved against the folder before it is kept.** One that does
  not resolve is discarded and recorded, never published (§4.5).
- **Retrieval is bounded and derived from the traversed routes.** A file no
  traversed route names is not read (§4.2).

The trace is written by hand rather than produced by a browser: the reviewer's
input is the trace, so the trace format is the contract, and this keeps the test
to the model extra alone. Skipped, not passed, without it.
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from clickthrough.model.client import ModelClient
from clickthrough.model.config import sdk_available
from clickthrough.reviewer.base import ReviewResult
from clickthrough.reviewer.folder import FolderReviewer
from clickthrough.schema import (
    Action,
    ActionKind,
    Attributability,
    Outcome,
    Provenance,
    Run,
    Scenario,
    Step,
)
from clickthrough.store import TraceStore

from tests.stub_model import StubModel, replies

requires_sdk = unittest.skipUnless(
    sdk_available(), "the optional anthropic extra is not installed"
)

DEMO_APP = pathlib.Path(__file__).resolve().parent.parent / "fixtures" / "demo_app"
RUN_ID = "explore-create-a-workspace-claude-computer-use-chromium-00"
# Retrieval and citation resolution never reach the model, so the tests for them
# stand a bare object in for the client rather than starting a stub server.
_NO_MODEL = object()

NECESSARY_ROUTE = '["/", "/signup.html", "/workspace.html"]'


def client_for(stub: StubModel) -> ModelClient:
    import anthropic

    sdk = anthropic.Anthropic(
        api_key="stub-key", base_url=stub.base_url, max_retries=0, timeout=10.0
    )
    return ModelClient(sdk=sdk)


def _reply(step_index: int = 0, source_reference: str = "index.html:23") -> str:
    return (
        '{"necessary_route": %s, '
        '"unnecessary_steps": [{"step_index": %d, '
        '"reason": "Pricing is not on the route to creating a workspace.", '
        '"source_reference": "%s", '
        '"attributability": "agent_erred", "confidence": 0.6}], '
        '"reasoning": "Home -> Sign up -> Workspace."}'
        % (NECESSARY_ROUTE, step_index, source_reference)
    )


class FolderFixture(unittest.TestCase):
    """A recorded traversal of the demo application, written to a store."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = pathlib.Path(tempfile.mkdtemp())
        cls.store = TraceStore(cls.root / "runs")
        cls.scenario = Scenario(
            id="explore-create-a-workspace",
            tenant_id="local",
            goal_text="Create a workspace",
            success_condition="A workspace exists.",
        )
        cls.recorded_run = _write_run(cls.store)

    def reviewer(self, stub: StubModel) -> FolderReviewer:
        return FolderReviewer(client_for(stub), DEMO_APP)

    def review(self, stub: StubModel) -> tuple[FolderReviewer, ReviewResult]:
        reviewer = self.reviewer(stub)
        return reviewer, reviewer.review_run(
            self.scenario, self.recorded_run, self.store
        )


def _write_run(store: TraceStore) -> Run:
    """One run: Home -> Pricing -> Sign up -> Workspace, then declared done.

    The detour through Pricing is the off-route step the reviewer is expected to
    find; everything is recorded exactly as the coordinate runner writes it.
    """
    steps = [
        Step(
            run_id=RUN_ID,
            index=0,
            action=Action(
                kind=ActionKind.CLICK, point=(240, 560), believed_label="Pricing"
            ),
            timestamp=0.0,
            state_ref="s_index",
        ),
        Step(
            run_id=RUN_ID,
            index=1,
            action=Action(
                kind=ActionKind.CLICK, point=(240, 420), believed_label="Get started"
            ),
            timestamp=1.0,
            state_ref="s_pricing",
            prev_state_ref="s_index",
        ),
        Step(
            run_id=RUN_ID,
            index=2,
            action=Action(
                kind=ActionKind.CLICK,
                point=(240, 600),
                believed_label="Create workspace",
            ),
            timestamp=2.0,
            state_ref="s_signup",
            prev_state_ref="s_pricing",
        ),
        Step(
            run_id=RUN_ID,
            index=3,
            action=Action(kind=ActionKind.DONE),
            timestamp=3.0,
            state_ref="s_workspace",
            prev_state_ref="s_signup",
        ),
    ]
    run = Run(
        id=RUN_ID,
        scenario_id="explore-create-a-workspace",
        agent_model="claude-computer-use",
        substrate="chromium",
        started_at="2026-09-29T00:00:00+00:00",
        ended_at="2026-09-29T00:00:01+00:00",
        outcome=Outcome.GOAL_REACHED,
        final_state_ref="s_workspace",
    )
    run.steps = steps
    states = {
        "s_index": {"screen_id": "/", "title": "Loftly", "route": "/"},
        "s_pricing": {
            "screen_id": "/pricing.html",
            "title": "Pricing",
            "route": "/pricing.html",
        },
        "s_signup": {
            "screen_id": "/signup.html",
            "title": "Create your workspace",
            "route": "/signup.html",
        },
        "s_workspace": {
            "screen_id": "/workspace.html",
            "title": "Your workspace",
            "route": "/workspace.html",
        },
    }
    store.save_run(run)
    for step in steps:
        route = states[step.state_ref]["route"]
        store.save_step_artifact(
            RUN_ID,
            step.index,
            "dom.json",
            json.dumps(
                {
                    "screen_id": route,
                    "route": route,
                    "scroll": 0,
                    "viewport": 800,
                    "visible_refs": [],
                    "overlay_ref": None,
                }
            ),
        )
        store.save_step_artifact(RUN_ID, step.index, "screen.txt", f"screen at {route}")
    store.save_step_artifact(RUN_ID, 0, "states.json", json.dumps(states))
    return run


@requires_sdk
class TestTheFolderReviewer(FolderFixture):
    def test_it_produces_the_necessary_route_and_the_divergence_point(self) -> None:
        with StubModel(replies(_reply())) as stub:
            _, result = self.review(stub)
        self.assertEqual(
            result.necessary_route, ["/", "/signup.html", "/workspace.html"]
        )
        self.assertEqual(result.traversed_route[0], "/")
        # The first recorded screen off the route: the detour through Pricing
        # is what the traversal left on, and /pricing.html is step 1.
        self.assertEqual(result.divergence_step, 1)
        self.assertEqual(result.model_version, "claude-opus-5")

    def test_a_finding_carries_a_trace_fact_and_a_reviewer_judgment(self) -> None:
        with StubModel(replies(_reply())) as stub:
            _, result = self.review(stub)
        self.assertEqual(len(result.findings), 1)
        finding = result.findings[0]
        # The observation is a fact recomputed from the trace.
        self.assertEqual(finding.facts[0].kind.value, "off_path_step")
        self.assertEqual(finding.facts[0].step_index, 0)
        self.assertIs(finding.facts[0].provenance, Provenance.DETERMINISTIC)
        # The reading of it is the model's, and says so. §5.
        judgment = finding.judgments[0]
        self.assertIs(judgment.provenance, Provenance.REVIEWER)
        self.assertEqual(judgment.model_identity, "claude-reviewer")
        self.assertEqual(judgment.value, "agent_erred")
        self.assertIs(finding.attributability, Attributability.AGENT_ERRED)
        # The model's route read never enters the fact. §5.
        self.assertNotIn("necessary_route", finding.facts[0].data)
        self.assertEqual(finding.evidence["timestamp"], 0.0)
        self.assertEqual(finding.evidence["point"], [240, 560])

    def test_a_step_the_run_never_took_creates_nothing(self) -> None:
        # The rule this whole layer runs under: it may judge a recorded action,
        # never invent one (§4.1).
        with StubModel(replies(_reply(step_index=99))) as stub:
            _, result = self.review(stub)
        self.assertEqual(result.findings, [])
        self.assertTrue(
            any("did not record" in note for note in result.notes), result.notes
        )

    def test_a_citation_that_does_not_resolve_is_discarded_not_published(self) -> None:
        with StubModel(replies(_reply(source_reference="web/routes/invented.tsx:42"))) as stub:
            reviewer, result = self.review(stub)
        finding = result.findings[0]
        self.assertIsNone(finding.code_ref)
        self.assertEqual(reviewer.rejected_citations, ["web/routes/invented.tsx:42"])
        self.assertNotIn("web/routes/invented.tsx:42", result.citations)
        self.assertTrue(
            any("does not resolve" in note for note in result.notes), result.notes
        )

    def test_a_resolvable_citation_is_kept(self) -> None:
        with StubModel(replies(_reply(source_reference="index.html:23"))) as stub:
            _, result = self.review(stub)
        self.assertEqual(result.findings[0].code_ref, "index.html:23")
        self.assertIn("index.html:23", result.citations)

    def test_the_model_is_shown_the_recorded_trajectory_and_the_source(self) -> None:
        with StubModel(replies(_reply())) as stub:
            self.review(stub)
            prompt = stub.last_prompt_text()
        self.assertIn("Create a workspace", prompt)
        self.assertIn("index.html", prompt)          # retrieved source
        self.assertIn("/signup.html", prompt)        # a recorded route
        self.assertIn("believed_label", prompt)      # the recorded action
        self.assertIn("rendered_text", prompt)       # the rendered evidence
        # And the wall, stated to the model: it judges only what was recorded.
        self.assertIn("may not claim a control was visible", prompt)

    def test_retrieval_is_bounded(self) -> None:
        # Retrieval and citation resolution never touch the model, so these run
        # without a started stub — and without one they exercise the bound on
        # its own.
        reviewer = FolderReviewer(
            _NO_MODEL, DEMO_APP, budget_files=2, budget_bytes=60_000
        )
        source = reviewer.retrieve(["/", "/signup.html", "/workspace.html"])
        self.assertLessEqual(len(source["files"]), 2)
        self.assertTrue(source["omitted"], "a cap of 2 over 3 files omits something")

    def test_retrieval_excludes_a_file_no_traversed_route_names(self) -> None:
        reviewer = FolderReviewer(_NO_MODEL, DEMO_APP)
        source = reviewer.retrieve(["/", "/signup.html", "/workspace.html"])
        paths = {f["path"] for f in source["files"]}
        # The source for the traversed routes is present ...
        self.assertIn("workspace.html", paths)
        self.assertIn("signup.html", paths)
        # ... and a file no traversed route reaches is not read at all.
        self.assertNotIn("sales.html", paths)
        self.assertTrue(all("sales.html" not in f["text"] for f in source["files"]))

    def test_a_citation_cannot_escape_the_folder(self) -> None:
        reviewer = FolderReviewer(_NO_MODEL, DEMO_APP)
        self.assertFalse(reviewer.resolves("../outside.html:1"))
        self.assertFalse(reviewer.resolves("/etc/passwd:1"))
        self.assertFalse(reviewer.resolves("index.html:99999"))


if __name__ == "__main__":
    unittest.main()


class DeclaredFriction(unittest.TestCase):
    """§4.3 for the folder path, where there is no app model to declare it in.

    The reviewer already classifies a sanctioned screen as intentional-but-costly
    rather than a defect. What was missing is any way for the person to *say* so
    for an application nobody has a model of, so a confirmation dialog on a
    destructive action came back as a bug — and a report that calls a customer's
    safeguard a defect is one they stop reading.
    """

    def test_a_declaration_becomes_sanctioned_friction(self) -> None:
        from clickthrough.runapp import parse_sanctioned
        from clickthrough.schema import SanctionedFriction

        declared = parse_sanctioned(["/verify: confirming the email is deliberate"])
        self.assertEqual(len(declared), 1)
        self.assertIsInstance(declared[0], SanctionedFriction)
        self.assertEqual(declared[0].screen_ref, "/verify")
        self.assertIn("deliberate", declared[0].description)

    def test_nothing_declared_is_not_an_error(self) -> None:
        from clickthrough.runapp import parse_sanctioned

        self.assertEqual(parse_sanctioned(None), [])
        self.assertEqual(parse_sanctioned([]), [])

    def test_a_path_with_no_reason_still_declares_intent(self) -> None:
        # Somebody who names the screen and stops typing has still told us the
        # important half; inventing a reason for them would be worse than a
        # placeholder that says it was declared.
        from clickthrough.runapp import parse_sanctioned

        declared = parse_sanctioned(["/billing/sales"])
        self.assertEqual(declared[0].screen_ref, "/billing/sales")
        self.assertTrue(declared[0].description)

    def test_an_empty_spec_is_ignored_rather_than_declaring_the_root(self) -> None:
        from clickthrough.runapp import parse_sanctioned

        self.assertEqual(parse_sanctioned([": something"]), [])
        self.assertEqual(parse_sanctioned([""]), [])

    def test_it_reaches_the_scenario_that_is_recorded(self) -> None:
        from clickthrough.runapp import scenario_for

        scenario = scenario_for(
            folder=".", goal="log in", sanctioned=["/verify: deliberate"]
        )
        self.assertTrue(scenario.is_sanctioned("/verify"))
        self.assertIsNone(scenario.is_sanctioned("/somewhere-else"))
