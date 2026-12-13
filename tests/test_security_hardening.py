"""The guards that keep the local server local, and secrets out of traces."""

from __future__ import annotations

import http.client
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from clickthrough.credentials import (
    AppCredential,
    credential_placeholders,
    redact_credentials,
    reveal_credentials,
)
from clickthrough.report.server import make_server
from clickthrough.runner.agent import AgentRunner
from clickthrough.runner.browser import ActionResult
from clickthrough.schema import Action, ActionKind
from clickthrough.store import TraceStore
from clickthrough.vlm.computer_use import ComputerUsePolicy

from tests.test_replay import make_store


class TheServerRefusesOtherOrigins(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.store = make_store(Path(cls.temporary.name))
        cls.server = make_server(cls.store, None, port=0, frontend="v1.2")
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)
        cls.temporary.cleanup()

    def request(
        self,
        method: str,
        path: str,
        *,
        host: str | None = None,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        merged = dict(headers or {})
        if host is not None:
            merged["Host"] = host
        if body is not None:
            merged["Content-Length"] = str(len(body))
        try:
            connection.request(method, path, body=body, headers=merged)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def post(self, origin: str | None = None, referer: str | None = None) -> int:
        headers = {
            "Content-Type": "application/json",
            "X-ClickThrough-Token": self.server.auth_token,
        }
        if origin is not None:
            headers["Origin"] = origin
        if referer is not None:
            headers["Referer"] = referer
        status, _, _ = self.request("POST", "/label", headers=headers, body=b"{}")
        return status

    def test_a_foreign_host_header_is_refused(self) -> None:
        status, _, _ = self.request("GET", "/", host="evil.example")
        self.assertEqual(status, 421)

    def test_a_cross_origin_post_is_refused(self) -> None:
        self.assertEqual(self.post(origin="http://evil.example"), 403)

    def test_a_cross_origin_referer_is_refused(self) -> None:
        self.assertEqual(self.post(referer="http://evil.example/page"), 403)

    def test_a_same_origin_post_reaches_the_handler(self) -> None:
        # The empty label payload is rejected by the handler, not by the guard.
        self.assertEqual(self.post(origin=f"http://127.0.0.1:{self.port}"), 400)

    def test_a_post_without_browser_headers_is_allowed(self) -> None:
        # A command-line client sends neither Origin nor Referer.
        self.assertEqual(self.post(), 400)

    def test_responses_carry_security_headers(self) -> None:
        status, headers, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'self'", headers.get("Content-Security-Policy", ""))
        self.assertIn("frame-ancestors 'none'", headers.get("Content-Security-Policy", ""))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(headers.get("Referrer-Policy"), "same-origin")

    def test_an_oversized_post_body_is_refused(self) -> None:
        status, _, _ = self.request(
            "POST",
            "/label",
            headers={
                "Content-Type": "application/json",
                "X-ClickThrough-Token": self.server.auth_token,
            },
            body=b"{}" + b" " * (64 * 1024 + 1),
        )
        self.assertEqual(status, 413)

    def test_the_licence_page_is_served(self) -> None:
        status, _, body = self.request("GET", "/license.html")
        self.assertEqual(status, 200)
        text = body.decode("utf-8")
        self.assertIn("PolyForm Small Business", text)
        self.assertIn("Required Notice: Copyright 2026 Y2 Studios", text)


class ArtifactRefsStayInsideTheStore(unittest.TestCase):
    def test_a_round_trip_ref_still_reads(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = TraceStore(Path(temporary))
            ref = store.save_step_artifact("run", 0, "screen.txt", "hello")
            self.assertEqual(store.read_artifact(ref), "hello")

    def test_a_parent_traversal_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "store"
            root.mkdir()
            (Path(temporary) / "secret.txt").write_text("secret", encoding="utf-8")
            store = TraceStore(root)
            self.assertEqual(store.read_artifact("../secret.txt"), "")
            with self.assertRaises(ValueError):
                store.artifact_path("../secret.txt")

    def test_an_absolute_ref_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = TraceStore(Path(temporary))
            for ref in ("/etc/passwd", "C:/Windows/win.ini"):
                with self.assertRaises(ValueError):
                    store.artifact_path(ref)
                self.assertEqual(store.read_artifact(ref), "")


class SecretsStayOutOfPromptsAndTraces(unittest.TestCase):
    def setUp(self) -> None:
        self.cred = AppCredential(
            ref="staging",
            username="alice",
            password="correct-horse",
            extra={"totp": "123456"},
        )

    def test_placeholders_reveal_only_at_the_keyboard(self) -> None:
        self.assertEqual(credential_placeholders(self.cred)["password"], "correct-horse")
        self.assertEqual(
            reveal_credentials("type {{password}}", self.cred),
            "type correct-horse",
        )
        self.assertEqual(
            redact_credentials("typed correct-horse", self.cred),
            "typed {{password}}",
        )

    def test_the_prompt_contains_placeholders_only(self) -> None:
        policy = ComputerUsePolicy(None, credentials=self.cred)
        observation = SimpleNamespace(
            goal_text="log in",
            current_url="http://example.test/",
            step_index=0,
            screenshot_png=b"",
        )
        text = policy._prompt(observation)
        self.assertIn("{{password}}", text)
        self.assertIn("{{username}}", text)
        self.assertNotIn("correct-horse", text)
        self.assertNotIn("alice", text)

    def test_the_runner_types_the_value_and_leaves_the_action_redacted(self) -> None:
        class Browser:
            typed: str | None = None

            def type_text(self, ref: str, text: str) -> ActionResult:
                self.typed = text
                return ActionResult(ok=True)

        runner = AgentRunner.__new__(AgentRunner)
        runner.credentials = self.cred
        action = Action(
            kind=ActionKind.TYPE,
            target_node_ref="field",
            text="{{password}}",
        )
        browser = Browser()
        result = runner._act(browser, action)
        self.assertTrue(result.ok)
        self.assertEqual(browser.typed, "correct-horse")
        self.assertEqual(action.text, "{{password}}")


if __name__ == "__main__":
    unittest.main()
