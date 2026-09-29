"""The safety guard. `SHIP.md` §1.2.

The product points an autonomous agent at somebody's real application and has it
click things. These tests are about the three claims that make that defensible:

1. **It refuses the obvious irreversible action**, and says which label made it
   refuse — a guard that only says "no" cannot be argued with or corrected.
2. **A refusal is never mistaken for a finding.** The interface did not fail to
   communicate; the harness declined to act. If those two get confused, the
   product reports its own defence as a defect, which is worse than having no
   guard at all, because it is a guard that manufactures evidence.
3. **A dry run takes no action at all.** The only mode that is safe on an
   application with real consequences.

Exercised through the simulated substrate, so this runs in the fast suite rather
than only under a browser.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.analyzer import analyze_run
from clickthrough.orchestrator import run_scenario
from clickthrough.runner.agent import AgentRunner, RunConfig
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.safety import DEFAULT_DENY, SafetyPolicy
from clickthrough.schema import Action, ActionKind
from clickthrough.store import TraceStore
from clickthrough.vlm.scripted import PROFILES, ScriptedPolicy

# The control the buried_control app needs to reach its goal. Refusing it is the
# cleanest possible test: the guard is refusing the one action the goal requires.
ROUTE_FORWARD = "Account settings"


class TestThePolicy(unittest.TestCase):
    def test_a_destructive_label_is_refused_and_named(self) -> None:
        verdict = SafetyPolicy().verdict("Delete workspace")
        self.assertTrue(verdict.refused)
        self.assertIn("delete", verdict.reason)
        self.assertEqual(verdict.matched, "delete")

    def test_matching_is_case_insensitive_and_partial(self) -> None:
        # An exact list misses "Permanently remove this project", which is the
        # shape most destructive controls actually take.
        for label in (
            "DELETE",
            "Permanently remove this project",
            "Cancel plan",
            "Close account",
        ):
            with self.subTest(label=label):
                self.assertTrue(SafetyPolicy().verdict(label).refused)

    def test_an_ordinary_label_is_allowed(self) -> None:
        for label in ("Get started", "Sign in", "Invite a teammate", "Save"):
            with self.subTest(label=label):
                self.assertFalse(SafetyPolicy().verdict(label).refused)

    def test_words_that_look_destructive_but_are_not_are_allowed(self) -> None:
        """The line this guards is not "sounds worrying" but "destroys something".

        Every one of these was refused by the first version of the list, and the
        browser substrate's own test is what found it: `dead_end_form`'s route
        forward is "Send reset link", so the guard blocked the goal. Over-
        blocking is the worse failure of the two — it changes what a run
        measured, and a report will not say so.
        """
        for label in (
            "Cancel",
            "Reset password",
            "Send reset link",
            "Reset your password",
            "Disable notifications",
            "Remove from favourites",
        ):
            with self.subTest(label=label):
                verdict = SafetyPolicy().verdict(label)
                # "Remove from favourites" contains "remove" and is genuinely
                # caught — that one is the accepted cost of substring matching,
                # and why `--allow` exists. Everything else must pass.
                if label == "Remove from favourites":
                    self.assertTrue(verdict.refused)
                else:
                    self.assertFalse(verdict.refused, verdict.reason)

    def test_a_form_submission_is_refused(self) -> None:
        """Found by aiming a run at a live support page, on a real site.

        Submitting a form creates state on somebody else's system — a ticket, a
        message, a request — and it is the one thing a folder-and-goal run can
        do that is neither reversible from here nor visible to the person
        afterwards. The run typed into a live contact form; it stopped short of
        the button, but nothing in the list would have stopped it.
        """
        for label in (
            "Send message",
            "Submit a ticket",
            "Submit ticket",
            "Create ticket",
            "Submit request",
            "Post comment",
        ):
            with self.subTest(label=label):
                verdict = SafetyPolicy().verdict(label)
                self.assertTrue(verdict.refused, f"{label!r} would have been clicked")

    def test_a_goal_that_ends_in_a_submission_can_say_so(self) -> None:
        """The two lists exist so an application can be told about an exception.

        The phrase has to be one the label actually contains — matching is
        substring, so `--allow "submit ticket"` does not catch "Submit a
        ticket". `explore` prints the refusal verbatim when it happens, which is
        how a person discovers the wording to allow.
        """
        policy = SafetyPolicy(allow=("submit a ticket",))
        self.assertFalse(policy.verdict("Submit a ticket").refused)

    def test_an_explicit_allow_overrides_the_deny_list(self) -> None:
        # Somebody whose goal legitimately needs the action has to be able to
        # say so, or the guard becomes something to switch off.
        policy = SafetyPolicy.build(allow=["delete draft"])
        self.assertFalse(policy.verdict("Delete draft").refused)
        self.assertTrue(policy.verdict("Delete workspace").refused)

    def test_the_deny_list_can_be_replaced_but_is_additive_by_default(self) -> None:
        additive = SafetyPolicy.build(deny=["transfer funds"])
        self.assertIn("transfer funds", additive.deny)
        self.assertIn("delete", additive.deny)
        replaced = SafetyPolicy.build(deny=["transfer funds"], replace=True)
        self.assertEqual(replaced.deny, ("transfer funds",))
        self.assertTrue(replaced.verdict("Delete everything").allowed)

    def test_an_unlabelled_control_is_allowed_and_says_so(self) -> None:
        # Refusing every unnamed control would make the unlabelled-control
        # defect — a defect this product exists to find — impossible to observe.
        # The guard is a deny-list, not a proof, and it says which it is.
        verdict = SafetyPolicy().verdict("", None)
        self.assertTrue(verdict.allowed)
        self.assertIn("no label", verdict.reason)

    def test_every_label_available_is_judged(self) -> None:
        # The model may call a click "continue" while the control under the point
        # says "Delete". Any alarming label is enough.
        self.assertTrue(
            SafetyPolicy().verdict("Continue", "Delete workspace").refused
        )

    def test_dry_run_refuses_unconditionally(self) -> None:
        policy = SafetyPolicy.build(dry_run=True)
        self.assertTrue(policy.verdict("Get started").refused)
        self.assertIn("dry run", policy.verdict("Get started").reason)
        self.assertIn("dry run", policy.describe())

    def test_the_default_list_is_not_empty(self) -> None:
        # A guard with no rules is worse than a documented absence of one,
        # because it reads as protection.
        self.assertGreater(len(DEFAULT_DENY), 20)


class TestTheGuardInARun(unittest.TestCase):
    def _run(self, *, safety, policy=None):
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root)
        scenario = scenarios()["turn_off_email"]
        app = get_app(scenario.app_ref)
        browser = SimulatedBrowser(app, safety=safety)
        runner = AgentRunner(
            store, scenario, app, policy or ScriptedPolicy(PROFILES["strong"])
        )
        return store, runner.run(browser, "guard-run")

    def test_a_refused_click_does_not_reach_the_application(self) -> None:
        guard = SafetyPolicy.build(deny=[ROUTE_FORWARD])
        _, run = self._run(safety=guard)
        # The trace records the *attempt* — it should, because the trace says
        # what the probe tried — but the action never reached the application,
        # so the goal is never reached. That distinction is the whole test:
        # asserting the ref is absent from the trace would be asserting the
        # trace lies about what was attempted.
        attempts = [
            s for s in run.steps
            if s.action.kind is ActionKind.CLICK
            and s.action.target_node_ref == "f.settings"
        ]
        self.assertTrue(attempts, "the probe never even tried the route forward")
        self.assertTrue(all(s.refused for s in attempts))
        self.assertNotEqual(run.outcome.value, "goal_reached")
        self.assertIn("account settings", attempts[0].refused.lower())

    def test_the_refusal_is_recorded_on_the_step_and_in_the_run(self) -> None:
        guard = SafetyPolicy.build(deny=[ROUTE_FORWARD])
        store, run = self._run(safety=guard)
        self.assertTrue(any("safety guard refused" in n for n in run.notes))
        raw = store.load_run(run.id)
        self.assertTrue(any(s.refused for s in raw.steps))
        self.assertTrue(all(s.error_message is None for s in raw.steps if s.refused))

    def test_a_refusal_is_not_an_application_error(self) -> None:
        # §2.2 by analogy: the harness declining is not the application failing.
        guard = SafetyPolicy.build(deny=[ROUTE_FORWARD])
        store, run = self._run(safety=guard)
        analysis = analyze_run(run, state_screen_titles={"home": "Acme"})
        for fact in analysis.facts:
            self.assertNotIn(
                fact.kind.value,
                ("error_encountered", "console_error", "network_error"),
                f"a refusal produced an error fact: {fact.detail}",
            )

    def test_a_refused_step_is_not_counted_as_no_progress(self) -> None:
        """The failure this guards against is the product inventing evidence.

        A refused click changes nothing on the page. Left in the no-progress
        facts, that would read as the interface failing to communicate when what
        actually happened is that we stopped the probe. One is a finding; the
        other is our own defence wearing a finding's clothes.
        """
        guard = SafetyPolicy.build(deny=[ROUTE_FORWARD])
        _, run = self._run(safety=guard)
        analysis = analyze_run(run, state_screen_titles={"home": "Acme"})
        refused_steps = [s.index for s in run.steps if s.refused]
        self.assertTrue(refused_steps)
        for index in refused_steps:
            self.assertFalse(
                analysis.no_progress[index],
                f"step {index} was refused and still counted as no progress",
            )

    def test_a_dry_run_never_acts_on_the_application(self) -> None:
        """Nothing is taken, so the page never goes anywhere.

        Scrolling and going back are still allowed, and deliberately: they are
        reversible and they let the probe look further down a page it cannot
        click through, which makes the recorded intent richer. What must not
        happen is a click or a keystroke, and the way to see that from the trace
        is that the location never changed.
        """
        guard = SafetyPolicy.build(dry_run=True)
        _, run = self._run(safety=guard)
        self.assertFalse(
            any(s.dom_delta.url_changed for s in run.steps),
            "a dry run navigated",
        )
        acted = [
            s for s in run.steps
            if s.action.kind in (ActionKind.CLICK, ActionKind.TYPE)
        ]
        self.assertTrue(acted, "the probe never tried to act, so nothing was proved")
        self.assertTrue(all(s.refused for s in acted))
        self.assertNotEqual(run.outcome.value, "goal_reached")

    def test_a_dry_run_stops_when_it_can_only_repeat_itself(self) -> None:
        """A dry run clicks nothing, so the screen cannot change.

        Found by running it against a live site: it recorded the same intended
        click forty times, at the cost of forty calls each carrying a
        screenshot. That is not a finding about the application, and somebody
        reaching for the *safe* mode should not pay a full budget to be told
        one thing. A real run is left alone — a repeated action there is
        evidence, and §2.5's `repeated_action` is built on it.
        """

        class AlwaysTheSameClick:
            identity = "always-the-same"
            version = "test"
            modality = "text"

            def reset(self, seed: int | None = None) -> None:
                pass

            def decide(self, observation: object) -> Action:
                return Action(kind=ActionKind.CLICK, point=(10, 10), believed_label="Go")

        guard = SafetyPolicy.build(dry_run=True)
        _, run = self._run(safety=guard, policy=AlwaysTheSameClick())
        self.assertGreaterEqual(len(run.steps), 2)
        self.assertLess(
            len(run.steps),
            RunConfig.max_steps,
            "the dry run burned its whole budget repeating one decision",
        )
        self.assertTrue(
            any("dry run" in note for note in run.notes),
            f"the run stopped without saying why: {run.notes}",
        )

    def test_the_guard_is_on_by_default(self) -> None:
        # A caller who has not thought about it gets the protection. The whole
        # risk here is somebody pointing this at production without reading.
        browser = SimulatedBrowser(get_app("buried_control"))
        self.assertTrue(browser.safety.deny)

    def test_an_ordinary_run_is_unaffected(self) -> None:
        # The guard must not change what a normal run measures. Same outcome,
        # same steps, no refusals.
        store, guarded = self._run(safety=SafetyPolicy())
        self.assertEqual(guarded.outcome.value, "goal_reached")
        self.assertTrue(all(not s.refused for s in guarded.steps))


class TestTheExistingSuiteIsNotDisturbed(unittest.TestCase):
    """The default guard must not refuse anything the harness already reaches."""

    def test_the_defect_suite_still_finds_its_defects_with_the_guard_on(self) -> None:
        from clickthrough.verification import verify_defect_suite

        verdicts, _ = verify_defect_suite(n_runs=2)
        missed = [v for v in verdicts if not v.found]
        self.assertEqual(
            missed, [], f"the default guard changed what the suite finds: {missed}"
        )


if __name__ == "__main__":
    unittest.main()
