"""The real-HTML substrate. Design §2.3.

The claim under test is that the served page is a faithful rendering of the
declarative model, because everything the browser substrate asserts about
discoverability rests on it. If the HTML disagreed with the model — a control
above the fold that the model says is below it, an icon the browser names when
the model says it is nameless — the two substrates would stop measuring the
same thing and the review would be comparing a route table against a render of
a different application.

No browser is needed here. These are assertions about the page that is served.
"""

from __future__ import annotations

import re
import unittest
import urllib.error
import urllib.parse
import urllib.request

from clickthrough.apps.base import visible_on_first_render
from clickthrough.apps.defect_suite import APPS, get_app
from clickthrough.apps.webapp import WebAppServer, page_height

REF_RE = re.compile(r'data-ref="([^"]+)"')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102 (urllib API)
        return None


class ServedAppCase(unittest.TestCase):
    """Starts one server per test class, closing it afterwards."""

    app_id = "clean_baseline"

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = get_app(cls.app_id)
        cls.server = WebAppServer(cls.app).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()

    def get(self, screen_id: str) -> tuple[str, int]:
        url = self.server.url_for(screen_id)
        with urllib.request.urlopen(url) as response:
            return response.read().decode("utf-8"), response.status

    def post(self, screen_id: str, fields: dict[str, str]):
        data = urllib.parse.urlencode(fields).encode("utf-8")
        request = urllib.request.Request(
            self.server.url_for(screen_id), data=data, method="POST"
        )
        opener = urllib.request.build_opener(NoRedirect)
        try:
            with opener.open(request) as response:
                return response.read().decode("utf-8"), response.status, None
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.read().decode("utf-8"), exc.code, exc.headers.get("Location")


class TestEveryScreenRenders(ServedAppCase):
    def test_every_declared_node_appears_exactly_once(self) -> None:
        for app_id in sorted(APPS):
            app = get_app(app_id)
            server = WebAppServer(app).start()
            try:
                for screen in app.screens.values():
                    body = urllib.request.urlopen(
                        server.base_url + screen.route
                    ).read().decode("utf-8")
                    refs = REF_RE.findall(body)
                    for node in screen.nodes:
                        if node.role == "form":
                            # A routing construct, not something rendered.
                            continue
                        self.assertEqual(
                            refs.count(node.ref),
                            1,
                            f"{app_id}/{screen.id}: {node.ref} appears "
                            f"{refs.count(node.ref)} time(s)",
                        )
            finally:
                server.stop()

    def test_every_route_is_served(self) -> None:
        for app_id in sorted(APPS):
            app = get_app(app_id)
            server = WebAppServer(app).start()
            try:
                for screen in app.screens.values():
                    with self.subTest(app=app_id, route=screen.route):
                        status = urllib.request.urlopen(
                            server.base_url + screen.route
                        ).status
                        self.assertEqual(status, 200)
            finally:
                server.stop()

    def test_unknown_route_is_not_found(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.server.base_url + "/no-such-screen")
        self.assertEqual(ctx.exception.code, 404)


class TestGeometryMatchesTheModel(ServedAppCase):
    app_id = "buried_control"

    def test_the_buried_control_is_rendered_below_the_fold(self) -> None:
        body, _ = self.get("home")
        screen = self.app.screen("home")
        node = screen.node("f.settings")
        assert node is not None
        self.assertFalse(visible_on_first_render(node, screen))
        self.assertIn("top:1310px", body)
        self.assertGreater(node.y, screen.viewport)

    def test_the_page_is_tall_enough_to_hold_it(self) -> None:
        screen = self.app.screen("home")
        node = screen.node("f.settings")
        assert node is not None
        self.assertGreaterEqual(page_height(screen), node.y)


class TestUnlabelledIcon(ServedAppCase):
    app_id = "unlabelled_icon"

    def test_the_route_forward_has_no_accessible_name(self) -> None:
        body, _ = self.get("dashboard")
        # The element carrying d.bell must declare no aria-label, and must carry
        # no text between its tags: either one would name it, and a named icon
        # is not the defect that was planted.
        marker = body.index('data-ref="d.bell"')
        tag_start = body.rindex("<", 0, marker)
        tag_end = body.index(">", marker)
        tag = body[tag_start:tag_end]
        self.assertNotIn("aria-label", tag)
        self.assertEqual(body[tag_end + 1 : body.index("</button>", tag_end)], "")
        self.assertIn("n-icon", tag)


