"""Live view of a run in progress. Design §2.4, §8.

The live view's one hard job is honesty. A run being written is detected from
the trace store's own write order — evidence per step, ``run.json`` at the end —
and a run with no pixels must be shown as text rather than as a blank frame
pretending to be a screen (§8.3).

These tests drive the store directly: writing step artifacts without a
``run.json`` is exactly what the runner does mid-run. The server tests then
exercise the routes and the poll payload the way a browser would.
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from clickthrough.report.html import render_live, render_runs, render_watch
from clickthrough.report.live import (
    in_progress_run_ids,
    live_payload,
    watch_payload,
)
from clickthrough.report.server import make_server
from clickthrough.schema import Action, ActionKind, Outcome, Run, Step
from clickthrough.store import TraceStore

RUN_ID = "upgrade_workspace-scripted-strong-simulated-00"


def _store() -> TraceStore:
    return TraceStore(pathlib.Path(tempfile.mkdtemp()))


def _write_step(store, run_id, index, *, screen="Home", screen_id="home", route="/",
                png=None, probe=None):
    store.save_step_artifact(run_id, index, "screen.txt", screen)
    store.save_step_artifact(
        run_id, index, "dom.json", json.dumps({"screen_id": screen_id, "route": route})
    )
    if png is not None:
        store.save_step_artifact(run_id, index, "png", png)
    if probe is not None:
        store.save_step_artifact(run_id, index, "probe.json", json.dumps(probe))


def _in_progress_run(store, run_id=RUN_ID) -> str:
    _write_step(store, run_id, 0, screen="Home screen", screen_id="home", route="/")
    _write_step(store, run_id, 1, screen="Settings screen", screen_id="settings",
                route="/settings")
    return run_id


def _finish(store, run_id, *, scenario_id="upgrade_workspace"):
    """Write the run.json a finished run would have written."""
    store.save_run(
        Run(
            id=run_id,
            scenario_id=scenario_id,
            agent_model="scripted-strong",
            substrate="SimulatedBrowser",
            started_at="2026-09-29T00:00:00+00:00",
            outcome=Outcome.GOAL_REACHED,
            steps=[
                Step(run_id=run_id, index=0, action=Action(kind=ActionKind.CLICK),
                     timestamp=1.0),
                Step(run_id=run_id, index=1, action=Action(kind=ActionKind.TYPE, text="x"),
                     timestamp=2.0),
            ],
        )
    )


class TheInProgressSignal(unittest.TestCase):
    def test_a_run_with_steps_and_no_run_json_is_in_progress(self):
        store = _store()
        _in_progress_run(store)
        self.assertEqual(in_progress_run_ids(store), [RUN_ID])
        self.assertTrue(live_payload(store, RUN_ID)["in_progress"])

    def test_a_finished_run_is_not_in_progress_even_with_its_steps(self):
        store = _store()
        _in_progress_run(store)
        _finish(store, RUN_ID)
        self.assertEqual(in_progress_run_ids(store), [])
        payload = live_payload(store, RUN_ID)
        self.assertTrue(payload["finished"])
        self.assertFalse(payload["in_progress"])

    def test_a_directory_with_neither_steps_nor_run_json_is_not_a_run(self):
        store = _store()
        store.run_dir("empty-empty-none-00")
        self.assertEqual(watch_payload(store)["in_progress"], [])
        self.assertIsNone(live_payload(store, "empty-empty-none-00"))

    def test_the_newest_step_is_the_one_reported(self):
        store = _store()
        _in_progress_run(store)
        payload = live_payload(store, RUN_ID)
        self.assertEqual(payload["step"]["index"], 1)
        self.assertEqual(payload["step"]["screen_id"], "settings")
        self.assertEqual(payload["step"]["route"], "/settings")

    def test_a_finished_run_appears_in_the_recent_list(self):
        store = _store()
        _in_progress_run(store)
        _finish(store, RUN_ID)
        payload = watch_payload(store)
        self.assertEqual(payload["watching"], 0)
        self.assertEqual([e["run_id"] for e in payload["recent"]], [RUN_ID])
        self.assertEqual(payload["recent"][0]["outcome"], "goal_reached")


class TheLiveViewIsHonest(unittest.TestCase):
    def test_a_run_with_no_screenshots_shows_labelled_text_not_a_frame(self):
        store = _store()
        _in_progress_run(store)
        page = render_live(live_payload(store, RUN_ID))
        self.assertIn("The screen's rendered text, because no screenshot", page)
        # The text view is the visible one, and no image is offered at all: an
        # absent screenshot is never left in place to show as a broken icon.
        self.assertIn('id="live-text">', page)
        self.assertNotIn(f"/artifact?ref={RUN_ID}/steps/0001.png", page)

    def test_screen_text_is_fetched_by_the_browser_not_inlined(self):
        """Application content must not be scanned as if it were our copy."""
        store = _store()
        store.save_step_artifact(RUN_ID, 0, "screen.txt", "Your user profile and settings")
        store.save_step_artifact(
            RUN_ID, 0, "dom.json", json.dumps({"screen_id": "home", "route": "/"})
        )
        page = render_live(live_payload(store, RUN_ID))
        self.assertNotIn("user profile", page)
        self.assertIn(f'data-ref="{RUN_ID}/steps/0000.screen.txt"', page)
        self.assertIn("ctLoadScreenText", page)

    def test_a_run_with_a_screenshot_offers_the_image(self):
        store = _store()
        _write_step(store, RUN_ID, 0, png=b"\x89PNG\r\n")
        page = render_live(live_payload(store, RUN_ID))
        self.assertIn(f'/artifact?ref={RUN_ID}/steps/0000.png', page)
        self.assertIn('id="live-text" hidden>', page)

    def test_a_step_with_no_screen_evidence_says_so(self):
        store = _store()
        store.save_step_artifact(RUN_ID, 0, "probe.json", json.dumps({"action": "click"}))
        page = render_live(live_payload(store, RUN_ID))
        self.assertIn('id="live-noevidence">', page)


class TheActionIsHonest(unittest.TestCase):
    def test_a_probe_record_supplies_the_action(self):
        store = _store()
        _write_step(store, RUN_ID, 0, probe={"action": "click", "abstained": False})
        step = live_payload(store, RUN_ID)["step"]
        self.assertEqual(step["action"], "click")
        self.assertEqual(step["action_source"], "probe")

    def test_a_finished_run_supplies_the_action_from_run_json(self):
        store = _store()
        _in_progress_run(store)
        _finish(store, RUN_ID)
        step = live_payload(store, RUN_ID)["step"]
        self.assertEqual(step["action"], "type")
        self.assertEqual(step["action_source"], "run")

    def test_without_either_the_action_is_stated_as_not_recorded(self):
        store = _store()
        _in_progress_run(store)
        page = render_live(live_payload(store, RUN_ID))
        self.assertIn("not recorded yet — written with run.json when the run finishes", page)


class TheLiveViewPollsUntilDone(unittest.TestCase):
    def test_an_in_progress_page_polls(self):
        store = _store()
        _in_progress_run(store)
        page = render_live(live_payload(store, RUN_ID))
        self.assertIn('data-polling="1"', page)
        self.assertIn("setInterval", page)
        self.assertIn("/watch.json?run=", page)

    def test_a_finished_page_carries_no_poll(self):
        store = _store()
        _in_progress_run(store)
        _finish(store, RUN_ID)
        page = render_live(live_payload(store, RUN_ID))
        self.assertIn('data-polling="0"', page)
        self.assertNotIn("setInterval", page)

    def test_the_watch_list_reloads_only_while_something_is_in_progress(self):
        store = _store()
        _in_progress_run(store)
        self.assertIn("location.reload", render_watch(watch_payload(store)))
        _finish(store, RUN_ID)
        self.assertNotIn("location.reload", render_watch(watch_payload(store)))

    def test_the_poll_payload_flips_to_finished_when_run_json_appears(self):
        store = _store()
        _in_progress_run(store)
        self.assertFalse(live_payload(store, RUN_ID)["finished"])
        _finish(store, RUN_ID)
        self.assertTrue(live_payload(store, RUN_ID)["finished"])


class TheWorkspaceLinksToTheLiveView(unittest.TestCase):
    def test_the_runs_page_announces_a_run_in_progress(self):
        page = render_runs([], watching=1)
        self.assertIn('href="/watch"', page)
        self.assertIn("Watch the live view", page)

    def test_the_runs_page_is_otherwise_quiet(self):
        self.assertEqual(render_runs([]), render_runs([], watching=0))
        self.assertNotIn("Happening now", render_runs([]))


class ServedRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = _store()
        _in_progress_run(cls.store)
        cls.server = make_server(cls.store, None, port=0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, path):
        url = f"http://127.0.0.1:{self.port}{path}"
        request = urllib.request.Request(
            url, headers={"X-ClickThrough-Token": self.server.auth_token}
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read().decode("utf-8")

    def test_the_watch_listing_lists_the_run(self):
        status, body = self._get("/watch")
        self.assertEqual(status, 200)
        self.assertIn(RUN_ID, body)

    def test_the_live_page_for_the_run_polls(self):
        status, body = self._get("/watch?run=" + RUN_ID)
        self.assertEqual(status, 200)
        self.assertIn('id="live-status"', body)
        self.assertIn('data-polling="1"', body)

    def test_the_json_endpoint_reports_the_newest_step(self):
        status, body = self._get("/watch.json?run=" + RUN_ID)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["step"]["index"], 1)

    def test_an_unknown_run_is_not_found(self):
        self.assertEqual(self._get("/watch?run=no-such-run")[0], 404)
        self.assertEqual(self._get("/watch.json?run=no-such-run")[0], 404)

    def test_a_run_id_that_escapes_the_store_is_refused(self):
        self.assertEqual(self._get("/watch.json?run=..")[0], 404)
        self.assertEqual(self._get("/watch.json?run=../..%2Fetc")[0], 404)


if __name__ == "__main__":
    unittest.main()
