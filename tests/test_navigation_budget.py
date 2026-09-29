"""Loading a page and clicking a control are not the same operation.

Five seconds is generous for a click and far too short for a real application.
Aiming a run at `notion.so` ended it at the first navigation with a
`TimeoutError`, classified as infrastructure — honest, and useless. Every site
this had been pointed at before was small enough to load inside the click
budget, which is why nothing surfaced it until one was not.

These use a server that deliberately takes longer to answer than a click is
given, so the two budgets can be told apart rather than assumed.

Skipped without the browser extra.
"""

from __future__ import annotations

import http.server
import socketserver
import threading
import time
import unittest

try:
    from clickthrough.runner.playwright_browser import PlaywrightBrowser, available
except ImportError:  # pragma: no cover
    PlaywrightBrowser = None  # type: ignore[assignment]

    def available() -> bool:  # noqa: D103
        return False


requires_browser = unittest.skipUnless(
    available(), "the browser extra is not installed"
)

SLOW_SECONDS = 1.5
BODY = b"<html><body><h1>slow page</h1></body></html>"


class _Slow(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        time.sleep(SLOW_SECONDS)
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *args) -> None:
        pass


@requires_browser
class TheNavigationBudget(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Threaded, because a single-threaded handler sleeps the whole server
        # and a browser asks for more than one thing.
        cls.httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Slow)
        cls.httpd.daemon_threads = True
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _browser(self, **kwargs):
        return PlaywrightBrowser(
            None, self.base, headless=True, record_video=False, **kwargs
        )

    def test_a_page_slower_than_a_click_still_loads(self) -> None:
        """The click budget is not a page budget, and it used to be both.

        The action timeout is set far below the server's delay, so anything
        that loaded did so on the navigation budget.
        """
        browser = self._browser(action_timeout_ms=300)
        try:
            browser.start("/")
            self.assertIn("slow page", browser.observe().text)
        finally:
            browser.close()

    def test_a_page_slower_than_its_own_budget_still_fails(self) -> None:
        """The budget is finite, and exceeding it is still reported.

        Raising it must not turn a timeout into a hang.
        """
        browser = self._browser(navigation_timeout_ms=200)
        try:
            with self.assertRaises(Exception) as caught:
                browser.start("/")
            self.assertIn("Timeout", type(caught.exception).__name__)
        finally:
            browser.close()

    def test_the_two_budgets_are_independent(self) -> None:
        browser = self._browser(action_timeout_ms=1234, navigation_timeout_ms=5678)
        try:
            self.assertEqual(browser.action_timeout_ms, 1234)
            self.assertEqual(browser.navigation_timeout_ms, 5678)
        finally:
            browser.close()

    def test_the_navigation_budget_is_the_generous_one_by_default(self) -> None:
        browser = self._browser()
        try:
            self.assertGreater(
                browser.navigation_timeout_ms,
                browser.action_timeout_ms,
                "a page is given no more time than a click, which is how a real "
                "application ends a run at its first navigation",
            )
        finally:
            browser.close()


if __name__ == "__main__":
    unittest.main()
