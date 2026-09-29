"""Runs grouped by the application they were pointed at.

A project is derived rather than stored, so the interesting questions are all
about identity: what makes two runs belong together, what keeps two different
applications apart when they share a name, and whether the identifier that
comes out is one the server will accept in a URL. Those are the tests here.

Nothing needs the browser or model extras. This module is pure functions over
the rows the store already returns.
"""

from __future__ import annotations

import unittest

from clickthrough.report.live import _is_simple_name
from clickthrough.report.projects import (
    NO_TARGET,
    find,
    name_for,
    origin,
    project_id,
    projects_index,
    target_key,
    title_for,
)
from clickthrough.schema import Scenario
from clickthrough.target import LaunchError, LaunchSpec


def row(scenario_id: str, *, folder: str | None = None, url: str = "", when: str = "",
        state: str = "recorded") -> dict:
    return {
        "id": scenario_id,
        "folder": folder,
        "target_url": url,
        "sort_when": when or scenario_id,
        "state": state,
        "goal": scenario_id,
    }


class WhatMakesTwoRunsOneProject(unittest.TestCase):
    def test_the_same_folder_in_different_case_is_one_project(self) -> None:
        """A case-insensitive filesystem holds one directory, not two."""
        self.assertEqual(
            target_key(folder=r"C:\Work\App"), target_key(folder=r"c:/work/app")
        )

    def test_an_address_groups_by_site_rather_than_by_page(self) -> None:
        """Two pages of one site belong to one project; two hosts do not."""
        self.assertEqual(
            target_key(folder=None, url="https://buildnexus.diy/buildkits"),
            target_key(folder=None, url="https://buildnexus.diy/community"),
        )
        self.assertNotEqual(
            target_key(folder=None, url="https://buildnexus.diy/"),
            target_key(folder=None, url="https://staging.buildnexus.diy/"),
        )

    def test_www_and_bare_are_the_same_site(self) -> None:
        """`www.` and bare are one application in every case that matters."""
        self.assertEqual(origin("https://www.buildnexus.diy/x"), "https://buildnexus.diy")
        self.assertEqual(origin("https://buildnexus.diy/x"), "https://buildnexus.diy")

    def test_a_folder_run_and_an_address_run_are_different_projects(self) -> None:
        """The one this exists for: a site run was filed under a placeholder folder."""
        self.assertNotEqual(
            target_key(folder="C:/some/placeholder"),
            target_key(folder=None, url="https://buildnexus.diy/"),
        )

    def test_a_run_with_neither_gets_one_project_rather_than_none(self) -> None:
        """The regression harness is a run too, and it must stay visible."""
        self.assertEqual(target_key(folder=None), target_key(folder=None, url=""))
        self.assertEqual(name_for({"folder": None, "target_url": ""}), NO_TARGET)


class TheIdentifierIsUsable(unittest.TestCase):
    def test_it_survives_the_guard_that_refuses_paths_in_a_url(self) -> None:
        """A folder path and an address both contain what that guard forbids."""
        for key, name in (
            (target_key(folder=r"C:\Users\someone\My App"), "My App"),
            (target_key(folder=None, url="https://buildnexus.diy/"), "buildnexus.diy"),
            (target_key(folder=None), NO_TARGET),
        ):
            with self.subTest(name=name):
                pid = project_id(key, name)
                self.assertTrue(_is_simple_name(pid), f"{pid!r} is not usable in a URL")

    def test_two_folders_with_one_basename_get_different_identifiers(self) -> None:
        """Otherwise one application would silently stand in for another."""
        self.assertNotEqual(
            project_id(target_key(folder="C:/one/app"), "app"),
            project_id(target_key(folder="C:/two/app"), "app"),
        )

    def test_the_identifier_is_stable_for_the_same_target(self) -> None:
        """It is recomputed on every request, so it has to not move."""
        key = target_key(folder="C:/one/app")
        self.assertEqual(project_id(key, "app"), project_id(key, "app"))


class Grouping(unittest.TestCase):
    def test_two_goals_against_one_folder_are_one_project(self) -> None:
        found = projects_index(
            [
                row("explore-log-in", folder="C:/app", when="2026-01-02T00:00:00"),
                row("explore-checkout", folder="C:/app", when="2026-01-01T00:00:00"),
            ]
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].run_count, 2)

    def test_projects_are_ordered_by_most_recent_activity(self) -> None:
        found = projects_index(
            [
                row("a", folder="C:/old", when="2026-01-01T00:00:00"),
                row("b", folder="C:/new", when="2026-02-01T00:00:00"),
            ]
        )
        self.assertEqual([p.name for p in found], ["New", "Old"])

    def test_a_running_run_is_counted_and_still_ordered_first(self) -> None:
        found = projects_index(
            [
                row("done", folder="C:/app", when="2026-01-01T00:00:00"),
                row("live", folder="C:/app", when="2026-01-02T00:00:00", state="running"),
            ]
        )
        self.assertEqual(found[0].run_count, 2)
        self.assertEqual(found[0].in_progress, 1)
        self.assertEqual(found[0].newest["id"], "live")

    def test_a_project_is_named_after_its_newest_run(self) -> None:
        """One target reached two ways is described by the most recent way.

        The name is a title and `where` is the path the machine gave it. Both
        are shown, because a heading reading "Placeholder" is not enough to
        find the folder again.
        """
        found = projects_index([row("older", folder="C:/placeholder", when="2026-01-01")])
        self.assertEqual(found[0].name, "Placeholder")
        self.assertEqual(found[0].where, "C:/placeholder")

    def test_find_returns_nothing_for_an_unknown_identifier(self) -> None:
        found = projects_index([row("a", folder="C:/app")])
        self.assertIsNone(find(found, "not-a-project"))
        self.assertEqual(find(found, found[0].id), found[0])


