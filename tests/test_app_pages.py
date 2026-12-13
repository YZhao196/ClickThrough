"""The workspace pages: the run list, a run, the launcher, and setup. §2.1, §8.

The product is one person's tool, so these tests check the things that would
make it stop being one: that a run is visible whether it is recorded or being
written or never started, that the launcher cannot be turned into a way to run
something that is not a run, and that the copy the app authors still obeys §8.1.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

from clickthrough import credentials

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.orchestrator import run_scenario
from clickthrough.report import app as pages
from clickthrough.report.html import (
    NAV,
    RUN_SCREENS,
    SETTINGS_SCREENS,
    _SERVED_TOKENS,
    _TOKENS,
    FORBIDDEN_UI_WORDS,
    _CSS,
    _analytics_html,
    render_bundle,
    render_calibration,
    render_project,
    render_projects,
    render_new,
    render_run,
    render_report,
    render_runs,
    render_setup,
    settings_path,
)
from clickthrough.report.server import make_server
from clickthrough.runapp import RunJob, RunJobs, scenario_for, slug
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.schema import Action, ActionKind, Outcome, Run, Step
from clickthrough.store import TraceStore
from clickthrough.vlm.scripted import PROFILES, ScriptedPolicy


def _store() -> TraceStore:
    return TraceStore(pathlib.Path(tempfile.mkdtemp()))


def _modelled_batch(store: TraceStore, scenario_id: str = "upgrade_workspace", n: int = 3):
    scenario = scenarios()[scenario_id]
    run_scenario(
        store, scenario, get_app(scenario.app_ref), SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES["strong"]), n_runs=n,
    )
    return scenario


def _explore_batch(store: TraceStore, *, folder: str, goal: str = "create a workspace"):
    scenario = scenario_for(folder=folder, goal=goal)
    store.save_scenario(scenario)
    for index in range(2):
        run_id = f"{scenario.id}-claude-computer-use-chromium-{index:02d}"
        store.save_run(
            Run(
                id=run_id,
                scenario_id=scenario.id,
                agent_model="claude-computer-use",
                substrate="chromium",
                # A fixed, deliberately late stamp so ordering against a batch
                # built on the real clock is deterministic.
                started_at=f"2030-01-01T10:0{index}:00+00:00",
                outcome=Outcome.GOAL_REACHED,
                steps=[
                    Step(
                        run_id=run_id,
                        index=0,
                        action=Action(kind=ActionKind.CLICK, believed_label="New"),
                        timestamp=1.0,
                    )
                ],
            )
        )
    return scenario


# --------------------------------------------------------------------------
# Data assembly
# --------------------------------------------------------------------------


class TheRunsListListsWhatIsThere(unittest.TestCase):
    def test_a_modelled_batch_is_a_row_with_its_outcome_mix(self):
        store = _store()
        _modelled_batch(store, n=3)
        rows = pages.runs_index(store)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], "upgrade_workspace")
        self.assertEqual(row["agents"], 3)
        self.assertEqual(row["finished"], 3)
        self.assertEqual(row["url"], "/run/upgrade_workspace")
        self.assertIn("upgrade", row["goal"].lower())
        self.assertTrue(row["outcomes"])

    def test_an_explore_batch_shows_the_folder_and_is_unreviewed(self):
        store = _store()
        folder = tempfile.mkdtemp()
        _explore_batch(store, folder=folder)
        row = pages.runs_index(store)[0]
        self.assertEqual(row["id"], "explore-create-a-workspace")
        self.assertEqual(row["folder"], str(pathlib.Path(folder).resolve()))
        self.assertFalse(row["reviewed"])
        self.assertEqual(row["findings"], 0)

    def test_the_newest_batch_is_first(self):
        store = _store()
        _modelled_batch(store)
        _explore_batch(store, folder=tempfile.mkdtemp())
        rows = pages.runs_index(store)
        self.assertEqual(rows[0]["id"], "explore-create-a-workspace")

    def test_a_starting_job_is_a_row_before_any_trace_exists(self):
        store = _store()
        jobs = RunJobs()
        scenario = scenario_for(folder=tempfile.mkdtemp(), goal="a goal")
        # Registered without a thread: the page must see a run the moment it is
        # submitted, not once it has written something.
        jobs._jobs[scenario.id] = RunJob(
            scenario_id=scenario.id, folder="/tmp/x", goal="a goal"
        )
        rows = pages.runs_index(store, jobs)
        self.assertEqual([r["id"] for r in rows], [scenario.id])
        self.assertEqual(rows[0]["state"], "starting")

    def test_a_finding_written_by_a_review_is_counted(self):
        store = _store()
        scenario = _explore_batch(store, folder=tempfile.mkdtemp())
        run_id = f"{scenario.id}-claude-computer-use-chromium-00"
        store.save_findings(run_id, [])
        rows = pages.runs_index(store)
        self.assertTrue(rows[0]["reviewed"])
        self.assertEqual(rows[0]["findings"], 0)


class OneRunBlob(unittest.TestCase):
    def test_a_modelled_run_has_statistics_and_a_route(self):
        store = _store()
        _modelled_batch(store)
        blob = pages.run_blob(store, "upgrade_workspace")
        self.assertTrue(blob["modules"])
        self.assertEqual(blob["notices"], [])

    def test_an_explore_run_is_shown_without_an_app_model(self):
        store = _store()
        _explore_batch(store, folder=tempfile.mkdtemp())
        blob = pages.run_blob(store, "explore-create-a-workspace")
        # No app model means no statistics strip, and the notice says why rather
        # than the page showing zeroes it cannot stand behind.
        self.assertEqual(blob["modules"], [])
        self.assertEqual(len(blob["notices"]), 2)
        self.assertEqual({r["id"] for r in blob["runs"]}, {
            "explore-create-a-workspace-claude-computer-use-chromium-00",
            "explore-create-a-workspace-claude-computer-use-chromium-01",
        })

    def test_an_unknown_run_raises(self):
        with self.assertRaises(pages.RunNotFound):
            pages.run_blob(_store(), "no-such-run")

    def test_an_agent_run_id_resolves_to_its_batch(self):
        store = _store()
        _modelled_batch(store)
        run_id = store.runs_for("upgrade_workspace")[0].id
        self.assertEqual(pages.resolve_scenario_id(store, run_id), "upgrade_workspace")

    def test_a_run_id_that_escapes_the_store_is_refused(self):
        with self.assertRaises(pages.RunNotFound):
            pages.resolve_scenario_id(_store(), "../etc")


class LiveWiring(unittest.TestCase):
    def test_the_in_progress_agent_of_a_batch_is_found(self):
        store = _store()
        scenario = _explore_batch(store, folder=tempfile.mkdtemp())
        live_id = f"{scenario.id}-claude-computer-use-chromium-99"
        store.save_step_artifact(live_id, 0, "dom.json",
                                 json.dumps({"screen_id": "home", "route": "/"}))
        self.assertEqual(pages.live_for_scenario(store, scenario.id), live_id)
        self.assertIsNotNone(pages.build_live(store, scenario.id))

    def test_a_batch_with_nothing_running_has_no_live_payload(self):
        store = _store()
        _modelled_batch(store)
        self.assertIsNone(pages.build_live(store, "upgrade_workspace"))


# --------------------------------------------------------------------------
# Copy
# --------------------------------------------------------------------------


class ThePagesObeyTheWordGuard(unittest.TestCase):
    def _pages(self) -> dict[str, str]:
        store = _store()
        _explore_batch(store, folder=tempfile.mkdtemp())
        rows = pages.runs_index(store)
        blob = pages.run_blob(store, "explore-create-a-workspace")
        meta = pages.run_meta(store, "explore-create-a-workspace")
        return {
            "runs": render_runs(rows, watching=2),
            "new": render_new(),
            "setup": render_setup(pages.setup_info()),
            "run": render_run(blob, meta),
        }

    def test_no_page_contains_a_forbidden_word_in_its_own_copy(self):
        # Rendering raises if it does; this asserts the render succeeded and the
        # word is genuinely absent from the produced documents.
        for name, document in self._pages().items():
            lowered = document.lower()
            for word in FORBIDDEN_UI_WORDS:
                self.assertNotIn(
                    f" {word} ", f" {lowered} ", f"{name} page contains {word!r}"
                )

    def test_the_word_survives_contact_with_real_content(self):
        """The guard is on *our* copy, not on the application's or the person's.

        A goal is somebody's own sentence and an application's text is its own,
        so either can contain one of the four words this report may not say.
        A guard that refused to render would make the tool unusable against the
        content it exists to measure — which is the failure worth checking for,
        because it arrives the first time somebody points this at a real app
        rather than a fixture whose goals we wrote ourselves.

        Both the goal and the folder path are rendered inside `data-quoted`,
        which is what the guard exempts. The path matters independently: every
        Windows home directory contains one of the four words.
        """
        row = {
            "id": "x",
            "url": "/run/x",
            "goal": "let the user reset their password and invite a user",
            "folder": r"C:\Users\me\app",
            "label": "local",
            "when": "2026-09-29 10:00",
            "agents": 1,
            "finished": 1,
            "in_progress": 0,
            "outcomes": [],
            "difficulty": "1 of 1 reached the goal",
            "findings": 0,
            "reviewed": False,
            "state": "recorded",
            "job": None,
            "sort_when": "2026-09-29 10:00",
            "sort_order": 0,
        }
        page = render_runs([row])
        self.assertIn("reset their password", page)
        self.assertIn(r"C:\Users\me", page)

    def test_the_folder_is_quoted_back_and_marked_so(self):
        store = _store()
        _explore_batch(store, folder=tempfile.mkdtemp())
        page = render_runs(pages.runs_index(store))
        self.assertIn("data-quoted", page)

    def test_a_run_page_carries_the_shared_navigation(self):
        store = _store()
        _modelled_batch(store)
        blob = pages.run_blob(store, "upgrade_workspace")
        page = render_run(blob, pages.run_meta(store, "upgrade_workspace"))
        for href in ('href="/"', 'href="/new"', 'href="/settings"'):
            self.assertIn(href, page)
        self.assertIn("ClickThrough", page)

    def test_a_never_started_run_renders_the_reason_not_an_empty_report(self):
        job = {
            "scenario_id": "explore-x",
            "folder": "C:/apps/x",
            "goal": "do a thing",
            "state": "failed",
            "error": "RunUnavailable: no browser extra",
            "active": False,
        }
        page = render_run(None, {"id": "explore-x", "goal": "do a thing",
                                 "folder": "C:/apps/x"}, job=job)
        self.assertIn("did not start", page)
        self.assertIn("no browser extra", page)
        self.assertIn("No trace was written", page)


class TheHelpersAreShared(unittest.TestCase):
    def test_the_slug_is_the_one_the_cli_used(self):
        self.assertEqual(slug("Create a Workspace!"), "create-a-workspace")


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


class ServedWorkspace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = _store()
        cls.folder = tempfile.mkdtemp()
        _explore_batch(cls.store, folder=cls.folder)
        cls.server = make_server(cls.store, None, port=0)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_a_project_page_opens_and_an_unknown_one_does_not(self):
        """A project id is derived rather than stored, so it is matched, not looked up."""
        status, home = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn('href="/project/', home)
        project_id = home.split('href="/project/', 1)[1].split('"', 1)[0]
        status, body = self._get("/project/" + project_id)
        self.assertEqual(status, 200)
        self.assertIn("<dialog", body)
        self.assertEqual(self._get("/project/no-such-project")[0], 404)

    def test_a_project_id_cannot_walk_out_of_the_store(self):
        """The id arrives in a URL, so it gets the same suspicion as any other."""
        for attempt in ("/project/..%2f..%2fetc", "/project/.", "/project/%2e%2e"):
            with self.subTest(attempt=attempt):
                self.assertEqual(self._get(attempt)[0], 404)

    def test_the_projects_page_quotes_the_folder_back(self):
        """A folder path holds a word this interface may not say in its own voice."""
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("data-quoted", body)

    def setUp(self):
        # A private home and no key in the environment, so "no key configured"
        # is a fact of the test rather than of whichever machine runs it.
        self._home = tempfile.mkdtemp()
        self._previous = {
            name: os.environ.get(name)
            for name in (credentials.ENV_HOME, credentials.ENV_API_KEY,
                         credentials.ENV_AUTH_TOKEN)
        }
        for name in self._previous:
            os.environ.pop(name, None)
        os.environ[credentials.ENV_HOME] = self._home

    def tearDown(self):
        for name, value in self._previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def _save_key(self, key: str = "sk-ant-test-key-value-0000"):
        status, _, _ = self._post("/setup", {"key": key})
        self.assertEqual(status, 303)
        return key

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

    def _post(self, path, data):
        """POST and do not follow the redirect, so the 303 is visible."""
        body = urllib.parse.urlencode(data).encode()
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=body,
            method="POST",
            headers={"X-ClickThrough-Token": self.server.auth_token},
        )
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request) as response:
                return (
                    response.status,
                    response.headers.get("Location"),
                    response.read().decode("utf-8"),
                )
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.headers.get("Location"), exc.read().decode("utf-8")

    def test_the_runs_page_lists_the_run(self):
        status, body = self._get("/runs")
        self.assertEqual(status, 200)
        self.assertIn("explore-create-a-workspace", body)
        self.assertIn("Start a new run", body)

    def test_the_home_page_lists_projects(self):
        """`/` groups runs by what they were pointed at; `/runs` is the flat list."""
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("Projects", body)
        self.assertIn("Start a new run", body)
        # The project is named after the application, not the run.
        self.assertIn('href="/project/', body)
        self.assertIn('<dialog', body)

    def test_the_launcher_form_is_served(self):
        status, body = self._get("/new")
        self.assertEqual(status, 200)
        self.assertIn('action="/new"', body)
        self.assertIn('method="post"', body)

    def test_saving_a_key_leaves_the_settings_the_page_does_not_offer(self):
        """The page asks for one field; the store can hold four.

        The model, the effort and the base URL are still settable from the
        command line. Saving an API key on a page that never asked about them
        must not clear them, which is what "everything else is replaced
        outright" did until the page was narrowed to one field.
        """
        from clickthrough import credentials
        from clickthrough.runapp import save_model_settings

        save_model_settings(
            key="sk-ant-first", model="a-model", effort="high", base_url="https://gw/"
        )
        status, _, _ = self._post("/settings", {"key": "sk-ant-second"})
        self.assertEqual(status, 303)
        stored = credentials.load()
        self.assertEqual(stored.api_key, "sk-ant-second")
        self.assertEqual(stored.model, "a-model")
        self.assertEqual(stored.effort, "high")
        self.assertEqual(stored.base_url, "https://gw/")

    def test_a_field_submitted_empty_still_means_go_back_to_the_default(self):
        from clickthrough import credentials
        from clickthrough.runapp import save_model_settings

        save_model_settings(key="k", model="a-model")
        save_model_settings(key="k", model="")
        self.assertEqual(credentials.load().model, "")

    def test_settings_reports_the_configuration(self):
        status, body = self._get("/settings")
        self.assertEqual(status, 200)
        self.assertIn("Settings", body)

    def test_the_old_setup_address_still_arrives(self):
        """The page was called Setup until the header was given readable tabs.

        A bookmark should not stop working because a word changed, so the old
        address redirects rather than 404s.
        """
        status, body = self._get("/setup")
        self.assertIn(status, (200, 301, 302, 303))
        if status == 200:
            self.assertIn("Settings", body)

    def test_a_run_page_is_served_for_an_agent_run_id(self):
        status, body = self._get(
            "/run/explore-create-a-workspace-claude-computer-use-chromium-00"
        )
        self.assertEqual(status, 200)
        # The bare run URL is the overview; the other screens hang off it.
        self.assertIn("run-tabs", body)

    def test_every_screen_of_a_run_is_served(self):
        """The sections are places now, not anchors on one long page."""
        base = "/run/explore-create-a-workspace-claude-computer-use-chromium-00"
        for name, label, _ in RUN_SCREENS:
            path = base if name == "overview" else f"{base}/{name}"
            status, body = self._get(path)
            self.assertEqual(status, 200, f"{path} was not served")
            if name == "attacks":
                # The Attacks tab is adversarial-only; on a comprehension run
                # the route still resolves and says what it is for.
                self.assertIn("Attacks", body)
            else:
                self.assertIn(f">{label}</a>", body, f"{path} does not mark {label}")

    def test_an_unknown_screen_is_not_found(self):
        status, body = self._get(
            "/run/explore-create-a-workspace-claude-computer-use-chromium-00/nope"
        )
        self.assertEqual(status, 404)
        self.assertIn("Overview", body, "the error does not say what the screens are")

    def test_an_unknown_run_is_not_found(self):
        self.assertEqual(self._get("/run/no-such-run")[0], 404)

    def test_a_run_id_that_escapes_the_store_is_not_found(self):
        self.assertEqual(self._get("/run/..%2Fetc")[0], 404)

    def test_a_query_string_command_is_ignored(self):
        """The launcher reads the body, so a GET carrying a command starts nothing."""
        status, _ = self._get("/new?folder=/tmp&goal=x&start=rm%20-rf%20/")
        self.assertEqual(status, 200)
        self.assertEqual(self.server.jobs.all(), [])

    def test_a_post_with_no_body_fields_is_refused(self):
        # Query parameters are not the body, so this cannot be a run.
        status, _, body = self._post("/new?folder=/tmp&goal=x", {})
        self.assertEqual(status, 400)
        self.assertIn("Choose the application folder", body)
        self.assertEqual(self.server.jobs.all(), [])

    def test_a_post_to_a_missing_folder_is_refused_with_the_form(self):
        status, _, body = self._post("/new", {"folder": "Z:/no/such/place", "goal": "x"})
        self.assertEqual(status, 400)
        self.assertIn("not a directory", body)

    def test_a_submitted_run_is_started_in_the_background_and_redirected_to(self):
        self._save_key()
        folder = tempfile.mkdtemp()
        status, location, _ = self._post(
            "/new",
            {
                "folder": folder,
                "goal": "a goal that will not start",
                # A command that cannot succeed, so the run fails fast without a
                # browser or a model and the test stays hermetic.
                "start": "clickthrough-binary-that-does-not-exist",
                "agents": "2",
            },
        )
        self.assertEqual(status, 303)
        self.assertIsNotNone(location)
        scenario_id = urllib.parse.unquote(location.rsplit("/", 1)[-1])
        self.assertTrue(scenario_id.startswith("explore-"))
        # The response came back before the run finished: that is the point.
        deadline = time.time() + 15
        while time.time() < deadline:
            job = self.server.jobs.get(scenario_id)
            if job is not None and not job.active:
                break
            time.sleep(0.1)
        job = self.server.jobs.get(scenario_id)
        self.assertIsNotNone(job)
        self.assertEqual(job.state, "failed")
        status, body = self._get(location)
        self.assertEqual(status, 200)
        self.assertIn("did not start", body)


class TheDesignSystemsTypefacesAreServed(ServedWorkspace):
    """The tokens name IBM Plex. Without the files it silently falls back.

    A design system that falls back to whatever the machine has is one nobody
    notices has stopped being applied, which is exactly how this was found: the
    smoke run for the desktop shell reported 404s for every font the pages
    asked for.
    """

    def test_a_vendored_typeface_is_served(self):
        status, body = self._font("IBMPlexSans-Regular.woff2")
        self.assertEqual(status, 200)
        # A woff2 begins with the ASCII signature `wOF2`.
        self.assertTrue(body.startswith(b"wOF2"))

    def test_every_typeface_the_tokens_name_is_present(self):
        from clickthrough.report.html import _tokens

        page = self._get("/")[1]
        # The page's own stylesheet, plus the token file's @font-face rules.
        # The design system writes its font URLs relative (`../fonts/…`), and
        # `_tokens(served=True)` makes them absolute on the way into a page.
        # Either form has to name a file that is actually vendored.
        wanted = set(
            re.findall(r"url\(\"?(?:\.\./)?fonts/([\w.-]+\.woff2)", self._tokens_source())
        )
        self.assertTrue(wanted, "the tokens name no typefaces; has the file moved?")
        for name in sorted(wanted):
            with self.subTest(font=name):
                self.assertEqual(self._font(name)[0], 200)
        self.assertTrue(page, "the page did not render")

    def test_a_name_that_is_not_a_vendored_font_is_refused(self):
        for escape in ("../html.py", "..%2Fhtml.py", "credentials.json", "/etc/passwd"):
            with self.subTest(name=escape):
                status, _ = self._font(escape)
                self.assertEqual(status, 404)

    def _font(self, name):
        url = f"http://127.0.0.1:{self.port}/fonts/{name}"
        try:
            with urllib.request.urlopen(url) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, exc.read()

    @staticmethod
    def _tokens_source() -> str:
        # The *file*, not `_TOKENS`: the report strips @font-face on the way in,
        # so the vendored source is the only place the named typefaces survive.
        from pathlib import Path

        return (
            Path(__file__).resolve().parent.parent
            / "clickthrough"
            / "report"
            / "design"
            / "tokens"
            / "fonts.css"
        ).read_text(encoding="utf-8")


class BringYourOwnKey(ServedWorkspace):
    """The setup page stores a key, and never renders it back. §2.7."""

    SECRET = "sk-ant-api03-EXAMPLEKEYVALUE-never-render-me-4f2a"

    def test_with_no_key_the_page_says_so_and_points_at_the_run_page(self):
        _, body = self._get("/setup")
        self.assertIn("No key is set", body)
        self.assertIn('href="/new"', body)

    def test_a_saved_key_takes_effect_and_is_never_rendered_back(self):
        self._save_key(self.SECRET)
        _, body = self._get("/setup")
        self.assertNotIn(self.SECRET, body)
        self.assertNotIn(self.SECRET[6:-4], body)
        self.assertIn(self.SECRET[:6], body)          # the fingerprint is shown
        self.assertIn("credentials.json", body)       # and where the file is
        self.assertEqual(credentials.load().model, "")

    def test_a_model_and_effort_are_stored_and_an_unknown_effort_is_refused(self):
        status, _, _ = self._post(
            "/setup", {"key": self.SECRET, "model": "claude-sonnet-5", "effort": "low"}
        )
        self.assertEqual(status, 303)
        stored = credentials.load()
        self.assertEqual(stored.model, "claude-sonnet-5")
        self.assertEqual(stored.effort, "low")
        status, _, body = self._post("/setup", {"effort": "turbo"})
        self.assertEqual(status, 400)
        self.assertIn("not one of", body)

    def test_a_blank_key_field_keeps_the_stored_key(self):
        self._save_key(self.SECRET)
        self._post("/setup", {"model": "claude-sonnet-5"})
        stored = credentials.load()
        self.assertEqual(stored.effort, "")
        self.assertEqual(stored.model, "claude-sonnet-5")
        # The key survived the edit without being retyped or shown.
        self.assertIn(self.SECRET[:6], self._get("/setup")[1])

    def test_the_key_is_never_taken_from_a_query_string(self):
        status, _ = self._get(f"/setup?key={self.SECRET}")
        self.assertEqual(status, 200)
        # A GET does not store anything, and the key is not in the page it returns.
        self.assertFalse(credentials.load().configured)
        self.assertNotIn(self.SECRET, self._get("/setup")[1])

    def test_forgetting_the_stored_key_removes_it(self):
        self._save_key(self.SECRET)
        status, location, _ = self._post("/setup", {"action": "clear"})
        self.assertEqual(status, 303)
        self.assertIn("cleared", location)
        self.assertFalse(credentials.load().configured)
        self.assertIn("No key is set", self._get("/setup")[1])

    def test_a_run_cannot_start_without_a_key_and_says_so(self):
        folder = tempfile.mkdtemp()
        status, _, body = self._post(
            "/new", {"folder": folder, "goal": "x", "start": "no-such-binary"}
        )
        self.assertEqual(status, 400)
        self.assertIn("No API key is set", body)
        self.assertEqual(self.server.jobs.all(), [])

    def test_a_run_starts_once_a_key_is_stored(self):
        self._save_key()
        folder = tempfile.mkdtemp()
        status, location, _ = self._post(
            "/new", {"folder": folder, "goal": "x", "start": "no-such-binary"}
        )
        self.assertEqual(status, 303)
        self.assertIsNotNone(location)
        self.assertTrue(self.server.jobs.all())

    def test_what_the_page_may_show_carries_no_part_of_the_key(self):
        # The display surface is fingerprint, source and configured; this is the
        # mechanical half of the rule the setup page obeys.
        self._save_key(self.SECRET)
        document = self._get("/setup")[1]
        for fragment in (self.SECRET, self.SECRET[:12], self.SECRET[12:24], self.SECRET[-12:]):
            self.assertNotIn(fragment, document)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102 — a test helper
        return None


if __name__ == "__main__":
    unittest.main()


class TheLauncherOffersTheSafeMode(BringYourOwnKey):
    """A guard nobody can reach from the interface is a guard in a comment."""

    def test_the_form_offers_a_dry_run(self):
        status, page = self._get("/new")
        self.assertEqual(status, 200)
        self.assertIn('name="dry_run"', page)
        self.assertIn("click nothing", page)
        # And says what it is for, because "dry run" alone does not tell
        # somebody that this is the mode to use on anything real.
        self.assertIn("real consequences", page)

    def test_a_rejected_submission_keeps_the_choice(self):
        # If the form forgot it on the way back, somebody would fix their folder
        # path, resubmit, and quietly get a run that clicks.
        status, _, page = self._post(
            "/new", {"folder": "", "goal": "log in", "dry_run": "1"}
        )
        self.assertEqual(status, 400)
        self.assertIn('name="dry_run" type="checkbox" value="1" checked', page)

    def test_the_form_offers_declared_friction(self):
        """§4.3 has to be reachable from the interface, or it is a terminal feature.

        A run started from this page that cannot say "this confirmation is
        deliberate" will report the safeguard as a defect, and there is nothing
        on the page to suggest otherwise.
        """
        status, page = self._get("/new")
        self.assertEqual(status, 200)
        self.assertIn('name="sanctioned"', page)
        self.assertIn("deliberate friction", page.lower())
        self.assertIn("/path: why it is there", page)


# --------------------------------------------------------------------------
# Where to look — the analytics, rendered
# --------------------------------------------------------------------------


class ThePageSaysWhereToLook(unittest.TestCase):
    """`ANALYTICS.md` is the reasoning; this is the page it was for.

    The page is the only place a person meets these numbers, so what it has to
    get right is not the arithmetic — `tests/test_analytics.py` holds that — but
    the two things that make a number trustworthy on a page: it is shown with
    its denominator, and a screen without enough steps to rank is not ranked.
    """

    def _blob(self, store: TraceStore) -> dict:
        _modelled_batch(store, n=3)
        return pages.run_blob(store, "upgrade_workspace")

    def test_the_section_is_rendered_from_the_blob(self):
        store = _store()
        blob = self._blob(store)
        self.assertIn("analytics", blob, "the blob carries no analytics")
        page = render_run(blob, pages.run_meta(store, "upgrade_workspace"))
        self.assertIn('id="where"', page)
        self.assertIn("Where to look", page)

    def test_where_to_look_is_the_overview_and_findings_is_its_own_screen(self):
        """It answers "which screen do I open", which is the first question.

        It used to sit above the findings on one long page. Both are screens
        now, so the claim is about which screen owns which section rather than
        about the order of two headings.
        """
        store = _store()
        blob = self._blob(store)
        meta = pages.run_meta(store, "upgrade_workspace")
        overview = render_run(blob, meta, screen="overview")
        self.assertIn('id="where"', overview)
        self.assertNotIn('id="findings"', overview)
        findings = render_run(blob, meta, screen="findings")
        self.assertIn('id="findings"', findings)
        self.assertNotIn('id="where"', findings)

    def test_a_screen_carries_its_own_heading_and_the_tabs(self):
        store = _store()
        blob = self._blob(store)
        findings = render_run(
            blob, pages.run_meta(store, "upgrade_workspace"), screen="findings"
        )
        self.assertIn("Ranked findings", findings)
        self.assertIn('class="run-tab is-current"', findings)
        self.assertIn("Overview", findings, "the way back is not on the page")

    def test_a_rate_is_never_shown_without_its_denominator(self):
        store = _store()
        blob = self._blob(store)
        page = render_run(blob, pages.run_meta(store, "upgrade_workspace"))
        for screen in blob["analytics"]["screens"]:
            self.assertIn(
                f'{screen["no_progress"]} of {screen["steps"]}',
                page,
                "a rate was rendered without the count it was taken over",
            )

    def test_a_screen_with_too_few_steps_is_reported_and_not_ranked(self):
        """Ranking a screen on one step teaches a reader to ignore the ranking.

        Built by hand because the fixture's screens all have enough steps, and a
        skipped test would leave the one rule that matters most here unchecked.
        """
        def row(screen, steps, no_progress, rankable):
            return {
                "screen": screen, "title": screen, "reached_by": 1, "visits": 1,
                "steps": steps, "no_progress": no_progress, "misread": 0,
                "reversals": 0, "loops": 0, "longest_visit": steps,
                "failure_rate": no_progress / steps, "rankable": rankable,
            }

        # Named so that alphabetical order is the opposite of the ranking, or the
        # ordering assertion below would pass without the ranking doing anything.
        section = _analytics_html(
            {
                "runs": 2,
                "finished": 2,
                "floor": 3,
                "hardest": ["/zebra"],
                "screens": [row("/apple", 1, 0, False), row("/zebra", 4, 4, True)],
                "first_wrong_turn": {"r1": 0},
                "stopped_at": {"r1": "/zebra"},
                "misreadings": [
                    {
                        "run_id": "r1",
                        "step": "2",
                        "screen": "/zebra",
                        "believed": "Save draft",
                        "actual": "Delete pipeline",
                    }
                ],
            },
            {},
        )
        self.assertIn("too few steps to rank", section)
        self.assertIn("4 of 4", section, "the ranked screen lost its denominator")
        self.assertIn("Save draft", section)
        self.assertIn("Delete pipeline", section)
        self.assertLess(
            section.index("/zebra"),
            section.index("/apple"),
            "the worst screen was not put first",
        )

    def test_the_screen_names_come_back_quoted(self):
        """A screen name is a URL path, which is store data and not our copy. §8.1."""
        store = _store()
        blob = self._blob(store)
        page = render_run(blob, pages.run_meta(store, "upgrade_workspace"))
        for screen in blob["analytics"]["screens"]:
            self.assertIn(f'<code data-quoted>{screen["screen"]}</code>', page)


    def test_the_notices_explain_the_run_once_and_the_caveat_everywhere(self):
        """Five copies of the preamble is five paragraphs before the content.

        The caveat is different: every screen shows figures, and §1.2 is not a
        property of one page.
        """
        store = _store()
        blob = self._blob(store)
        meta = pages.run_meta(store, "upgrade_workspace")
        overview = render_run(blob, meta, screen="overview")
        swimlane = render_run(blob, meta, screen="swimlane")
        self.assertIn("What these figures are", swimlane)
        self.assertIn("What these figures are", overview)
        notices = len(re.findall(r"What this run is", overview))
        if notices:
            self.assertEqual(
                len(re.findall(r"What this run is", swimlane)),
                0,
                "the page-level notices were repeated on a later screen",
            )


class TheBreadcrumbSaysWhatTheNavSays(unittest.TestCase):
    def test_every_crumb_home_uses_the_nav_word(self):
        """A crumb is a link to a named place, so it has to use that name.

        The nav's first entry was renamed to "Projects" and the run, watch and
        new-run pages kept saying "All runs" — two names for one destination, on
        the same page, one above the other.
        """
        words = dict(NAV)
        home = words["/"]
        for document in (
            render_new(),
            render_run(None, {"id": "x", "goal": "do a thing", "folder": ""}),
        ):
            crumb = re.search(r'<p class="crumbs">.*?</p>', document, re.S)
            self.assertIsNotNone(crumb, "a page lost its breadcrumb")
            self.assertIn(f'href="/">', crumb.group(0))
            self.assertIn(f"{home}</a>", crumb.group(0))
            self.assertNotIn("All runs", crumb.group(0))

    def test_a_page_owned_crumb_is_placed_by_the_page_head(self):
        """The run page emits its crumb itself, outside `.page-head`.

        Everything else on that page sits in a 1060px column with 24px of side
        padding, so a crumb the shell did not place rendered at the window edge,
        hard left of the title it belongs above.
        """
        page = render_run(None, {"id": "x", "goal": "do a thing", "folder": ""})
        self.assertIn('<div class="ct-enter">', page)
        self.assertLess(
            page.index('<p class="crumbs">'),
            page.index('<header class="page-head">'),
            "the crumb is no longer outside the page head, so this test is stale",
        )
        self.assertIn(".ct-enter>.crumbs{", _CSS)


class TheModifierClassesDoNotLeak(unittest.TestCase):
    """Three marks share two class names, and a bare selector crossed them.

    `.np` is the 2px lane marker and also the name of the legend's swatch for
    it, so `position:absolute` from the lane rule applied to the legend, which
    floated out of the legend and sat near the top of the page as a stray black
    bar. `.structural` is both a finding tag and a modifier on `.swim-ep` and
    `.swatch`, so the tag's dashed border and padding dressed episode bars and
    made the legend's key 18px wide instead of 14.
    """

    def test_the_lane_marker_rule_is_scoped_to_the_lane(self):
        self.assertIn(".lane-track>.np{", _CSS)
        self.assertNotIn("\n.np{", _CSS)

    def test_the_structural_tag_rule_is_scoped_to_the_finding_head(self):
        self.assertIn(".finding-head>.structural{", _CSS)
        self.assertNotIn("\n.structural{", _CSS)


# --------------------------------------------------------------------------
# Calibration — the labels, read back (§7, SCREENS.md §9)
# --------------------------------------------------------------------------


def _labelled_store(
    store: TraceStore,
    *,
    tenant: str = "acme",
    verdicts: tuple[str, ...] = ("confirmed", "dismissed"),
):
    """A store with one run, two findings, and a verdict left on one of each.

    Built by hand rather than by running the pipeline: findings come from the
    source review, which needs a model and a folder, and what is under test here
    is the join from a label back to a finding and its question family.

    ``verdicts[0]`` is left on the finding with no model judgment and
    ``verdicts[1]`` on the one carrying a judgment, which is what lets a test
    reach the "dismissed a deterministic finding" branch.
    """
    from clickthrough.schema import Finding, Judgment, JudgmentKind, Label, Provenance

    scenario = scenario_for(folder=tempfile.mkdtemp(), goal="do a thing")
    store.save_scenario(scenario)
    run_id = f"{scenario.id}-claude-computer-use-chromium-00"
    store.save_run(
        Run(
            id=run_id,
            scenario_id=scenario.id,
            agent_model="claude-computer-use",
            substrate="chromium",
            started_at="2030-01-01T10:00:00+00:00",
            outcome=Outcome.GOAL_REACHED,
        )
    )

    plain = Finding(
        id="f-deterministic",
        tenant_id=tenant,
        kind="unnecessary_click",
        screen_ref="/step/one",
        summary="the agent pressed a control that changed nothing",
        severity=0.5,
    )
    judged = Finding(
        id="f-modelled",
        tenant_id=tenant,
        kind="comprehension_failure",
        screen_ref="/step/two",
        summary="the screen did not say what it was for",
        severity=0.4,
        judgments=[
            Judgment(
                kind=JudgmentKind.ATTRIBUTABILITY,
                step_index=0,
                value="app_communicated_poorly",
                confidence=0.8,
                model_identity="judge",
                model_version="test",
                question_id="q1",
                provenance=Provenance.JUDGE,
            )
        ],
    )
    store.save_findings(run_id, [plain, judged])

    for index, verdict in enumerate(verdicts):
        store.save_label(
            Label(
                finding_id="f-modelled" if index else "f-deterministic",
                tenant_id=tenant,
                verdict=verdict,
                labelled_at="2030-01-01T11:00:00+00:00",
                labeller="test",
            )
        )
    return scenario


class TheCalibrationPageReadsTheLabelsBack(unittest.TestCase):
    def test_a_store_with_no_labels_says_so_and_what_produces_them(self):
        store = _store()
        info = pages.calibration_info(store)
        self.assertEqual(info["labels"], 0)
        page = render_calibration(info)
        self.assertIn("No labels have been left", page)
        self.assertIn("Findings screen", page, "the page does not say where to leave one")

    def test_the_labels_are_counted_by_verdict(self):
        store = _store()
        _labelled_store(store)
        info = pages.calibration_info(store)
        self.assertEqual(info["labels"], 2)
        tenant = info["tenants"][0]
        self.assertEqual(tenant["tenant"], "acme")
        self.assertEqual(tenant["confirmed"], 1)
        self.assertEqual(tenant["dismissed"], 1)

    def test_the_question_family_comes_from_the_finding_not_the_label(self):
        """A label carries a verdict. What it is *about* is the finding's judgment."""
        store = _store()
        _labelled_store(store)
        info = pages.calibration_info(store)
        families = {f["family"] for f in info["tenants"][0]["families"]}
        self.assertEqual(families, {"attributability"})

    def test_a_family_below_the_floor_is_reported_as_needing_more(self):
        store = _store()
        _labelled_store(store)
        info = pages.calibration_info(store)
        family = info["tenants"][0]["families"][0]
        self.assertFalse(family["ready"])
        self.assertEqual(family["needed"], info["min_labels"] - family["n_labels"])
        page = render_calibration(info)
        self.assertIn("more", page)

    def test_a_dismissed_finding_with_no_model_opinion_is_called_out(self):
        """The one disagreement with no model opinion to blame. §5, §4.3.

        It is listed as an argument about the metric rather than as a defect,
        because a deterministic finding is recomputable from the trace and a
        dismissal does not settle which side was wrong.
        """
        store = _store()
        _labelled_store(store, verdicts=("dismissed", "confirmed"))
        info = pages.calibration_info(store)
        disputed = info["tenants"][0]["disputed_deterministic"]
        self.assertEqual([d["finding_id"] for d in disputed], ["f-deterministic"])
        page = render_calibration(info)
        self.assertIn("raised with no model opinion", page)
        self.assertIn("/step/one", page)
        # The finding that carried a judgment was confirmed, so it is not a
        # dispute — and the page must not list it as one.
        self.assertNotIn("/step/two", page)

    def test_every_family_is_shown_and_none_is_averaged_away(self):
        store = _store()
        _labelled_store(store)
        page = render_calibration(pages.calibration_info(store))
        self.assertIn("attributability", page)
        self.assertIn("never averaged", page)

    def test_the_page_is_reachable_and_says_what_it_costs_to_earn(self):
        store = _store()
        _labelled_store(store)
        page = render_calibration(pages.calibration_info(store))
        self.assertIn("50", page, "the floor is not stated")

    def test_an_error_over_one_label_is_withheld_rather_than_shown(self):
        """An error over one pair is not an error.

        The same rule as `analytics.MIN_STEPS_TO_RANK`: a figure nobody should
        act on is worse on a page than no figure, because it travels.
        """
        store = _store()
        _labelled_store(store)
        info = pages.calibration_info(store)
        self.assertIsNotNone(info["tenants"][0]["families"][0]["ece"])
        page = render_calibration(info)
        self.assertIn("too few labels to measure", page)
        self.assertNotIn("18%", page)


