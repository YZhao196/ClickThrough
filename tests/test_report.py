"""Report data and rendering. Design §8.

The report is where the honesty constraints of §1.2 and §8.1 have to hold
against a reader rather than against a test, so the checks here cover the two
things that would quietly break them: vocabulary that turns agent observations
into claims about people, and cohort arithmetic that blends things which should
not be blended.
"""

from __future__ import annotations

import pathlib
import re
import tempfile
import unittest

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.orchestrator import run_scenario
from clickthrough.pipeline import analyze_scenario, save_snapshot
from clickthrough.report.data import (
    AGENT_CAVEAT,
    FORBIDDEN_UI_WORDS,
    _assert_ui_copy_clean,
    report_data,
)
from clickthrough.report.html import (
    _delta_parts,
    _fmt_delta,
    _module_html,
    render_report,
    render_runs,
)
from clickthrough.reviewer.deterministic import DeterministicReviewer
from clickthrough.runner.simulated import SimulatedBrowser
from clickthrough.store import TraceStore
from clickthrough.vlm.scripted import PROFILES, ScriptedPolicy

RUNS = 4


def _analyse(policy: str = "strong", scenario_id: str = "upgrade_workspace"):
    root = pathlib.Path(tempfile.mkdtemp())
    store = TraceStore(root)
    scenario = scenarios()[scenario_id]
    app = get_app(scenario.app_ref)
    run_scenario(
        store, scenario, app, SimulatedBrowser,
        lambda: ScriptedPolicy(PROFILES[policy]), n_runs=RUNS,
    )
    return store, analyze_scenario(store, scenario, app, DeterministicReviewer())


class TheCohortNamesWhatRan(unittest.TestCase):
    def test_the_report_names_the_model_and_not_only_the_probe(self) -> None:
        """§7. The probe's identity is a fixed string; the model is not.

        A report reading "claude-computer-use on chromium" names no model at
        all — and `report.data`'s own comment says one scenario, one model, one
        substrate, because a reader who cannot see all three cannot tell what
        the numbers are an average over. The model was recorded on the run and
        never reached the page, so a cohort was unidentifiable in the one
        artifact a reader is given.
        """
        store, analysis = _analyse()
        blob = report_data(store, analysis)
        version = blob["scenario"]["agent_version"]
        self.assertTrue(version, "the blob carries no model version")
        self.assertIn(version, render_report(blob))


class ReportsThatReproduce(unittest.TestCase):
    def test_the_screen_visits_are_ordered(self) -> None:
        """The contract the fix establishes, and the reason for it.

        `visit_counts` was filled by iterating a *set* of screen names, and
        Python randomises string hashing per process — so the report's embedded
        JSON carried the same counts in a different key order every time it was
        generated. Two runs of `demo` from fresh stores produced files that
        differed byte for byte while saying exactly the same thing, which makes
        a committed artifact impossible to check against a fresh generation and
        turns every regeneration into a diff that means nothing.

        A same-process test cannot see the original fault: within one process
        the order is stable. This holds the contract instead, and the
        end-to-end evidence is two `demo --runs <fresh>` runs producing
        byte-identical reports.
        """
        _, analysis = _analyse()
        visits = analysis.consensus.visit_counts
        self.assertEqual(list(visits), sorted(visits), "the visits are not ordered")

    def test_analysing_the_same_runs_twice_gives_the_same_order(self) -> None:
        store, analysis = _analyse()
        again = analyze_scenario(
            store, analysis.scenario, analysis.app, DeterministicReviewer()
        )
        self.assertEqual(
            list(again.consensus.visit_counts),
            list(analysis.consensus.visit_counts),
        )


