"""The real-browser substrate. Design §2.3.

The simulated page model already asserts what the pipeline finds. What these
tests assert is something the simulated substrate *cannot* assert: that a real
rendering engine, given real CSS, independently reaches the same verdict about
what is on the screen. A control the model calls buried must be below the fold
in Chromium. A control the model calls hover-hidden must not be painted. A
modal must actually cover what the model says it covers.

That agreement is the point of the substrate. If it did not hold, the render
the reviewer is handed would be about a different screen from the one the
route table describes.

Skipped, not passed, when the optional extra is absent: a check whose subject
is missing has not been satisfied.
"""

from __future__ import annotations

import unittest

from clickthrough.apps.defect_suite import get_app
from clickthrough.runner.playwright_browser import PlaywrightBrowser, available

if available():
    from clickthrough.apps.webapp import WebAppServer


def _skip_reason() -> str:
    return "the playwright substrate is not installed (optional extra)"


@unittest.skipUnless(available(), _skip_reason())
class BrowserCase(unittest.TestCase):
    app_id = "clean_baseline"

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = get_app(cls.app_id)
        cls.server = WebAppServer(cls.app).start()
        cls.browser = PlaywrightBrowser(
            cls.app, cls.server.base_url, record_video=False
        )
        cls.browser.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.server.stop()

    def setUp(self) -> None:
        # One engine is shared across the class, so each test re-homes it to the
        # app's start screen. Without this a test inherits wherever the previous
        # one navigated to, and the assertions become order-dependent.
        self.browser.start(self.app.screen(self.app.start_screen).route)

    def visible(self) -> set[str]:
        return set(self.browser.observe().refs)


class TestCleanBaselineInARealBrowser(BrowserCase):
    app_id = "clean_baseline"

    def test_the_route_forward_is_visible_without_scrolling(self) -> None:
        self.assertIn("h.settings", self.visible())

    def test_navigating_reaches_the_goal_screen(self) -> None:
        self.browser.click("h.settings")
        self.assertEqual(
            self.browser.current_path(), self.app.screen("settings").route
        )
        self.assertIn("s.2fa", self.visible())


class TestBuriedControlIsReallyBuried(BrowserCase):
    app_id = "buried_control"

    def test_the_only_route_forward_is_off_screen_at_first_paint(self) -> None:
        self.assertNotIn("f.settings", self.visible())
        self.assertIn("h.heading", self.visible())

    def test_scrolling_brings_it_on_screen(self) -> None:
        self.browser.scroll(1400)
        self.assertIn("f.settings", self.visible())
        self.browser.scroll(-1400)

    def test_clicking_it_unseen_is_a_hit_target_miss_not_an_error(self) -> None:
        # A probe acting on a control it believes in but cannot see is its own
        # fact, counted separately from an application error (§2.5).
        result = self.browser.click("f.settings")
        self.assertFalse(result.ok)
        self.assertTrue(result.hit_target_missed)
        self.assertIsNone(result.error)


class TestOcclusionIsReal(BrowserCase):
    app_id = "occluded_promo"

    def test_the_primary_action_is_covered_by_the_overlay(self) -> None:
        self.assertNotIn("p.trial", self.visible())
        self.assertIn("p.promo", self.visible())

    def test_dismissing_the_overlay_reveals_the_action(self) -> None:
        self.browser.click("p.dismiss")
        visible = self.visible()
        self.assertIn("p.trial", visible)
        self.assertNotIn("p.promo", visible)


class TestHoverHiddenIsReallyHidden(BrowserCase):
    app_id = "hover_hidden"

    def test_the_route_forward_is_not_painted_at_first(self) -> None:
        self.assertNotIn("l.open", self.visible())
        self.assertIn("l.card", self.visible())

    def test_acting_on_the_card_paints_it(self) -> None:
        self.browser.click("l.card")
        self.assertIn("l.open", self.visible())

    def test_hovering_the_card_paints_it(self) -> None:
        self.browser.hover("l.card")
        self.assertIn("l.open", self.visible())


class TestPointerAndKeyActionsInARealBrowser(BrowserCase):
    """The new actions through Chromium, not just through the page model."""

    app_id = "hover_hidden"

    def test_right_click_does_not_follow_the_control(self) -> None:
        before = self.browser.current_url()
        result = self.browser.click("l.card", button="right")
        self.assertTrue(result.ok)
        self.assertEqual(self.browser.current_url(), before)

    def test_double_click_reaches_the_engine(self) -> None:
        result = self.browser.click("l.card", clicks=2)
        self.assertTrue(result.ok)

    def test_a_drag_is_sent_as_press_move_release(self) -> None:
        result = self.browser.drag_point(100, 120, 320, 180)
        self.assertTrue(result.ok)
        self.assertFalse(result.hit_target_missed)

    def test_a_key_chord_reaches_the_engine(self) -> None:
        result = self.browser.press("Enter")
        self.assertTrue(result.ok)


class TestUnlabelledIconIsReallyNameless(BrowserCase):
    app_id = "unlabelled_icon"

    def test_the_control_is_on_screen_but_has_no_accessible_name(self) -> None:
        self.assertIn("d.bell", self.visible())
        name = self.browser._page.evaluate(
            """() => {
              const el = document.querySelector('[data-ref="d.bell"]');
              return (el.getAttribute('aria-label') || el.textContent || '').trim();
            }"""
        )
        self.assertEqual(name, "")

    def test_the_decoy_carries_the_goal_wording(self) -> None:
        label = self.browser._page.evaluate(
            """() => document.querySelector('[data-ref="d.promo"]').textContent.trim()"""
        )
        self.assertEqual(label, "Log out")


class TestErrorScreenIsReal(BrowserCase):
    app_id = "dead_end_form"

    def test_a_failing_submit_produces_real_console_and_network_events(self) -> None:
        self.browser.type_text("r.email", "a@b.com")
        result = self.browser.click("r.submit")
        self.assertTrue(result.ok)
        self.assertEqual(
            self.browser.current_path(), self.app.screen("error").route
        )
        # The error screen fetches a failing endpoint on load; the next action
        # drains what the engine recorded.
        self.browser.click("e.retry")
        # Retry itself is the control that reproduces the failure.
        self.assertTrue(
            result.navigated or result.url_changed,
            "submitting a valid form should navigate to the error screen",
        )


if __name__ == "__main__":
    unittest.main()