class EveryControlLooksLikeOne(unittest.TestCase):
    """A control that does not look like one is found by accident or not at all.

    These are structural checks on the markup and the stylesheet rather than
    appearance tests: what can be asserted here is that the affordance exists and
    that nothing has been given a style that removes it.
    """

    def test_a_thumbnail_says_it_opens(self) -> None:
        """It is a picture in a box. Nothing about a screenshot says "Enlarge"."""
        page = render_projects(
            [
                _FakeProject(
                    id="p", name="An App", where="C:/an-app",
                    preview_ref="runs/x/steps/0.png",
                )
            ]
        )
        self.assertIn('class="preview preview-open"', page)
        self.assertIn('<span class="preview-hint" aria-hidden="true">Enlarge</span>', page)
        self.assertIn(".preview-hint{", _CSS)

    def test_a_thumbnail_with_nothing_to_show_is_not_a_button(self) -> None:
        page = render_projects([_FakeProject(id="p", name="An App", where="C:/an-app")])
        card = page.split('<li class="project-card"', 1)[1].split("</li>", 1)[0]
        self.assertIn('class="preview preview-empty"', card)
        self.assertNotIn("<button", card, "a control that opens nothing was offered")

    def test_the_base_button_reacts_to_the_pointer(self) -> None:
        """A border and a background alone read as a chip, not a control."""
        self.assertIn(".btn:hover{", _CSS)
        self.assertIn(".btn:active{", _CSS)

    def test_a_link_used_as_a_button_is_drawn_as_one(self) -> None:
        """Cancel, Open calibration and Watch the live view are anchors, not buttons.

        They sit where a button goes, so they are drawn as one — otherwise the
        page asks a reader to know which of two identical-looking things is
        clickable.
        """
        self.assertIn("a.btn{", _CSS)
        page = render_setup(pages.setup_info())
        self.assertIn('class="btn"', page, "the save and forget controls are not buttons")

    def test_plain_links_underline_on_hover(self) -> None:
        self.assertIn("a:hover{text-decoration:underline}", _CSS)

    def test_the_way_back_is_drawn_as_a_control(self) -> None:
        """It is the only route from a run to the projects list."""
        page = render_run(None, {"id": "x", "goal": "do a thing", "folder": ""})
        self.assertIn('class="crumb-back"', page)
        self.assertIn(".crumbs a{", _CSS)

    def test_a_disclosure_keeps_its_marker(self) -> None:
        self.assertIn("summary::marker{", _CSS)


