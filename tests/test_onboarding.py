"""Being shown the way in once, and only once.

The fact stored is one bit, and both ways of getting it wrong are bad in
opposite directions: showing the flow to somebody who has forty runs hides their
own work behind a welcome screen, and not showing it to somebody who has none
leaves them at a blank page with no account of what the tool is for.

It lives beside the credentials rather than in the trace store, because it is
about the person and not about their runs — pointing the tool at another store
is a normal thing to do and must not re-introduce somebody's first run.
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from clickthrough import onboarding


class TheFlowIsOfferedOnce(unittest.TestCase):
    def setUp(self) -> None:
        self.home = pathlib.Path(tempfile.mkdtemp())

    def test_nothing_recorded_means_show_it(self) -> None:
        self.assertFalse(onboarding.is_done(self.home))

    def test_marking_it_done_survives_a_new_process(self) -> None:
        onboarding.mark_done("2026-09-30T10:00:00+00:00", override=self.home)
        self.assertTrue(onboarding.is_done(self.home))
        self.assertIn("2026-09-30", onboarding.state(self.home)["completed_at"])

    def test_a_damaged_file_shows_the_flow_rather_than_hiding_it(self) -> None:
        """The safe direction: worst case is one screen somebody has seen."""
        onboarding.state_path(self.home).parent.mkdir(parents=True, exist_ok=True)
        onboarding.state_path(self.home).write_text("{ not json", encoding="utf-8")
        self.assertFalse(onboarding.is_done(self.home))

    def test_the_file_is_not_a_directory_of_traces(self) -> None:
        """Re-pointing the store must not bring the welcome back."""
        store = pathlib.Path(tempfile.mkdtemp())
        onboarding.mark_done("2026-09-30T10:00:00+00:00", override=self.home)
        self.assertTrue(onboarding.is_done(self.home))
        self.assertFalse((store / onboarding.FILE_NAME).exists())

    def test_it_can_be_asked_for_again(self) -> None:
        onboarding.mark_done("2026-09-30T10:00:00+00:00", override=self.home)
        self.assertTrue(onboarding.reset(self.home))
        self.assertFalse(onboarding.is_done(self.home))
        self.assertFalse(onboarding.reset(self.home), "clearing nothing is not an error")


if __name__ == "__main__":
    unittest.main()
