"""The v1.2 interface served by the engine, and the legacy surface beside it."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from clickthrough.report.server import make_server
from clickthrough.store import TraceStore

from tests.test_replay import make_store


class TheAppServesTheNewInterface(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.store = make_store(Path(cls.temporary.name))
        cls.server = make_server(cls.store, None, port=0, frontend="v1.2")
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)
        cls.temporary.cleanup()

    def get(self, path: str) -> tuple[int, str, bytes]:
        request = urllib.request.Request(
            self.base + path,
            headers={"X-ClickThrough-Token": self.server.auth_token},
        )
        with urllib.request.urlopen(request) as response:
            return response.status, response.headers.get_content_type(), response.read()

    def test_the_root_is_the_v12_document(self) -> None:
        status, content_type, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "text/html")
        document = body.decode("utf-8")
        self.assertIn("ClickThrough", document)
        self.assertIn("assets/css/ui.css", document)
        self.assertNotIn("Every application you have run against", document)

    def test_the_data_script_is_built_from_the_store(self) -> None:
        _, content_type, body = self.get("/js/data.js")
        self.assertEqual(content_type, "application/javascript")
        text = body.decode("utf-8")
        self.assertTrue(text.startswith("window.CT_DATA = "))
        payload = json.loads(text.split("=", 1)[1].rsplit(";", 1)[0])
        self.assertIn("demo", payload["scenarios"])
        step = payload["scenarios"]["demo"]["steps"][0]
        self.assertEqual(step["point"], [10, 20])
        self.assertTrue(step["shot"].startswith("/artifact?ref="))

    def test_a_run_url_redirects_to_the_new_run_page(self) -> None:
        request = urllib.request.Request(
            self.base + "/run/demo",
            headers={"X-ClickThrough-Token": self.server.auth_token},
        )
        with urllib.request.urlopen(request) as response:
            self.assertTrue(response.geturl().endswith("/run.html?scenario=demo"))
            self.assertIn("ClickThrough", response.read().decode("utf-8"))

    def test_settings_redirects_to_the_new_page(self) -> None:
        with urllib.request.urlopen(self.base + "/settings") as response:
            self.assertTrue(response.geturl().endswith("/settings.html"))

    def test_static_assets_are_served(self) -> None:
        status, content_type, _ = self.get("/assets/css/ui.css")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "text/css")
        status, content_type, _ = self.get("/js/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "application/javascript")

    def test_the_replay_route_is_not_redirected_as_a_run_page(self) -> None:
        # The zip is available without a recording; the GIF is not. Both must
        # reach the replay handler rather than be swallowed by the run route.
        # They are store reads, so they present the launch token (R-02).
        token = {"X-ClickThrough-Token": self.server.auth_token}
        with urllib.request.urlopen(
            urllib.request.Request(self.base + "/run/demo/replay.zip", headers=token)
        ) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "application/zip")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(
                urllib.request.Request(self.base + "/run/demo/replay.gif", headers=token)
            )
        self.assertEqual(caught.exception.code, 409)

    def test_the_new_run_page_is_served(self) -> None:
        status, content_type, body = self.get("/new.html")
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "text/html")
        text = body.decode("utf-8")
        self.assertIn('action="/new"', text)
        self.assertIn('name="folder"', text)
        self.assertIn('name="goal"', text)

    def test_the_new_run_address_redirects_to_the_page(self) -> None:
        with urllib.request.urlopen(self.base + "/new") as response:
            self.assertTrue(response.geturl().endswith("/new.html"))
            self.assertIn('name="goal"', response.read().decode("utf-8"))

    def test_the_projects_page_offers_a_new_run_and_an_empty_state(self) -> None:
        _, _, body = self.get("/")
        text = body.decode("utf-8")
        self.assertIn('href="new.html"', text)
        self.assertIn('id="projects-empty"', text)
        self.assertNotIn("run.html?scenario=invite_and_upgrade", text)

    def test_the_settings_page_is_a_real_form(self) -> None:
        _, _, body = self.get("/settings.html")
        text = body.decode("utf-8")
        self.assertIn('id="settings-form"', text)
        self.assertIn('action="/settings"', text)
        self.assertIn('name="provider"', text)
        self.assertIn('name="key"', text)

    def test_saved_query_survives_the_settings_redirect(self) -> None:
        with urllib.request.urlopen(self.base + "/settings?saved=1") as response:
            self.assertTrue(response.geturl().endswith("/settings.html?saved=1"))

    def test_the_data_script_carries_the_settings_surface(self) -> None:
        _, _, body = self.get("/js/data.js")
        text = body.decode("utf-8")
        payload = json.loads(text.split("=", 1)[1].rsplit(";", 1)[0])
        settings = payload["settings"]
        self.assertIn("provider", settings)
        self.assertTrue(settings["providers"])
        self.assertIn("effort_levels", settings)
        self.assertNotIn("api_key", settings)
        self.assertNotIn("key", settings)

    def test_a_v12_settings_error_returns_to_the_settings_page(self) -> None:
        data = urllib.parse.urlencode(
            {"provider": "not-a-provider", "ui": "v1.2"}
        ).encode("utf-8")
        request = urllib.request.Request(
            self.base + "/settings",
            data=data,
            method="POST",
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "X-ClickThrough-Token": self.server.auth_token,
            },
        )
        with urllib.request.urlopen(request) as response:
            self.assertIn("/settings.html?error=", response.geturl())

    def test_the_update_endpoint_reports_a_newer_release(self) -> None:
        from clickthrough import updates

        previous = dict(updates._cache)
        updates._cache.update(
            at=time.monotonic(),
            payload={
                "current": "0.3.2",
                "latest": "9.9.9",
                "available": True,
                "url": "https://example.test/app.exe",
                "name": "v9.9.9",
            },
        )
        try:
            request = urllib.request.Request(
                self.base + "/update.json",
                headers={"X-ClickThrough-Token": self.server.auth_token},
            )
            with urllib.request.urlopen(request) as response:
                payload = json.loads(response.read())
        finally:
            updates._cache.update(previous)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["latest"], "9.9.9")
        self.assertEqual(payload["url"], "https://example.test/app.exe")

    def test_a_path_that_escapes_the_front_end_is_refused(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(self.base + "/assets/%2e%2e/README.md")
        self.assertEqual(caught.exception.code, 404)


class AnEmptyWorkspaceStillExplainsItself(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.store = TraceStore(Path(cls.temporary.name))
        cls.server = make_server(cls.store, None, port=0, frontend="v1.2")
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)
        cls.temporary.cleanup()

    def test_the_data_script_is_empty_and_says_what_a_run_needs(self) -> None:
        request = urllib.request.Request(
            self.base + "/js/data.js",
            headers={"X-ClickThrough-Token": self.server.auth_token},
        )
        with urllib.request.urlopen(request) as response:
            text = response.read().decode("utf-8")
        payload = json.loads(text.split("=", 1)[1].rsplit(";", 1)[0])
        self.assertEqual(payload["projects"], [])
        self.assertEqual(payload["scenarios"], {})
        self.assertIn("ready", payload)
        self.assertIn("model", payload["ready"])
        self.assertIn("browser", payload["ready"])


class TheLegacyInterfaceStillExists(unittest.TestCase):
    def test_the_default_server_still_renders_v1(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            store = make_store(Path(temporary))
            server = make_server(store, None, port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                request = urllib.request.Request(
                    base + "/",
                    headers={"X-ClickThrough-Token": server.auth_token},
                )
                with urllib.request.urlopen(request) as response:
                    document = response.read().decode("utf-8")
                self.assertIn("Every application you have run against", document)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(2)


if __name__ == "__main__":
    unittest.main()