class ATargetIsRecordedAsItWasGiven(unittest.TestCase):
    def test_a_url_target_round_trips_and_carries_no_folder(self) -> None:
        from clickthrough.runapp import scenario_for

        made = scenario_for(goal="find the community page", url="https://buildnexus.diy/")
        self.assertIsNone(made.repo_ref)
        again = Scenario.from_dict(made.to_dict())
        self.assertEqual(again.target_url, "https://buildnexus.diy/")

    def test_a_folder_target_records_the_command_that_started_it(self) -> None:
        from clickthrough.runapp import scenario_for

        made = scenario_for(folder="fixtures/demo_app", goal="x", start="python serve.py")
        self.assertEqual(Scenario.from_dict(made.to_dict()).target_start, "python serve.py")

    def test_a_scenario_written_before_this_change_still_loads(self) -> None:
        """An upgrade must not make yesterday's runs unreadable."""
        old = {"id": "y", "tenant_id": "t", "goal_text": "g", "success_condition": "c"}
        self.assertEqual(Scenario.from_dict(old).target_url, "")


class TheLauncherAcceptsATarget(unittest.TestCase):
    def test_an_address_alone_is_a_complete_target(self) -> None:
        spec = LaunchSpec(url="http://127.0.0.1:9/")
        self.assertIsNone(spec.folder)

    def test_a_command_without_a_folder_is_refused(self) -> None:
        """A command has to run somewhere, and "somewhere" is the folder."""
        with self.assertRaises(LaunchError):
            LaunchSpec(command="npm run dev")

    def test_nothing_at_all_is_refused(self) -> None:
        with self.assertRaises(LaunchError):
            LaunchSpec()


if __name__ == "__main__":
    unittest.main()


class ATargetIsTitledRatherThanRenderedAsAnIdentifier(unittest.TestCase):
    """The project list is read by a person; the names in it are machine names.

    Rendering `buildnexus-design-system` at the top of a page put an identifier
    where a heading goes. These are the shapes a name actually arrives in here.
    """

    def test_separators_and_case_boundaries_become_words(self) -> None:
        for raw, wanted in (
            ("buildnexus-design-system", "Buildnexus Design System"),
            ("my_app", "My App"),
            ("myApp", "My App"),
            ("my--app--v2", "My App V2"),
        ):
            self.assertEqual(title_for(raw), wanted, raw)

    def test_an_initialism_stays_one(self) -> None:
        self.assertEqual(title_for("api-client"), "API Client")
        self.assertEqual(title_for("ui-tests"), "UI Tests")

    def test_a_host_is_one_name_not_words_split_on_dots(self) -> None:
        """`bbc.co.uk` is a name. Splitting it gives "Bbc Co Uk"."""
        self.assertEqual(title_for("buildnexus.diy"), "Buildnexus.diy")
        self.assertEqual(title_for("www.example.co.uk"), "Example.co.uk")

    def test_a_leading_date_is_not_turned_into_three_numbers(self) -> None:
        self.assertEqual(
            title_for("2026-09-25-agentic-ux-tester-design"),
            "2026-09-25 Agentic UX Tester Design",
        )

    def test_a_run_with_no_target_still_reads_as_a_title(self) -> None:
        self.assertEqual(title_for(NO_TARGET), "No target")
        self.assertEqual(title_for(""), "No target")

    def test_the_name_is_a_title_and_the_id_is_unchanged_by_it(self) -> None:
        """A project URL must not move because its heading improved."""
        rows = [row("a", folder="C:/buildnexus-design-system")]
        found = projects_index(rows)
        self.assertEqual(found[0].name, "Buildnexus Design System")
        self.assertEqual(
            found[0].id,
            project_id(target_key(folder="C:/buildnexus-design-system"),
                       "buildnexus-design-system"),
        )

    def test_the_page_shows_the_title_and_the_path_both(self) -> None:
        """A heading alone loses the string somebody would type to find it."""
        found = projects_index([row("a", folder="C:/my-app")])
        self.assertEqual(found[0].name, "My App")
        self.assertEqual(found[0].where, "C:/my-app")