class _FakeProject:
    """Enough of a project to render one card."""

    def __init__(self, *, id, name, where, preview_ref="", live_run_id=""):
        self.id = id
        self.name = name
        self.where = where
        self.preview_ref = preview_ref
        self.live_run_id = live_run_id
        self.run_count = 1
        self.in_progress = 0
        self.last_when = "2026-01-01T00:00:00+00:00"
        self.newest = {"id": "s"}



class BundlingRunsOnTheProjectPage(unittest.TestCase):
    """The one thing here that is stored rather than derived from the runs."""

    def test_every_run_on_the_page_is_tickable(self) -> None:
        store = _store()
        _modelled_batch(store)
        project = pages.projects(store)[0]
        page = render_project(project)
        self.assertIn('name="run"', page)
        self.assertIn('name="project_id"', page)
        self.assertIn('action="/bundle"', page)

    def test_the_folder_path_is_not_carried_in_the_form(self) -> None:
        r"""A path in an attribute is outside every `data-quoted` element.

        The guard scans what this module authored, and a hidden field holding a
        home directory is markup this module wrote. The server looks the key up
        from the project id instead, so there is nothing to carry.
        """
        store = _store()
        _modelled_batch(store)
        project = pages.projects(store)[0]
        page = render_project(project)
        form = page.split('<form class="bundle-form"', 1)[1].split("</form>", 1)[0]
        self.assertNotIn(project.key, form)
        self.assertNotIn('name="project" value', form)

    def test_a_bundle_is_listed_once_it_exists(self) -> None:
        store = _store()
        _modelled_batch(store)
        project = pages.projects(store)[0]
        pages.create_bundle(store, name="Before the redesign", project_key=project.key,
                      run_ids=[str(project.runs[0]["id"])])
        page = render_project(
            project, bundles=pages.bundles_for(store, project.key)
        )
        self.assertIn("Before the redesign", page)
        self.assertIn('href="/bundle/', page)

    def test_the_page_says_when_a_bundle_was_saved(self) -> None:
        store = _store()
        _modelled_batch(store)
        project = pages.projects(store)[0]
        page = render_project(project, notice="The bundle was saved.")
        self.assertIn("The bundle was saved.", page)

    def test_a_run_whose_trace_is_gone_is_named_rather_than_dropped(self) -> None:
        store = _store()
        _modelled_batch(store)
        project = pages.projects(store)[0]
        bundle = pages.create_bundle(
            store, name="Half gone", project_key=project.key, run_ids=["no-such-run"]
        )
        page = render_bundle(pages.bundle_view(store, bundle), project)
        self.assertIn("no longer in the store", page)
        self.assertIn("no-such-run", page)


