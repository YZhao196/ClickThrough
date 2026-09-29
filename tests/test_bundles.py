"""Grouping runs by hand, within one application.

A project is derived: it is whatever a run was pointed at, and nothing has to be
created or named. That is the right default and the wrong only option — "before
the redesign" and "after" are the same target and the same goal, and no field in
a trace tells them apart. The difference is a judgement about which runs belong
together, so it is the one thing here that is stored rather than computed.

These tests hold the two properties that make it safe to store: a bundle's id is
stable, so re-submitting a name edits rather than duplicates; and a bundle whose
runs have left the store says so rather than quietly becoming a shorter list.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough.report.app import bundle_id_for, bundle_view, bundles_for, create_bundle
from clickthrough.report.projects import target_key
from clickthrough.schema import Bundle
from clickthrough.store import TraceStore


def _store() -> TraceStore:
    return TraceStore(pathlib.Path(tempfile.mkdtemp()))


def _row(run_id: str, goal: str = "do a thing") -> dict:
    return {
        "id": run_id,
        "goal": goal,
        "url": f"/run/{run_id}",
        "folder": "C:/app",
        "state": "recorded",
        "preview_ref": "",
        "live_run_id": "",
        "sort_when": "2026-01-01T00:00:00+00:00",
        "when": "2026-01-01T00:00:00+00:00",
    }


class ABundleSurvivesTheRoundTrip(unittest.TestCase):
    def test_a_saved_bundle_reads_back_whole(self) -> None:
        store = _store()
        store.save_bundle(
            Bundle(
                id="b1",
                name="After the redesign",
                project_key="folder:c:/app",
                run_ids=["r1", "r2", "r3"],
                created_at="2026-09-30T10:00:00+00:00",
            )
        )
        back = store.load_bundles()
        self.assertEqual(len(back), 1)
        self.assertEqual(back[0].run_ids, ["r1", "r2", "r3"], "the order was lost")

    def test_saving_the_same_id_replaces_rather_than_duplicates(self) -> None:
        store = _store()
        for name in ("After", "After the redesign"):
            store.save_bundle(
                Bundle(id="b1", name=name, project_key="k", run_ids=["r1"])
            )
        back = store.load_bundles()
        self.assertEqual(len(back), 1)
        self.assertEqual(back[0].name, "After the redesign")

    def test_a_store_with_no_bundles_is_empty_and_not_an_error(self) -> None:
        self.assertEqual(_store().load_bundles(), [])

    def test_a_damaged_file_does_not_stop_the_tool_from_opening(self) -> None:
        """The bundles are a convenience. The traces are the work."""
        store = _store()
        store.bundles_path().write_text("{ not json", encoding="utf-8")
        self.assertEqual(store.load_bundles(), [])

    def test_deleting_reports_whether_it_found_one(self) -> None:
        store = _store()
        store.save_bundle(Bundle(id="b1", name="A", project_key="k"))
        self.assertTrue(store.delete_bundle("b1"))
        self.assertFalse(store.delete_bundle("b1"))
        self.assertEqual(store.load_bundles(), [])


class ABundleIsNamedOnce(unittest.TestCase):
    """Re-submitting a name is an edit, not a second bundle with the same name."""

    def test_the_same_name_on_the_same_application_is_one_id(self) -> None:
        first = bundle_id_for("folder:c:/app", "After the redesign")
        again = bundle_id_for("folder:c:/app", "After the redesign")
        self.assertEqual(first, again)

    def test_the_same_name_on_another_application_is_a_different_id(self) -> None:
        self.assertNotEqual(
            bundle_id_for("folder:c:/app", "After"),
            bundle_id_for("folder:c:/other", "After"),
        )

    def test_the_id_is_a_legal_url_segment(self) -> None:
        from clickthrough.report.live import _is_simple_name

        self.assertTrue(_is_simple_name(bundle_id_for("folder:c:/app", "Before/after")))

    def test_creating_one_stores_it_against_its_application(self) -> None:
        store = _store()
        made = create_bundle(
            store, name="After", project_key="folder:c:/app", run_ids=["r1"]
        )
        self.assertEqual(bundles_for(store, "folder:c:/app"), [made])
        self.assertEqual(bundles_for(store, "folder:c:/other"), [])


class ABundleSaysWhatItIsMissing(unittest.TestCase):
    def test_a_run_that_left_the_store_is_reported_not_dropped(self) -> None:
        """A bundle is a comparison. Losing a run silently makes a different one."""
        bundle = Bundle(id="b", name="After", project_key="k", run_ids=["r1", "gone"])
        view = bundle_view(_store(), bundle, rows=[_row("r1")])
        self.assertEqual([r["id"] for r in view["runs"]], ["r1"])
        self.assertEqual(view["missing"], ["gone"])

    def test_the_chosen_order_is_the_read_back_order(self) -> None:
        bundle = Bundle(id="b", name="After", project_key="k", run_ids=["r3", "r1", "r2"])
        rows = [_row("r1"), _row("r2"), _row("r3")]
        view = bundle_view(_store(), bundle, rows=rows)
        self.assertEqual([r["id"] for r in view["runs"]], ["r3", "r1", "r2"])

    def test_a_bundle_is_scoped_to_the_application_it_was_made_on(self) -> None:
        store = _store()
        key = target_key(folder="C:/app")
        create_bundle(store, name="Mine", project_key=key, run_ids=["r1"])
        create_bundle(store, name="Theirs", project_key="folder:c:/other", run_ids=["r2"])
        self.assertEqual([b.name for b in bundles_for(store, key)], ["Mine"])


if __name__ == "__main__":
    unittest.main()