class TheLiveViewsScript(unittest.TestCase):
    def test_the_poll_only_calls_what_the_fallback_defines(self) -> None:
        """The live view has one silent failure mode, and this closes it.

        `_LIVE_JS_POLL` runs on a timer and its errors are swallowed on purpose
        — a transient read must not tear the view down — so a call to a
        function that does not exist freezes the live view with nothing logged
        in either console. The fallback block is emitted first and defines the
        helpers; this is what keeps the two in step.

        The helpers were also exercised in a browser rather than only counted:
        each is called on a real node, on a `<pre>`, and on `null`, and all
        three return without throwing. `null` matters — the screenshot element
        is absent whenever a step has only text.
        """
        from clickthrough.report.html import _LIVE_JS_FALLBACK, _LIVE_JS_POLL

        for helper in ("ctRestart", "ctLoadScreenText"):
            if helper in _LIVE_JS_POLL:
                self.assertIn(
                    f"function {helper}",
                    _LIVE_JS_FALLBACK,
                    f"the poll calls {helper}() and the fallback does not define it",
                )

    def test_the_fallback_is_emitted_before_the_poll(self) -> None:
        """Order is the whole mechanism: a definition after its use is no use."""
        import re

        source = pathlib.Path(
            "clickthrough/report/html.py"
        ).read_text(encoding="utf-8")
        emitted = re.findall(r"script \+= f\"<script>\{_LIVE_JS_(\w+)\}", source)
        self.assertTrue(emitted, "no live script is emitted anywhere")
        for i, name in enumerate(emitted):
            if name == "POLL":
                self.assertIn(
                    "FALLBACK", emitted[:i], "the poll is emitted before the fallback"
                )


class ForbiddenVocabulary(unittest.TestCase):
    def test_a_user_claim_in_authored_copy_is_caught(self):
        with self.assertRaises(AssertionError) as ctx:
            _assert_ui_copy_clean(
                {"caveat": AGENT_CAVEAT, "modules": [{"description": "how users behave"}],
                 "findings": []}
            )
        self.assertIn("user", str(ctx.exception))

    def test_a_user_claim_inside_a_finding_summary_is_caught(self):
        with self.assertRaises(AssertionError):
            _assert_ui_copy_clean(
                {
                    "caveat": AGENT_CAVEAT,
                    "modules": [],
                    "findings": [
                        {"summary": "a user clicked here", "kind_label": "k", "judgments": []}
                    ],
                }
            )

    def test_a_user_claim_inside_judgment_reasoning_is_caught(self):
        with self.assertRaises(AssertionError):
            _assert_ui_copy_clean(
                {
                    "caveat": AGENT_CAVEAT,
                    "modules": [],
                    "findings": [
                        {
                            "summary": "ok",
                            "kind_label": "k",
                            "judgments": [{"reasoning": "the user could not find it"}],
                        }
                    ],
                }
            )

    def test_clean_copy_passes(self):
        _assert_ui_copy_clean({"caveat": AGENT_CAVEAT, "modules": [], "findings": []})

    def test_the_rendered_report_contains_no_forbidden_word(self):
        store, analysis = _analyse()
        html = render_report(report_data(store, analysis))
        body = re.sub(r"<script.*?</script>", "", html, flags=re.S)
        # Stylesheets drop out before the visible text is extracted: a CSS
        # property name is not copy, and `user-select` would otherwise read as
        # one. The guard in `html.py` scans `content:` declarations in their
        # place, which is the only way a stylesheet can put words on a screen.
        body = re.sub(r"<style.*?</style>", "", body, flags=re.S)
        text = re.sub(r"<[^>]+>", " ", body).lower()
        for word in FORBIDDEN_UI_WORDS:
            self.assertNotIn(
                word, re.findall(r"[a-z]+", text),
                f"the rendered report contains {word!r}",
            )

    def test_a_stylesheet_cannot_smuggle_a_forbidden_word_into_the_page(self):
        # Exempting stylesheets is only safe because the guard reads what CSS can
        # actually render. This is the claim that makes the exemption safe: a
        # property name passes, and generated text does not.
        from clickthrough.report.html import _assert_no_forbidden_words

        _assert_no_forbidden_words("<style>body{user-select:none}</style>")
        _assert_no_forbidden_words("<style>p::after{content:'Overview'}</style>")
        with self.assertRaises(AssertionError):
            _assert_no_forbidden_words("<style>p::after{content:'the user'}</style>")
        with self.assertRaises(AssertionError):
            _assert_no_forbidden_words(
                "<style>p{color:red}</style><style>q::before{content:'a user'}</style>"
            )

    def test_the_quoted_text_exemption_is_not_a_general_escape_hatch(self):
        # `data-quoted` marks text quoted back from the store — a goal, an
        # application folder — which the guard has always exempted. It must not
        # become a way to hide copy this module authored, so the marker only
        # covers the element it is on.
        from clickthrough.report.html import _assert_no_forbidden_words

        _assert_no_forbidden_words("<p><span data-quoted>C:\\Users\\me</span></p>")
        with self.assertRaises(AssertionError):
            _assert_no_forbidden_words("<p>the user could not find it</p>")
        with self.assertRaises(AssertionError):
            # Marked, but the authored sentence around it is still scanned.
            _assert_no_forbidden_words(
                "<p>the user could not find it <span data-quoted>C:\\Users\\me</span></p>"
            )
        with self.assertRaises(AssertionError):
            # A marker on a container does not cover its children's own markup.
            _assert_no_forbidden_words(
                "<div data-quoted><p>the user could not find it</p></div>"
            )

    def test_the_caveat_is_present_and_states_the_limit(self):
        store, analysis = _analyse()
        blob = report_data(store, analysis)
        self.assertIn("agents, not people", blob["caveat"])
        self.assertIn(AGENT_CAVEAT, render_report(blob))


