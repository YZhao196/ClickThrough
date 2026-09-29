"""A second application, built the opposite way to the first.

Every claim about the folder-and-goal path had been made against one app:
``fixtures/demo_app``, which is several server-rendered pages reached by real
links, so every step changes the URL. This one is a single URL whose views are
rendered in the browser — what an application built on a client-side framework
does.

It exists to find out which parts of the pipeline were fitted to the first
shape. The interesting one is the state fingerprint. ``_observe_unmodelled``
names a screen by its URL path, because that is the only stable name an
arbitrary application gives us — so a run against an app like this has *one*
screen name for the whole traversal. If state were keyed on that name, every
click would read as "acted and nothing changed", which is this tool's
comprehension-failure proxy, and a perfectly navigable application would be
reported as a total failure to navigate.

It is not keyed on that name: the fingerprint comes from the rendered text. An
application whose URL does not move is the only thing that can tell whether that
was ever true, which is why this fixture exists rather than a second copy of the
first one.

Skipped without the browser extra.
"""

from __future__ import annotations

import pathlib
import unittest
import urllib.request

from clickthrough.target import LaunchSpec, launch

try:
    from clickthrough.runner.playwright_browser import PlaywrightBrowser, available
except ImportError:  # pragma: no cover
    PlaywrightBrowser = None  # type: ignore[assignment]

    def available() -> bool:  # noqa: D103
        return False


APP = pathlib.Path(__file__).resolve().parent.parent / "fixtures" / "spa_app"

requires_browser = unittest.skipUnless(
    available(), "the browser extra is not installed"
)


@requires_browser
class AClientRenderedApplication(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # A static folder, so the launcher serves it itself: the point under
        # test is the observation, not a toolchain.
        cls.target = launch(LaunchSpec(folder=APP))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.target.stop()

    def setUp(self) -> None:
        self.browser = PlaywrightBrowser(
            None, self.target.base_url, headless=True, record_video=False
        )
        self.browser.start("/")

    def tearDown(self) -> None:
        self.browser.close()

    def _click(self, selector: str):
        """Click a control the way the probe does: by coordinate.

        The test reads the position out of the page, which it may do because a
        test of this is allowed to know the application. The probe is not, and
        that asymmetry is the measurement rather than an inconvenience.
        """
        box = self.browser._page.evaluate(
            "sel => { const el = document.querySelector(sel);"
            " const r = el.getBoundingClientRect();"
            " return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; }",
            selector,
        )
        return self.browser.click_point(int(box["x"]), int(box["y"]))

    def test_the_view_is_not_markup(self) -> None:
        """The structural difference, stated rather than assumed.

        The views live inside the script that builds them, not in the document.
        Strip the script and the style and what is left is a shell with an empty
        container — so a tool that read the response body instead of the
        rendered page would see no application at all, which is why this fixture
        is shaped this way.
        """
        import re

        with urllib.request.urlopen(self.target.base_url + "/", timeout=10) as response:
            body = response.read().decode("utf-8")
        shell = re.sub(r"<script.*?</script>", " ", body, flags=re.S)
        shell = re.sub(r"<style.*?</style>", " ", shell, flags=re.S)
        # The container is there and is empty of views; the one word in it is
        # replaced by the script on load.
        self.assertIn('id="app"', shell)
        self.assertIn("Loading", shell)
        for view_text in ("Subscription", "Manage subscription", "Choose a plan"):
            self.assertNotIn(
                view_text, shell, f"{view_text!r} was served as markup after all"
            )

    def test_the_screen_is_read_after_the_browser_has_rendered_it(self) -> None:
        screen = self.browser.observe()
        self.assertIn("Subscription", screen.text)
        self.assertIn("Starter plan", screen.text)
        self.assertTrue(screen.ax.get("children"), "the accessibility tree was empty")

    def test_a_view_change_without_a_url_change_is_a_state_change(self) -> None:
        """The claim the screen-id decision rests on. §1.1, §2.1.

        The URL never moves here, so the whole traversal is one screen. If state
        were keyed on that, this click would read as the agent acting and
        nothing happening — and enough of those is a report saying the agent
        could not navigate an application it navigated correctly.
        """
        before = self.browser.observe()
        result = self._click("button[data-go='plans']")
        self.assertTrue(result.ok, result.error)
        after = self.browser.observe()

        self.assertEqual(after.screen_id, before.screen_id, "the URL moved after all")
        self.assertNotEqual(after.text, before.text, "the view did not change")
        self.assertNotEqual(
            after.fingerprint(),
            before.fingerprint(),
            "a view change that left the fingerprint alone would be scored as the "
            "agent acting and nothing happening",
        )
        self.assertIn("Choose a plan", after.text)

    def test_a_view_change_is_recorded_as_a_change(self) -> None:
        """The substrate has to compare something an arbitrary page actually has.

        It compared `data-ref` attributes, which our own fixture renderer
        injects and a real application does not have. Every step of every real
        run therefore recorded an empty delta, and the comprehension-failure
        proxy — "the agent acted and nothing changed" — read as total failure on
        every screen of every application. This fixture has no such attributes,
        which is why it can tell.
        """
        result = self._click("button[data-go='plans']")
        self.assertTrue(result.ok, result.error)
        self.assertTrue(
            result.changed or result.added or result.removed,
            "a view change was recorded as nothing having happened",
        )

    def test_a_navigation_is_recorded_as_one(self) -> None:
        """The address changing is the clearest change there is."""
        before = self.browser.observe()
        result = self._click("button[data-go='plans']")
        self.assertFalse(result.url_changed, "this fixture keeps one URL")
        self.assertEqual(before.screen_id, self.browser.observe().screen_id)

    def test_the_goal_path_is_walkable_by_coordinate_alone(self) -> None:
        """Every step of the flow, by coordinate, with no refs to lean on."""
        for selector in (
            "button[data-go='plans']",
            "button[data-plan='Pro']",
            "button[data-go='receipt']",
        ):
            result = self._click(selector)
            self.assertTrue(result.ok, f"{selector}: {result.error}")
        screen = self.browser.observe()
        self.assertIn("You are on Pro", screen.text)


if __name__ == "__main__":
    unittest.main()