class TheSettingsAreScreensToo(unittest.TestCase):
    """One page of five sections asked a person to scroll past everything the
    tool can be told in order to change the one thing they came for."""

    def test_every_settings_screen_renders(self) -> None:
        for key, label, _, _ in SETTINGS_SCREENS:
            if key == "calibration":
                continue  # its own route, checked by the server test below
            page = render_setup(pages.setup_info(), screen=key)
            self.assertIn(f"{label}</a>", page, f"{key} does not mark its tab")
            self.assertIn('class="run-tab is-current"', page)

    def test_each_screen_shows_only_its_own_section(self) -> None:
        key = render_setup(pages.setup_info(), screen="key")
        browser = render_setup(pages.setup_info(), screen="browser")
        self.assertIn("Your key", key)
        self.assertNotIn("<h2>Browser</h2>", key)
        self.assertIn("<h2>Browser</h2>", browser)
        self.assertNotIn("<h2>Your key</h2>", browser)

    def test_an_unknown_screen_falls_back_rather_than_failing(self) -> None:
        page = render_setup(pages.setup_info(), screen="nope")
        self.assertIn("<h2>Your key</h2>", page)

    def test_each_tab_links_straight_to_its_screen(self) -> None:
        """A bookmark to /settings must open the thing people bookmark it for.

        Calibration is a screen of the settings and a route of its own. Its tab
        links to it directly rather than to a settings address that only
        redirects, or the tab could not recognise itself as current once open.
        """
        self.assertEqual(settings_path("key"), "/settings")
        self.assertEqual(settings_path("browser"), "/settings/browser")
        self.assertEqual(settings_path("calibration"), "/calibration")
        for key, _, href, _ in SETTINGS_SCREENS:
            self.assertEqual(settings_path(key), href)

    def test_the_calibration_page_carries_the_same_tabs(self) -> None:
        """One screen of the set, even though it is a route of its own.

        Without this it opens with no way back to the settings it belongs to,
        and the tab that led there cannot show itself as current.
        """
        page = render_calibration(pages.calibration_info(_store()))
        self.assertIn('aria-label="Screens of the settings"', page)
        self.assertIn('class="run-tab is-current"', page)
        self.assertIn(">Calibration</a>", page)

    def test_the_calibration_text_is_a_sentence(self) -> None:
        """Every screen's blurb is prose, not a telegraphic label."""
        for _, _, _, blurb in SETTINGS_SCREENS:
            self.assertTrue(blurb[:1].isupper(), blurb)
            self.assertTrue(blurb.endswith("."), blurb)


