"""Actions beyond a plain click: hover, drag, keys, and click variants.

The vocabulary is exercised twice: as the probe parses a model's answer, and as
the page model carries it out. The proxy substrate is used here because these
are properties of the action layer, not of Chromium — the browser tests cover
the engine itself.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from clickthrough.apps.defect_suite import get_app
from clickthrough.runner.scoped import ScopedBrowser
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.safety import SafetyPolicy
from clickthrough.schema import Action, ActionKind, Attestation, Scope
from clickthrough.scope import ScopeGuard
from clickthrough.vlm.base import Observation
from clickthrough.vlm.computer_use import ComputerUsePolicy, ProbeUnusable


def _policy() -> ComputerUsePolicy:
    client = SimpleNamespace(
        config=SimpleNamespace(provider="stub", model="stub-model")
    )
    return ComputerUsePolicy(client)


def _observation() -> Observation:
    return Observation(
        goal_text="Open the library.",
        screen_text="",
        controls=(),
        current_url="/",
        step_index=0,
    )


def _reply() -> SimpleNamespace:
    return SimpleNamespace(
        text="", stop_reason="end_turn", model_version="stub-model", cost_usd=0.0
    )


class TestTheProbeClaimsTheActions(unittest.TestCase):
    """A reply naming a new verb becomes the action that verb means."""

    def action(self, **data: object) -> Action:
        data.setdefault("target", "")
        data.setdefault("reasoning", "")
        data.setdefault("confidence", 0.5)
        return _policy()._to_action(_observation(), data, _reply())

    def test_hover_is_a_pointer_action_with_no_click(self) -> None:
        action = self.action(action="hover", x=10, y=20)
        self.assertIs(action.kind, ActionKind.HOVER)
        self.assertEqual(action.point, (10, 20))

    def test_drag_carries_both_ends(self) -> None:
        action = self.action(action="drag", x=10, y=20, to_x=30, to_y=40)
        self.assertIs(action.kind, ActionKind.DRAG)
        self.assertEqual(action.point, (10, 20))
        self.assertEqual(action.end_point, (30, 40))

    def test_press_carries_the_chord(self) -> None:
        action = self.action(action="press", key="Control+z")
        self.assertIs(action.kind, ActionKind.PRESS)
        self.assertEqual(action.keys, "Control+z")

    def test_right_click_is_a_click_with_the_right_button(self) -> None:
        action = self.action(action="right_click", x=1, y=2)
        self.assertIs(action.kind, ActionKind.CLICK)
        self.assertEqual(action.button, "right")
        self.assertEqual(action.clicks, 1)

    def test_double_click_is_a_click_with_two(self) -> None:
        action = self.action(action="double_click", x=1, y=2)
        self.assertIs(action.kind, ActionKind.CLICK)
        self.assertEqual(action.button, "left")
        self.assertEqual(action.clicks, 2)

    def test_a_press_with_no_key_is_unusable(self) -> None:
        with self.assertRaises(ProbeUnusable):
            self.action(action="press", key="")

    def test_a_drag_keeps_both_points_when_geometry_is_unknown(self) -> None:
        # With no PNG the viewport is unknown, so the off-screen branch cannot
        # fire; the parser still has to keep both ends rather than drop one.
        action = self.action(action="drag", x=0, y=0, to_x=0, to_y=0)
        self.assertEqual(action.end_point, (0, 0))

    def test_pointer_fields_survive_the_trace_shape(self) -> None:
        action = Action(
            kind=ActionKind.DRAG,
            point=(1, 2),
            end_point=(3, 4),
            believed_label="volume",
        )
        serialised = action.to_dict()
        self.assertEqual(serialised["point"], [1, 2])
        self.assertEqual(serialised["end_point"], [3, 4])

        press = Action(kind=ActionKind.PRESS, keys="Enter").to_dict()
        self.assertEqual(press["keys"], "Enter")


class TestThePageModelCarriesTheActions(unittest.TestCase):
    def setUp(self) -> None:
        self.app = get_app("invite_upgrade")
        self.browser = SimulatedBrowser(self.app)
        self.browser.start()

    def tearDown(self) -> None:
        self.browser.close()

    def test_hover_reveals_a_control_that_only_hover_paints(self) -> None:
        browser = SimulatedBrowser(get_app("hover_hidden"))
        browser.start()
        self.assertNotIn("l.open", browser.observe().refs)
        result = browser.hover("l.card")
        self.assertTrue(result.ok)
        self.assertIn("l.open", browser.observe().refs)
        browser.close()

    def test_right_click_does_not_follow_the_control(self) -> None:
        result = self.browser.click("l.start", button="right")
        self.assertTrue(result.ok)
        self.assertEqual(self.browser.screen_id, "landing")

    def test_double_click_follows_the_control(self) -> None:
        self.browser.click("l.start", clicks=2)
        self.assertEqual(self.browser.screen_id, "signup")

    def test_enter_submits_the_form_the_focused_field_belongs_to(self) -> None:
        self.browser.click("l.start")
        self.browser.click("su.email")
        self.browser.type_keys("teammate@example.test")
        self.browser.click("su.password")
        self.browser.type_keys("correct horse battery")
        result = self.browser.press("Enter")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(self.browser.screen_id, "verify")

    def test_a_drag_onto_a_consequential_control_is_refused(self) -> None:
        browser = SimulatedBrowser(get_app("hover_hidden"))
        browser.start()
        result = browser.drag_point(0, 120, 0, 260)
        self.assertTrue(result.refused)
        self.assertIn("delete", result.refused)
        browser.close()

    def test_a_press_takes_nothing_in_a_dry_run(self) -> None:
        browser = SimulatedBrowser(self.app, safety=SafetyPolicy(dry_run=True))
        browser.start()
        result = browser.press("Enter")
        self.assertTrue(result.refused)
        browser.close()


class TestScopeCoversTheNewActions(unittest.TestCase):
    def scoped(self, **scope: object) -> tuple[ScopedBrowser, SimulatedBrowser]:
        inner = SimulatedBrowser(get_app("hover_hidden"))
        inner.start()
        guard = ScopeGuard(
            Scope(
                allowed_hosts=["app.test"],
                attestation=Attestation("tester", "2026-12-04"),
                **scope,
            )
        )
        return ScopedBrowser(inner, guard), inner

    def test_a_forbidden_press_is_blocked(self) -> None:
        browser, _ = self.scoped(forbidden_actions=["press"])
        result = browser.press("Enter")
        self.assertTrue(result.refused)
        self.assertIn("forbidden", result.refused)

    def test_a_forbidden_drag_is_blocked(self) -> None:
        browser, _ = self.scoped(forbidden_actions=["drag"])
        result = browser.drag_point(0, 120, 0, 260)
        self.assertTrue(result.refused)
        self.assertIn("forbidden", result.refused)

    def test_a_press_consumes_the_rate_budget(self) -> None:
        browser, _ = self.scoped(rate_limit=1)
        first = browser.press("Enter")
        self.assertFalse(first.refused)
        second = browser.press("Enter")
        self.assertTrue(second.refused)
        self.assertIn("rate limit", second.refused)

    def test_hover_does_not_consume_the_rate_budget(self) -> None:
        browser, _ = self.scoped(rate_limit=1)
        first = browser.hover("l.card")
        self.assertFalse(first.refused)
        result = browser.press("Enter")
        self.assertFalse(result.refused)


if __name__ == "__main__":
    unittest.main()