class TestOverlayCoverage(ServedAppCase):
    app_id = "occluded_promo"

    def test_the_overlay_starts_above_the_controls_it_covers(self) -> None:
        body, _ = self.get("pricing")
        screen = self.app.screen("pricing")
        covered = [n for n in screen.nodes if n.occluded_by]
        self.assertTrue(covered, "the fixture must declare occluded controls")
        top = int(re.search(r'id="ct-overlay"[^>]*top:(\d+)px', body).group(1))
        for node in covered:
            self.assertLessEqual(
                top,
                node.y,
                f"{node.ref} is declared occluded but sits above the overlay",
            )

    def test_the_viewport_filling_modal_does_not_hide_unoccluded_content(self) -> None:
        # The heading is not declared occluded, so the overlay must not cover
        # it. A viewport-filling modal would, and the two substrates would then
        # disagree about a screen neither is wrong about.
        body, _ = self.get("pricing")
        heading = self.app.screen("pricing").node("p.heading")
        assert heading is not None
        top = int(re.search(r'id="ct-overlay"[^>]*top:(\d+)px', body).group(1))
        self.assertGreater(top, heading.y)

    def test_the_dismiss_control_is_inside_the_overlay(self) -> None:
        body, _ = self.get("pricing")
        overlay_start = body.index('id="ct-overlay"')
        self.assertGreater(body.index('data-ref="p.dismiss"'), overlay_start)


class TestHoverHidden(ServedAppCase):
    app_id = "hover_hidden"

    def test_the_route_forward_starts_unrevealed(self) -> None:
        body, _ = self.get("library")
        marker = body.index('data-ref="l.open"')
        # No `revealed` class at first paint: it becomes visible only once the
        # card that carries it is acted on.
        line_start = body.rindex("<", 0, marker)
        self.assertNotIn("revealed", body[line_start:marker])
        self.assertIn("hover-only", body[line_start:marker])

    def test_the_card_declares_what_it_reveals(self) -> None:
        body, _ = self.get("library")
        self.assertIn('data-reveals="l.open"', body)


class TestFormSubmission(ServedAppCase):
    app_id = "dead_end_form"

    def test_a_missing_required_field_does_not_navigate(self) -> None:
        body, status, location = self.post(
            "request", {"r.email": "", "__form": "reset_form"}
        )
        self.assertEqual(status, 200)
        self.assertIsNone(location)
        self.assertIn("ct-validation-error", body)

    def test_a_complete_form_redirects_to_the_route_table_destination(self) -> None:
        _, status, location = self.post(
            "request", {"r.email": "a@b.com", "__form": "reset_form"}
        )
        self.assertEqual(status, 303)
        self.assertEqual(location, self.app.screen("error").route)

    def test_the_entered_value_is_echoed_back_on_failure(self) -> None:
        # `signup` carries two required fields, so one can be supplied while the
        # other is missing — which is the only way to reach the validation path
        # and see the supplied value survive the round trip.
        server = WebAppServer(get_app("invite_upgrade")).start()
        try:
            data = urllib.parse.urlencode(
                {"su.email": "typed@example.com", "su.password": "", "__form": "signup_form"}
            ).encode("utf-8")
            request = urllib.request.Request(
                server.url_for("signup"), data=data, method="POST"
            )
            body = urllib.request.urlopen(request).read().decode("utf-8")
            self.assertIn("ct-validation-error", body)
            self.assertIn('value="typed@example.com"', body)
        finally:
            server.stop()


class TestCleanBaselineHasNoOverlay(ServedAppCase):
    app_id = "clean_baseline"

    def test_no_overlay_is_rendered(self) -> None:
        body, _ = self.get("home")
        # The dismiss handler in the inline script names the overlay element, so
        # the assertion is on the rendered container rather than the substring.
        self.assertNotIn('id="ct-overlay"', body)


if __name__ == "__main__":
    unittest.main()