class NothingIsOutOfReach(unittest.TestCase):
    """A page that exists and nothing links to is a page nobody has.

    The flat run list was served, documented as reachable from the projects
    page, and linked from nowhere. A crawl of every route from `/` found
    eighteen pages and not that one.
    """

    def test_the_projects_page_links_to_the_flat_list(self) -> None:
        store = _store()
        _modelled_batch(store)
        page = render_projects(pages.projects(store))
        self.assertIn('href="/runs"', page)

    def test_the_flat_list_says_it_is_the_same_runs_by_time(self) -> None:
        """The two lists answer different questions, and the copy says which."""
        page = render_runs(pages.runs_index(_store()))
        self.assertIn("Every run you have made", page)

    def test_the_introduction_can_be_asked_for_again(self) -> None:
        """It is shown once and has no address anybody knows.

        Without this the only way back is deleting a file in the home
        directory, which is not a thing to ask of somebody who wants to show a
        colleague what the tool does.
        """
        page = render_setup(pages.setup_info(), screen="commands")
        self.assertIn('value="reset"', page)
        self.assertIn("Show the introduction again", page)


class TheWelcomeCanBeReset(unittest.TestCase):
    def test_resetting_clears_the_record(self) -> None:
        from clickthrough import onboarding

        home = pathlib.Path(tempfile.mkdtemp())
        original = onboarding.home
        onboarding.home = lambda: home  # type: ignore[assignment]
        try:
            onboarding.mark_done("2026-09-30T10:00:00+00:00")
            self.assertTrue(onboarding.is_done())
            onboarding.reset()
            self.assertFalse(onboarding.is_done())
        finally:
            onboarding.home = original  # type: ignore[assignment]


