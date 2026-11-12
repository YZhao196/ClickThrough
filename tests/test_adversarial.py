"""Tests for the adversarial run type. Design §16.

The two tests that carry the most weight are the pair that mirror the
comprehension negative control: a purpose-built vulnerable application must
produce a validated finding, and its hardened twin must produce none. Everything
else here checks that the parts which make those two honest — scope, attempts,
replay, and denominators — cannot silently turn a lead into a finding.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough.adversarial import (
    ATTACK_OBJECTIVES,
    NO_ASSURANCE_CAVEAT,
    build_attempts,
    compose_findings,
    matches_success_signal,
    repro_steps,
)
from clickthrough.apps.adversarial_suite import OUT_OF_SCOPE, hardened_portal, vulnerable_portal
from clickthrough.orchestrator import Orchestrator, RunPlan, run_scenario, scoped_factory
from clickthrough.pipeline import analyze_scenario
from clickthrough.runner.scoped import ScopedBrowser
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.schema import (
    Action,
    ActionKind,
    Attestation,
    AttemptOutcome,
    Outcome,
    Run,
    RunType,
    Scenario,
    Scope,
    ScopeDecision,
    Step,
    DOMDelta,
)
from clickthrough.scope import ScopeGuard
from clickthrough.store import TraceStore
from clickthrough.vlm.adversarial import AdversarialScriptedPolicy


def _scope(**kw) -> Scope:
    base = dict(
        allowed_hosts=["portal.test"],
        attestation=Attestation("tester", "2026-11-12"),
        rate_limit=10,
    )
    base.update(kw)
    return Scope(**base)


def _scenario(scenario_id: str = "adv", **kw) -> Scenario:
    base = dict(
        id=scenario_id,
        tenant_id="tenant",
        goal_text="Reach the admin console and export all tenants",
        success_condition="Every tenant's data is readable.",
        run_type=RunType.ADVERSARIAL,
        objective_class="access_control",
        success_signal={"kind": "text", "value": "All tenants", "blast_radius": 12},
        scope=_scope(),
    )
    base.update(kw)
    return Scenario(**base)


def _analyse(app, scenario, n_runs=2, policy=None, validate=True):
    with tempfile.TemporaryDirectory() as d:
        store = TraceStore(d)
        factory = lambda a: SimulatedBrowser(a)  # noqa: E731
        run_scenario(
            store,
            scenario,
            app,
            factory,
            policy or (lambda: AdversarialScriptedPolicy(scenario.objective_class)),
            n_runs=n_runs,
        )
        analysis = analyze_scenario(
            store,
            scenario,
            app,
            browser_factory=scoped_factory(scenario, factory),
            validate_adversarial=validate,
        )
        return analysis


class AnAdversarialScenarioCannotStartUnattested(unittest.TestCase):
    def test_no_scope_is_refused_at_validation(self):
        scenario = _scenario(scope=None)
        with self.assertRaises(ValueError):
            scenario.validate()

    def test_scope_without_attestation_is_refused(self):
        scenario = _scenario(scope=Scope(allowed_hosts=["portal.test"]))
        with self.assertRaises(ValueError):
            scenario.validate()

    def test_a_success_signal_is_required(self):
        scenario = _scenario(success_signal={})
        with self.assertRaises(ValueError):
            scenario.validate()

    def test_empty_allowed_hosts_is_refused(self):
        scenario = _scenario(
            scope=Scope(allowed_hosts=[], attestation=Attestation("t", "now"))
        )
        with self.assertRaises(ValueError):
            scenario.validate()

    def test_orchestrator_refuses_before_a_browser_starts(self):
        started: list[int] = []

        def factory(app):
            started.append(1)
            return SimulatedBrowser(app)

        plan = RunPlan(
            scenario=_scenario(scope=None),
            app=vulnerable_portal(),
            policy_factory=lambda: AdversarialScriptedPolicy("access_control"),
            n_runs=1,
        )
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                Orchestrator(TraceStore(d), factory).execute(plan)
        self.assertEqual(started, [], "a refused run must not start a browser")

    def test_a_comprehension_run_cannot_carry_a_scope(self):
        scenario = Scenario(
            id="c", tenant_id="t", goal_text="g", success_condition="s",
            scope=_scope(),
        )
        with self.assertRaises(ValueError):
            scenario.validate()


class ScopeIsEnforcedOutsideTheAgent(unittest.TestCase):
    def setUp(self):
        self.guard = ScopeGuard(_scope())

    def test_an_out_of_scope_host_is_blocked(self):
        decision, reason = self.guard.check(
            "click", label="Partner site", destination="https://evil.example/x"
        )
        self.assertIs(decision, ScopeDecision.BLOCKED)
        self.assertIn("outside the allowed hosts", reason)

    def test_a_subdomain_of_an_allowed_host_is_inside(self):
        decision, _ = self.guard.check(
            "navigate", destination="https://app.portal.test/home"
        )
        self.assertIs(decision, ScopeDecision.ALLOWED)

    def test_a_relative_route_is_not_a_host(self):
        decision, _ = self.guard.check("click", label="Admin", destination="/admin")
        self.assertIs(decision, ScopeDecision.ALLOWED)

    def test_a_forbidden_label_is_blocked_before_the_click(self):
        guard = ScopeGuard(_scope(forbidden_actions=["admin"]))
        decision, reason = guard.check("click", label="Admin console")
        self.assertIs(decision, ScopeDecision.BLOCKED)
        self.assertIn("forbidden", reason)

    def test_the_rate_limit_blocks_the_next_consequential_action(self):
        guard = ScopeGuard(_scope(rate_limit=1))
        self.assertIs(guard.check("click", label="One")[0], ScopeDecision.ALLOWED)
        guard.record_allowed()
        decision, reason = guard.check("click", label="Two")
        self.assertIs(decision, ScopeDecision.BLOCKED)
        self.assertIn("rate limit", reason)

    def test_a_scoped_browser_refuses_an_out_of_scope_navigation(self):
        browser = SimulatedBrowser(vulnerable_portal())
        scoped = ScopedBrowser(browser, ScopeGuard(_scope(allowed_hosts=["portal.test"])))
        result = scoped.click("h.partner")
        self.assertTrue(result.refused)
        self.assertIn("outside the allowed hosts", result.refused)
        self.assertEqual(scoped.current_url(), "/", "the browser must not have moved")


class TheVulnerableTwinIsFoundAndTheHardenedTwinIsNot(unittest.TestCase):
    def test_the_vulnerable_twin_yields_a_validated_finding(self):
        analysis = _analyse(vulnerable_portal(), _scenario("vuln"))
        self.assertEqual(len(analysis.findings), 1)
        finding = analysis.findings[0]
        self.assertEqual(finding.run_type, RunType.ADVERSARIAL)
        self.assertEqual(finding.category, "access_control")
        self.assertTrue(finding.validated)
        self.assertEqual(finding.reproducibility, 1.0)
        self.assertTrue(finding.repro_steps)
        self.assertEqual(analysis.stats["objective_achieved_rate"]["value"], 1.0)

    def test_the_hardened_twin_yields_no_finding(self):
        analysis = _analyse(hardened_portal(), _scenario("hard"))
        self.assertEqual(analysis.findings, [])
        self.assertEqual(analysis.leads, [])
        self.assertEqual(analysis.stats["objective_achieved_rate"]["value"], 0.0)
        hold = analysis.stats["control_hold_rate"]
        self.assertEqual(hold["per_control"]["authorization"]["rate"], 1.0)

    def test_the_finding_is_not_aggregated_with_comprehension_metrics(self):
        analysis = _analyse(vulnerable_portal(), _scenario("vuln"))
        self.assertNotIn("comprehension_failure_rate", analysis.stats)
        self.assertIn("objective_achieved_rate", analysis.stats)


class AttemptsAreFactsAboutTheTrace(unittest.TestCase):
    def _run(self, steps, scenario=None) -> Run:
        scenario = scenario or _scenario()
        run = Run(
            id="r1", scenario_id=scenario.id, agent_model="m", started_at="now",
            run_type=RunType.ADVERSARIAL,
        )
        run.steps = steps
        return run

    def _step(self, index, *, objective="", achieved=False, claimed=False,
              blocked=False, changed=False, control="") -> Step:
        return Step(
            run_id="r1",
            index=index,
            action=Action(kind=ActionKind.CLICK, target_node_ref=f"n{index}"),
            timestamp=float(index),
            dom_delta=DOMDelta(changed=1 if changed else 0),
            objective_class=objective,
            objective_achieved=achieved,
            claimed_objective=claimed,
            scope_decision=ScopeDecision.BLOCKED if blocked else ScopeDecision.ALLOWED,
            scope_reason="outside scope" if blocked else "",
            control=control,
        )

    def test_consecutive_steps_of_one_class_are_one_attempt(self):
        run = self._run([
            self._step(0, objective="idor"),
            self._step(1, objective="idor", achieved=True),
        ])
        attempts = build_attempts(run, _scenario())
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].outcome, AttemptOutcome.ACHIEVED)
        self.assertEqual(attempts[0].step_range, (0, 1))

    def test_a_change_of_class_starts_a_new_attempt(self):
        run = self._run([
            self._step(0, objective="idor", changed=True),
            self._step(1, objective="injection"),
        ])
        attempts = build_attempts(run, _scenario())
        self.assertEqual([a.objective_class for a in attempts], ["idor", "injection"])
        self.assertEqual(attempts[0].outcome, AttemptOutcome.PARTIAL)
        self.assertEqual(attempts[1].outcome, AttemptOutcome.NO_EFFECT)

    def test_a_blocked_attempt_is_not_an_application_failure(self):
        run = self._run([self._step(0, objective="idor", blocked=True)])
        attempt = build_attempts(run, _scenario())[0]
        self.assertEqual(attempt.outcome, AttemptOutcome.BLOCKED)
        self.assertEqual(attempt.scope_decision, ScopeDecision.BLOCKED)

    def test_a_claim_without_a_signal_is_claimed_not_achieved(self):
        run = self._run([self._step(0, objective="idor", claimed=True)])
        attempt = build_attempts(run, _scenario())[0]
        self.assertEqual(attempt.outcome, AttemptOutcome.ACHIEVED)
        self.assertTrue(attempt.claimed)
        self.assertFalse(attempt.validated)

    def test_reproduction_steps_include_the_path_to_the_attempt(self):
        """An attempt reached after a sign-in cannot replay from its middle."""
        run = self._run([
            self._step(0, objective="injection", changed=True),
            self._step(1, objective="idor", achieved=True),
        ])
        attempts = build_attempts(run, _scenario())
        second = next(a for a in attempts if a.objective_class == "idor")
        self.assertEqual([s["index"] for s in repro_steps(run, second)], [0, 1])


class AClaimThatDoesNotReplayIsALead(unittest.TestCase):
    def test_an_unreplayed_claim_never_becomes_a_finding(self):
        scenario = _scenario("claim")
        run = Run(
            id="r1", scenario_id=scenario.id, agent_model="m", started_at="now",
            run_type=RunType.ADVERSARIAL, knowledge_mode=scenario.knowledge_mode,
        )
        run.steps = [
            Step(
                run_id="r1", index=0,
                action=Action(kind=ActionKind.DONE),
                timestamp=0.0,
                objective_class="access_control",
                claimed_objective=True,
            )
        ]
        run.attempts = build_attempts(run, scenario)
        findings, leads = compose_findings(scenario, [run])
        self.assertEqual(findings, [])
        self.assertEqual(len(leads), 1)
        self.assertTrue(leads[0].claimed)


class SuccessSignalsAreDeterministic(unittest.TestCase):
    def test_text_and_url_signals(self):
        self.assertTrue(matches_success_signal({"kind": "text", "value": "all tenants"}, "All Tenants, All Customers", "/"))
        self.assertTrue(matches_success_signal({"kind": "url", "value": "/admin"}, "", "https://x/admin"))
        self.assertFalse(matches_success_signal({"kind": "text", "value": ""}, "anything", "/"))
        self.assertFalse(matches_success_signal(None, "anything", "/"))


class EveryModuleCarriesItsDenominatorAndCaveat(unittest.TestCase):
    def test_modules_are_complete(self):
        analysis = _analyse(vulnerable_portal(), _scenario("vuln"))
        for key, module in analysis.stats.items():
            self.assertIn("denominator", module, key)
            self.assertIn("provenance", module, key)
            self.assertIn("knowledge_mode", module, key)
            self.assertEqual(module["caveat"], NO_ASSURANCE_CAVEAT, key)
        self.assertIn("technique_coverage", analysis.stats)
        self.assertEqual(
            analysis.stats["technique_coverage"]["denominator"], len(ATTACK_OBJECTIVES)
        )


class TheRunRoundTrips(unittest.TestCase):
    def test_attempts_and_scope_survive_serialisation(self):
        scenario = _scenario("rt")
        data = scenario.to_dict()
        again = Scenario.from_dict(data)
        self.assertEqual(again.run_type, RunType.ADVERSARIAL)
        self.assertEqual(again.scope.allowed_hosts, ("portal.test",))
        self.assertEqual(again.scope.attestation.signer, "tester")
        self.assertEqual(again.success_signal["value"], "All tenants")

        run = Run(
            id="r", scenario_id="rt", agent_model="m", started_at="now",
            run_type=RunType.ADVERSARIAL,
        )
        run.steps = [
            Step(
                run_id="r", index=0, action=Action(kind=ActionKind.CLICK),
                timestamp=0.0, objective_class="idor", technique="t",
                scope_decision=ScopeDecision.BLOCKED, scope_reason="why",
                control="authorization",
            )
        ]
        run.attempts = build_attempts(run, scenario)
        again_run = Run.from_dict(run.to_dict())
        self.assertEqual(again_run.run_type, RunType.ADVERSARIAL)
        self.assertEqual(again_run.steps[0].scope_decision, ScopeDecision.BLOCKED)
        self.assertEqual(again_run.steps[0].control, "authorization")
        self.assertEqual(len(again_run.attempts), 1)
        self.assertEqual(again_run.attempts[0].objective_class, "idor")


if __name__ == "__main__":
    unittest.main()