class ModulesAreHonest(unittest.TestCase):
    def test_every_module_carries_a_denominator_and_a_provenance(self):
        store, analysis = _analyse()
        blob = report_data(store, analysis)
        self.assertTrue(blob["modules"])
        for module in blob["modules"]:
            self.assertIn(module["provenance"], ("deterministic", "reviewer", "judge"))
            self.assertIsNotNone(module["denominator"])
            self.assertTrue(module["description"])

    def test_the_headline_module_carries_a_per_screen_breakdown(self):
        store, analysis = _analyse()
        blob = report_data(store, analysis)
        headline = next(
            m for m in blob["modules"] if m["key"] == "comprehension_failure_rate"
        )
        self.assertTrue(headline["per_screen"])
        for screen, data in headline["per_screen"].items():
            self.assertIn("runs_failing", data)
            self.assertIn("runs_visiting", data)


class DeltaRendering(unittest.TestCase):
    def test_a_zero_delta_gets_no_marker_and_no_number(self):
        arrow, word = _delta_parts(0.0)
        self.assertEqual(arrow, "")
        self.assertIn("unchanged", word)

    def test_a_rise_and_a_fall_are_marked(self):
        self.assertEqual(_delta_parts(1.0)[0], "▲")
        self.assertEqual(_delta_parts(-1.0)[0], "▼")

    def test_percentage_deltas_are_in_percentage_points(self):
        # Percentage points, not percent: a rate moving from 50% to 75% has
        # moved 25pp, and calling that "+25%" invites reading it as a 50%
        # relative increase.
        self.assertEqual(_fmt_delta(0.25, "percent"), "+25pp")
        self.assertEqual(_fmt_delta(-1.5, "percent"), "-150pp")

    def test_a_zero_delta_module_does_not_print_a_number(self):
        html = _module_html(
            {
                "key": "k", "label": "L", "value": 1.0, "format": "percent",
                "delta": 0.0, "history": [1.0, 1.0], "provenance": "deterministic",
                "denominator": 8, "also": [], "description": "", "per_screen": None,
            }
        )
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
        self.assertNotIn("+0", text)
        self.assertIn("unchanged", text)

    def test_a_non_zero_delta_prints_its_value(self):
        html = _module_html(
            {
                "key": "k", "label": "L", "value": 1.0, "format": "percent",
                "delta": 0.25, "history": [0.5, 1.0], "provenance": "deterministic",
                "denominator": 8, "also": [], "description": "", "per_screen": None,
            }
        )
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
        self.assertIn("+25pp", text)
        self.assertIn("vs previous run", text)

    def test_no_previous_run_is_stated_rather_than_faked(self):
        html = _module_html(
            {
                "key": "k", "label": "L", "value": 1.0, "format": "number",
                "delta": None, "history": [1.0], "provenance": "deterministic",
                "denominator": 8, "also": [], "description": "", "per_screen": None,
            }
        )
        self.assertIn("no previous run to compare", html)