class TheDesignSystemIsActuallyApplied(unittest.TestCase):
    """Vendoring a design system is not the same as using one.

    The tokens were in the tree and applied nowhere: the typefaces were stripped
    from both documents, so every page rendered in the system fallback, and the
    dark block had no way to be reached. These hold the wiring rather than the
    values — the values are the design system's business, not this test's.
    """

    def test_the_tokens_are_the_systems_own_files(self) -> None:
        """Not a generated subset: the authored set is what the system is."""
        from clickthrough.report.html import TOKEN_FILES

        root = (
            pathlib.Path(__file__).resolve().parent.parent
            / "clickthrough" / "report" / "design" / "tokens"
        )
        for name in TOKEN_FILES:
            with self.subTest(file=name):
                self.assertTrue((root / name).is_file(), f"{name} is not vendored")
        # The motion set is the one that was missing entirely from the generated
        # copy, so it is the one worth naming.
        self.assertIn("--motion-duration-fast-01", _SERVED_TOKENS)
        self.assertIn("--motion-easing-productive-entrance", _SERVED_TOKENS)

    def test_the_durations_are_defined_once(self) -> None:
        """Two definitions of one duration is how they drift apart."""
        self.assertNotIn("--motion-duration-fast-01:", _CSS)
        self.assertIn("--motion-duration-fast-01:", _SERVED_TOKENS)

    def test_a_served_page_keeps_the_typefaces_and_the_artifact_does_not(self) -> None:
        """The interface loads IBM Plex; the emailed file stays one file."""
        self.assertIn("@font-face", _SERVED_TOKENS)
        self.assertNotIn("@font-face", _TOKENS)

    def test_the_font_urls_are_absolute(self) -> None:
        """Relative resolves from `/` and from nowhere else.

        A page at `/settings/model` would ask for `/settings/fonts/…`, get a
        404, and fall back — which is how a design system stops being one
        without anybody noticing.
        """
        self.assertIn('url("/fonts/', _SERVED_TOKENS)
        self.assertNotIn('url("../fonts/', _SERVED_TOKENS)

    def test_every_typeface_the_system_names_is_served_with_that_name(self) -> None:
        named = set(re.findall(r'url\("/fonts/([\w.-]+\.woff2)"', _SERVED_TOKENS))
        self.assertTrue(named, "the tokens name no typefaces any more")
        for name in sorted(named):
            with self.subTest(font=name):
                path = (
                    pathlib.Path(__file__).resolve().parent.parent
                    / "clickthrough" / "report" / "design" / "fonts" / name
                )
                self.assertTrue(path.is_file(), f"{name} is named but not vendored")

    def test_both_themes_are_reachable(self) -> None:
        """The dark block existed and nothing could reach it."""
        self.assertIn('[data-theme="dark"]', _SERVED_TOKENS)
        page = render_new()
        self.assertIn("clickthrough-theme", page, "nothing chooses a theme")
        self.assertIn("data-theme-toggle", page, "nothing changes it")

    def test_a_served_page_sets_the_theme_before_the_stylesheet(self) -> None:
        """Set it later and a reader on a dark machine gets a white flash."""
        page = render_new()
        self.assertLess(
            page.index("clickthrough-theme"),
            page.index("<style>"),
            "the theme is chosen after the stylesheet, so it will flash",
        )

    def test_the_emailed_file_carries_the_control_and_no_external_asset(self) -> None:
        store = _store()
        _modelled_batch(store)
        html = render_report(pages.run_blob(store, "upgrade_workspace"))
        self.assertIn("data-theme-toggle", html)
        self.assertNotIn("@font-face", html)
        self.assertNotIn("/fonts/", html)


