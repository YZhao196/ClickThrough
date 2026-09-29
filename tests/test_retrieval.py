"""Repository retrieval: the reviewer's first input. Design §4.2, §4.5, §15 q4.

Two claims are worth testing and they are different:

1. **The mechanism works** — a traversed screen resolves to the files that
   implement it, a control resolves to a line, and the citation resolves back.
   That is the fixture repository's job.
2. **The guards hold** — a citation that does not exist is refused rather than
   published, and a path cannot escape the checkout. §4.5 says a hallucinated
   route corrupts the unnecessary-click metric; §15 q4's read-only scope is the
   one part of that open question which cannot be deferred, because a retriever
   that can be walked out of is a file-read primitive.

Nothing here asserts anything about a real customer repository. See the
fixture's README for why that distinction is the point.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from clickthrough.apps.defect_suite import get_app, scenarios
from clickthrough.pipeline import analyze_scenario
from clickthrough.retrieval import RepoConfig, RepoSource
from clickthrough.reviewer.base import (
    HallucinatedReference,
    ReviewResult,
    verify_citations,
)
from clickthrough.reviewer.deterministic import DeterministicReviewer
from clickthrough.store import TraceStore

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
CONFIG = FIXTURES / "retrieval.json"
MONOREPO_CONFIG = FIXTURES / "retrieval_monorepo.json"
REPO_REF = "github.com/northwind/app"


def load_source() -> RepoSource:
    return RepoSource(RepoConfig.load(CONFIG))


def load_monorepo() -> RepoSource:
    return RepoSource(RepoConfig.load(MONOREPO_CONFIG))


class TestConfiguration(unittest.TestCase):
    def test_the_fixture_config_loads_and_resolves_its_root(self) -> None:
        config = RepoConfig.load(CONFIG)
        self.assertEqual(config.repo_ref, REPO_REF)
        self.assertEqual(config.root, (FIXTURES / "northwind_repo").resolve())
        self.assertTrue(config.root.is_dir())

    def test_no_configuration_means_no_retrieval(self) -> None:
        # A checkout with nothing configured behaves exactly as it did before
        # the seam existed: the model payload is what the reviewer gets.
        previous = os.environ.pop("CLICKTHROUGH_REPO_CONFIG", None)
        try:
            self.assertIsNone(RepoSource.from_env(REPO_REF))
            self.assertIsNone(RepoSource.from_env(None))
        finally:
            if previous is not None:
                os.environ["CLICKTHROUGH_REPO_CONFIG"] = previous

    def test_from_env_ignores_a_checkout_for_a_different_repository(self) -> None:
        os.environ["CLICKTHROUGH_REPO_CONFIG"] = str(CONFIG)
        try:
            self.assertIsNotNone(RepoSource.from_env(REPO_REF))
            self.assertIsNone(RepoSource.from_env("github.com/someone/else"))
        finally:
            os.environ.pop("CLICKTHROUGH_REPO_CONFIG", None)

    def test_a_configured_checkout_serves_a_scenario_that_names_no_repository(
        self,
    ) -> None:
        # Retrieval is per tenant and a tenant has one repository. A scenario
        # that is silent about which repository it targets is served by the one
        # that is configured; one that names a different repository is not.
        os.environ["CLICKTHROUGH_REPO_CONFIG"] = str(CONFIG)
        try:
            self.assertIsNotNone(RepoSource.from_env(None))
        finally:
            os.environ.pop("CLICKTHROUGH_REPO_CONFIG", None)


class TestRetrievalFromTheFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.source = load_source()
        self.app = get_app("invite_upgrade")

    def test_the_traversed_screen_resolves_to_the_file_that_implements_it(self) -> None:
        screen = self.app.screen("team")
        self.assertEqual(self.source.files_for(self.app, screen), ["web/routes/team.tsx"])

    def test_a_control_resolves_to_a_line_and_the_citation_resolves_back(self) -> None:
        screen = self.app.screen("team")
        citation = self.source.citation(self.app, screen, "t.invite")
        self.assertIsNotNone(citation)
        self.assertTrue(citation.startswith("web/routes/team.tsx:"))
        self.assertTrue(self.source.resolve(citation))

    def test_the_line_it_cites_is_the_line_that_declares_the_control(self) -> None:
        screen = self.app.screen("team")
        excerpt = self.source.locate(self.app, screen, "t.invite")
        assert excerpt is not None
        self.assertIn('data-ref="t.invite"', excerpt.text)

    def test_a_control_that_is_not_in_the_mapped_file_yields_no_citation(self) -> None:
        # The caller falls back to the model reference rather than inventing a
        # location, which is what keeps the two citation kinds distinguishable.
        screen = self.app.screen("team")
        self.assertIsNone(self.source.citation(self.app, screen, "not.a.real.control"))

    def test_retrieval_returns_the_relevant_files_not_the_repository(self) -> None:
        payload = self.source.payload(self.app, {"team", "billing"})
        paths = {f["path"] for files in payload["screens"].values() for f in files["files"]}
        self.assertEqual(paths, {"web/routes/team.tsx", "web/routes/billing.tsx"})
        self.assertEqual(payload["repo"]["files_retrieved"], 2)
        self.assertLess(payload["repo"]["bytes_retrieved"], payload["repo"]["bounds"]["total_bytes"])

    def test_the_payload_never_contains_a_file_outside_the_traversed_screens(self) -> None:
        payload = self.source.payload(self.app, {"team"})
        blob = str(payload)
        for unrelated in ("web/routes/reset.tsx", "web/routes/pricing.tsx"):
            self.assertNotIn(unrelated, blob)


class TestGuards(unittest.TestCase):
    def setUp(self) -> None:
        self.source = load_source()

    def test_a_citation_to_a_file_that_does_not_exist_is_refused(self) -> None:
        self.assertFalse(self.source.resolve("web/routes/imaginary.tsx:3"))

    def test_a_citation_beyond_the_end_of_a_real_file_is_refused(self) -> None:
        self.assertTrue(self.source.resolve("web/routes/team.tsx:1"))
        self.assertFalse(self.source.resolve("web/routes/team.tsx:99999"))

    def test_a_path_that_escapes_the_checkout_is_refused(self) -> None:
        for escape in (
            "../secrets.py:1",
            "web/../../secrets.py:1",
            "/etc/passwd:1",
            "C:/Windows/win.ini:1",
        ):
            with self.subTest(escape=escape):
                self.assertFalse(self.source.resolve(escape))
                self.assertIsNone(self.source._safe_path(escape))

    def test_a_citation_without_a_line_is_refused(self) -> None:
        self.assertFalse(self.source.resolve("web/routes/team.tsx"))
        self.assertFalse(self.source.resolve("web/routes/team.tsx:notanumber"))

    def test_a_reviewer_citing_a_source_line_that_is_not_there_is_a_hard_failure(self) -> None:
        # §4.5: an invented route corrupts the unnecessary-click metric, so an
        # unresolvable citation is refused before the result is accepted.
        app = get_app("invite_upgrade")
        result = ReviewResult(run_id="r", citations=["web/routes/team.tsx:99999"])
        with self.assertRaises(HallucinatedReference):
            verify_citations(app, result, repo=self.source)

    def test_a_source_citation_with_no_checkout_behind_it_is_refused(self) -> None:
        # The same string resolves with a repository and not without one. A
        # report must not be able to cite source it never read.
        app = get_app("invite_upgrade")
        result = ReviewResult(run_id="r", citations=["web/routes/team.tsx:10"])
        with self.assertRaises(HallucinatedReference):
            verify_citations(app, result, repo=None)

    def test_model_references_still_verify_without_a_repository(self) -> None:
        app = get_app("invite_upgrade")
        result = ReviewResult(run_id="r", citations=["team", "team:t.invite"])
        verify_citations(app, result, repo=None)


class TestMonorepoAndScope(unittest.TestCase):
    """§15 q4, the mechanical half: a subpath scopes reads, and the scope is
    enforced on read, so a route map cannot be used to read out of scope."""

    def setUp(self) -> None:
        self.source = load_monorepo()
        self.app = get_app("invite_upgrade")

    def test_the_subpath_is_the_read_root_not_the_checkout(self) -> None:
        self.assertEqual(self.source.root, (FIXTURES / "northwind_repo").resolve())
        self.assertEqual(self.source.base, self.source.root / "apps" / "northwind")

    def test_config_paths_are_relative_to_the_subpath_and_resolve(self) -> None:
        screen = self.app.screen("team")
        self.assertEqual(self.source.files_for(self.app, screen), ["web/routes/team.tsx"])
        excerpt = self.source.locate(self.app, screen, "t.invite")
        assert excerpt is not None
        self.assertEqual(excerpt.path, "web/routes/team.tsx")
        self.assertIn('data-ref="t.invite"', excerpt.text)
        self.assertTrue(self.source.resolve(excerpt.citation))

    def test_a_path_inside_the_checkout_but_outside_the_subpath_is_refused(self) -> None:
        # This exact relative path is readable through the flat config, which
        # is the point: containment is the app root, not the checkout, so the
        # monorepo config cannot be walked sideways into a sibling app.
        self.assertIsNone(self.source._safe_path("../../web/routes/team.tsx"))
        self.assertIsNone(self.source._safe_path("web/routes/../../../../README.md"))
        self.assertFalse(self.source.resolve("../../web/routes/team.tsx:1"))

    def test_a_route_map_entry_outside_the_app_root_reads_nothing(self) -> None:
        # The scope is enforced on read, not on the map: the file exists in the
        # checkout, the map names it, and it is still not returned.
        screen = self.app.screen("billing")
        self.assertEqual(self.source.files_for(self.app, screen), [])
        self.assertIn("rejected_path", {n["kind"] for n in self.source.notes})

    def test_an_excluded_file_is_reported_not_silently_dropped(self) -> None:
        screen = self.app.screen("invite")
        self.assertEqual(self.source.files_for(self.app, screen), ["web/routes/team.tsx"])
        payload = self.source.payload(self.app, {"invite"})
        self.assertEqual(
            payload["screens"]["invite"]["excluded_files"], ["web/routes/billing.tsx"]
        )
        self.assertIn("out_of_scope", {n["kind"] for n in payload["repo"]["notes"]})

    def test_a_missing_file_is_reported_not_a_silent_empty(self) -> None:
        payload = self.source.payload(self.app, {"billing"})
        entry = payload["screens"]["billing"]
        self.assertEqual(entry["files"], [])
        self.assertEqual(entry["missing_files"], ["web/routes/gone.tsx"])
        self.assertIn("missing_file", {n["kind"] for n in payload["repo"]["notes"]})

    def test_the_scope_travels_with_the_payload(self) -> None:
        scope = self.source.payload(self.app, {"team"})["repo"]["scope"]
        self.assertEqual(scope["subpath"], "apps/northwind")
        self.assertEqual(scope["include"], ["web/routes/*"])
        self.assertEqual(scope["exclude"], ["web/routes/billing.tsx"])

    def test_the_default_configuration_reports_nothing_and_adds_nothing(self) -> None:
        # With no new fields configured the access model is inert: the same
        # files, no scope, and nothing to report.
        flat = load_source()
        self.assertEqual(flat.base, flat.root)
        self.assertEqual(flat.notes, [])
        payload = flat.payload(self.app, {"team"})
        self.assertNotIn("scope", payload["repo"])
        self.assertNotIn("notes", payload["repo"])
        self.assertEqual(set(payload["screens"]["team"]), {"route", "files"})

    def test_from_dict_reads_the_new_fields(self) -> None:
        config = RepoConfig.from_dict(
            {
                "repo_ref": "r",
                "subpath": "/apps/web/",
                "include": ["src/*"],
                "exclude": ["src/generated/*"],
                "route_files": {"a|/x": ["src/a.ts"]},
            },
            root=FIXTURES / "northwind_repo",
        )
        self.assertEqual(config.subpath, "apps/web")
        self.assertEqual(config.include, ("src/*",))
        self.assertEqual(config.exclude, ("src/generated/*",))


class TestFindingsCiteSourceWhenThereIsSource(unittest.TestCase):
    """End to end: the code reference on a finding becomes a real location."""

    @classmethod
    def setUpClass(cls) -> None:
        from clickthrough.orchestrator import run_scenario
        from clickthrough.runner.simulated import SimulatedBrowser
        from clickthrough.vlm.scripted import PROFILES, ScriptedPolicy

        cls.tmp = tempfile.mkdtemp()
        cls.store = TraceStore(Path(cls.tmp) / "runs")
        cls.scenario = scenarios()["turn_off_email"]
        cls.app = get_app(cls.scenario.app_ref)
        run_scenario(
            cls.store,
            cls.scenario,
            cls.app,
            SimulatedBrowser,
            lambda: ScriptedPolicy(PROFILES["strong"]),
            n_runs=2,
        )

    def _finding(self, repo):
        analysis = analyze_scenario(
            self.store, self.scenario, self.app, DeterministicReviewer(), repo=repo
        )
        return next(f for f in analysis.findings if f.evidence.get("node_ref"))

    def test_without_a_repository_the_reference_names_the_fixture_model(self) -> None:
        finding = self._finding(repo=None)
        self.assertEqual(finding.code_ref, "home:f.settings")

    def test_with_a_repository_the_reference_names_a_real_line(self) -> None:
        source = load_source()
        finding = self._finding(repo=source)
        self.assertTrue(
            finding.code_ref.startswith("web/routes/account.tsx:"),
            finding.code_ref,
        )
        self.assertTrue(source.resolve(finding.code_ref))

    def test_the_reference_resolves_back_to_the_control_that_was_buried(self) -> None:
        source = load_source()
        finding = self._finding(repo=source)
        path, _, line = finding.code_ref.rpartition(":")
        text = (source.root / path).read_text(encoding="utf-8").splitlines()
        self.assertIn('data-ref="f.settings"', text[int(line) - 1])

    def test_the_evidence_survives_the_change(self) -> None:
        # Facts are still facts: the node, the position, and the viewport are
        # unchanged by where the source happens to live.
        source = load_source()
        finding = self._finding(repo=source)
        self.assertEqual(finding.evidence["node_ref"], "f.settings")
        self.assertEqual(finding.evidence["node_y"], 1310)
        self.assertEqual(finding.evidence["viewport"], 800)


if __name__ == "__main__":
    unittest.main()