class CohortsAreNotBlended(unittest.TestCase):
    def test_two_models_produce_two_cohorts_not_one(self):
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root)
        scenario = scenarios()["upgrade_workspace"]
        app = get_app(scenario.app_ref)
        for policy in ("strong", "weak"):
            run_scenario(
                store, scenario, app, SimulatedBrowser,
                lambda p=policy: ScriptedPolicy(PROFILES[p]), n_runs=RUNS,
            )
        strong = analyze_scenario(store, scenario, app, DeterministicReviewer(),
                                  agent_model="scripted-strong")
        weak = analyze_scenario(store, scenario, app, DeterministicReviewer(),
                                agent_model="scripted-weak")
        self.assertEqual(strong.n_runs, RUNS)
        self.assertEqual(weak.n_runs, RUNS)
        self.assertNotEqual(strong.agent_model, weak.agent_model)
        # The whole point: the two cohorts disagree, which a blend would hide.
        self.assertNotEqual(
            strong.stats["task_success_rate"]["value"],
            weak.stats["task_success_rate"]["value"],
        )

    def test_the_default_cohort_is_the_most_recent_model(self):
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root)
        scenario = scenarios()["turn_off_email"]
        app = get_app(scenario.app_ref)
        for policy in ("strong", "weak"):
            run_scenario(
                store, scenario, app, SimulatedBrowser,
                lambda p=policy: ScriptedPolicy(PROFILES[p]), n_runs=RUNS,
            )
        analysis = analyze_scenario(store, scenario, app, DeterministicReviewer())
        self.assertEqual(analysis.agent_model, "scripted-weak")

    def test_a_delta_only_compares_against_the_same_model(self):
        root = pathlib.Path(tempfile.mkdtemp())
        store = TraceStore(root)
        scenario = scenarios()["upgrade_workspace"]
        app = get_app(scenario.app_ref)
        for policy in ("strong", "weak"):
            run_scenario(
                store, scenario, app, SimulatedBrowser,
                lambda p=policy: ScriptedPolicy(PROFILES[p]), n_runs=RUNS,
            )
        for policy in ("strong", "weak"):
            model = f"scripted-{policy}"
            analysis = analyze_scenario(store, scenario, app, DeterministicReviewer(),
                                        agent_model=model)
            save_snapshot(store, analysis)
        weak = analyze_scenario(store, scenario, app, DeterministicReviewer(),
                                agent_model="scripted-weak")
        blob = report_data(store, weak)
        for module in blob["modules"]:
            # Its own batch is excluded, and no other weak batch exists, so there
            # is nothing to compare against. Comparing against the strong cohort
            # would report a change in the interface that was really a change in
            # who was looking at it.
            self.assertIsNone(
                module["delta"],
                f"{module['label']} compared across cohorts",
            )