class TheReportSpeaksTheSystemsStatusColours(unittest.TestCase):
    """"OK" and "warning" were aliased to plain text colour, so they matched."""

    def test_status_resolves_to_a_support_colour(self) -> None:
        for alias, token in (
            ("--ok", "--support-success"),
            ("--warn", "--support-warning"),
            ("--bad", "--support-error"),
        ):
            with self.subTest(alias=alias):
                self.assertIn(f"{alias}:var({token})", _CSS)

    def test_the_support_colours_differ_between_themes(self) -> None:
        """A status colour that does not move with the theme is the wrong one."""
        for token in ("--support-success:", "--support-error:"):
            with self.subTest(token=token):
                light = _SERVED_TOKENS.split('[data-theme="dark"]')[0]
                dark = _SERVED_TOKENS.split('[data-theme="dark"]')[1]
                self.assertIn(token, light)
                self.assertIn(token, dark)
                get = lambda b: re.search(re.escape(token) + r"\s*([^;]+);", b).group(1).strip()
                self.assertNotEqual(get(light), get(dark), f"{token} is the same in both")


class TheControlsHaveStates(unittest.TestCase):
    def test_focus_is_drawn_inside_the_control(self) -> None:
        """A ring outside a button in a row moves the row when it is focused."""
        self.assertIn("outline:2px solid var(--focus);outline-offset:-2px", _CSS)

    def test_a_disabled_control_looks_disabled(self) -> None:
        self.assertIn("cursor:not-allowed", _CSS)
        self.assertIn("--border-disabled", _CSS)
        self.assertIn("--text-disabled", _CSS)

    def test_hover_and_press_come_from_the_layer_tokens(self) -> None:
        self.assertIn("--layer-hover-01", _CSS)
        self.assertIn("--layer-active-01", _CSS)

    def test_the_primary_button_uses_the_systems_hover_colour(self) -> None:
        """It brightened itself with a filter instead."""
        self.assertIn("--button-primary-hover", _CSS)
        self.assertNotIn("filter:brightness(1.08)", _CSS)

    def test_no_colour_is_written_by_hand_where_a_token_exists(self) -> None:
        for literal in ("rgba(22,22,22,0.62)", "rgba(22,22,22,0.12)", "box-shadow:0 6px 16px"):
            with self.subTest(literal=literal):
                self.assertNotIn(literal, _CSS)
        self.assertIn("var(--overlay)", _CSS)
        self.assertIn("var(--shadow)", _CSS)

    def test_the_page_column_is_one_value(self) -> None:
        self.assertIn("--page-width:1060px", _CSS)
        self.assertNotIn("max-width:1060px", _CSS)