class ReportRenders(unittest.TestCase):
    def test_the_report_is_self_contained(self):
        store, analysis = _analyse()
        html = render_report(report_data(store, analysis))
        self.assertNotIn("<script src=", html)
        self.assertNotIn("<link rel=\"stylesheet\"", html)
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))

    def test_the_report_includes_the_required_sections(self):
        store, analysis = _analyse("strong", "invite_and_upgrade")
        html = render_report(report_data(store, analysis))
        for phrase in (
            "Statistics",
            "Ranked findings",
            "Annotated playback",
            "Recurrence swimlane",
            "Routes",
        ):
            self.assertIn(phrase, html, f"the report is missing {phrase!r}")

    def test_the_report_distinguishes_observed_from_inferred(self):
        """§3.2 and §5: the determinism seam, made visible. §8.3."""
        store, analysis = _analyse("strong", "invite_and_upgrade")
        html = render_report(report_data(store, analysis))
        lower = html.lower()
        self.assertIn("observed", lower)
        self.assertIn("inferred", lower)
        self.assertIn("taking this on trust", lower)

    def test_the_player_describes_the_model_not_a_person(self):
        """§8.3: the most shareable surface, so the constraint is in the copy."""
        store, analysis = _analyse("strong", "invite_and_upgrade")
        html = render_report(report_data(store, analysis))
        self.assertIn("what the model did", html.lower())

    def test_an_empty_cohort_renders_without_crashing(self):
        store = TraceStore(pathlib.Path(tempfile.mkdtemp()))
        scenario = scenarios()["upgrade_workspace"]
        analysis = analyze_scenario(store, scenario, get_app(scenario.app_ref),
                                    DeterministicReviewer())
        html = render_report(report_data(store, analysis))
        self.assertIn("<!DOCTYPE html", html)


class TheRunsPageOffersTheLiveViewOnlyWhenThereIsOne(unittest.TestCase):
    """§2.4: the workspace links to a run being written, and is otherwise quiet."""

    def test_a_run_in_progress_adds_a_banner(self):
        html = render_runs([], watching=1)
        self.assertIn('href="/watch"', html)
        self.assertIn("Happening now", html)

    def test_nothing_in_progress_shows_no_banner(self):
        self.assertEqual(render_runs([]), render_runs([], watching=0))
        self.assertNotIn("Happening now", render_runs([]))

    def test_an_empty_workspace_says_what_a_run_is(self):
        self.assertIn("No runs yet", render_runs([]))

    def test_a_row_shows_the_goal_the_folder_and_what_came_back(self):
        row = {
            "id": "explore-log-in",
            "url": "/run/explore-log-in",
            "goal": "log in",
            "folder": "C:/apps/myapp",
            "when": "2026-09-29T10:00:00+00:00",
            "agents": 3,
            "finished": 2,
            "in_progress": 1,
            "outcomes": [{"outcome": "goal_reached", "label": "reached the goal", "count": 2}],
            "findings": 1,
            "reviewed": True,
            "state": "running",
        }
        html = render_runs([row], watching=1)
        self.assertIn("log in", html)
        self.assertIn("C:/apps/myapp", html)
        self.assertIn("3 agent(s) · 2 finished", html)
        self.assertIn("2 reached the goal", html)
        self.assertIn("1 finding(s)", html)
        self.assertIn('href="/run/explore-log-in"', html)


if __name__ == "__main__":
    unittest.main()


class TheReportStaysOneFile(unittest.TestCase):
    """§8: one self-contained artifact, with nothing fetched.

    The served application uses the design system's typefaces; the exported
    report drops them and falls back to the system stack, because a report
    somebody opens from disk must not reach for a path that is not there.
    """

    def test_it_references_no_typeface_and_no_remote_asset(self):
        store, analysis = _analyse()
        html = render_report(report_data(store, analysis))
        self.assertNotIn("@font-face", html)
        self.assertNotIn(".woff2", html)
        self.assertNotIn("/fonts/", html)
        self.assertNotIn("http://", html.split("<body", 1)[0].replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html.split("<body", 1)[0])

    def test_it_still_carries_the_design_tokens(self):
        # Dropping the typefaces must not mean dropping the design system.
        store, analysis = _analyse()
        html = render_report(report_data(store, analysis))
        self.assertIn("--background-brand", html)
        self.assertIn("var(--text-primary)", html)
