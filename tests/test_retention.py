"""Retention: the trace is evidence, and evidence has a lifetime. §2.4."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from clickthrough.retention import RetentionPolicy, apply, plan
from clickthrough.schema import Action, ActionKind, Run, Step
from clickthrough.store import TraceStore


def _add_run(store: TraceStore, run_id: str, age_days: int) -> Run:
    stamp = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat(
        timespec="seconds"
    )
    run = Run(
        id=run_id,
        scenario_id="scenario",
        agent_model="m",
        started_at=stamp,
        ended_at=stamp,
        video_ref=f"{run_id}/video/{run_id}.webm",
    )
    run.steps = [
        Step(
            run_id=run_id,
            index=0,
            action=Action(kind=ActionKind.CLICK),
            timestamp=0.0,
            screenshot_png=f"{run_id}/steps/0000.png",
        )
    ]
    store.save_run(run)
    store.save_step_artifact(run_id, 0, "png", b"\x89PNG\r\n\x1a\n")
    store.save_step_artifact(run_id, 0, "screen.txt", "a screen")
    (store.root / run_id / "video").mkdir(parents=True, exist_ok=True)
    (store.root / run_id / "video" / f"{run_id}.webm").write_bytes(b"video")
    return run


class ThePolicyReportsBeforeItDeletes(unittest.TestCase):
    def test_planning_removes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(Path(tmp))
            for i in range(3):
                _add_run(store, f"run-{i:02d}", age_days=90)
            chosen = plan(store, RetentionPolicy(days=30, max_runs=200))
            self.assertEqual(len(chosen.remove_runs), 3)
            self.assertTrue(all(store.run_exists(r) for r in chosen.remove_runs))

    def test_age_removes_only_runs_past_the_cutoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(Path(tmp))
            _add_run(store, "old", age_days=90)
            _add_run(store, "young", age_days=1)
            result = apply(store, RetentionPolicy(days=30, max_runs=200))
            self.assertEqual(result["removed_runs"], ["old"])
            self.assertTrue(store.run_exists("young"))

    def test_count_keeps_the_newest(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(Path(tmp))
            for i, age in enumerate((0, 1, 2, 3)):
                _add_run(store, f"run-{i:02d}", age_days=age)
            result = apply(store, RetentionPolicy(days=30, max_runs=2))
            self.assertEqual(len(result["removed_runs"]), 2)
            remaining = [
                r for r in ("run-00", "run-01", "run-02", "run-03") if store.run_exists(r)
            ]
            self.assertEqual(remaining, ["run-00", "run-01"])


class ApplyingRemovesTheTraceAndItsIndexEntry(unittest.TestCase):
    def test_index_and_history_are_pruned(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(Path(tmp))
            _add_run(store, "run-00", age_days=90)
            _add_run(store, "run-01", age_days=90)
            history_dir = store.root / "history"
            history_dir.mkdir()
            (history_dir / "scenario.json").write_text(
                json.dumps([{"scenario_id": "scenario", "run_ids": ["run-00", "run-01"]}]),
                encoding="utf-8",
            )
            result = apply(store, RetentionPolicy(days=30, max_runs=200))
            self.assertEqual(len(result["removed_runs"]), 2)
            self.assertEqual(store.history(), [])
            self.assertEqual(
                json.loads((history_dir / "scenario.json").read_text(encoding="utf-8")),
                [],
            )


class MediaCanGoWithoutTheTrace(unittest.TestCase):
    def test_screenshots_and_video_are_removed_and_the_pointers_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(Path(tmp))
            _add_run(store, "run-00", age_days=0)
            result = apply(
                store, RetentionPolicy(days=30, max_runs=200, keep_media=False)
            )
            self.assertEqual(result["stripped_media"], ["run-00"])
            run_dir = store.root / "run-00"
            self.assertFalse((run_dir / "steps" / "0000.png").exists())
            self.assertFalse((run_dir / "video" / "run-00.webm").exists())
            self.assertTrue((run_dir / "steps" / "0000.screen.txt").exists())
            run = store.load_run("run-00")
            self.assertIsNone(run.steps[0].screenshot_png)
            self.assertIsNone(run.video_ref)

    def test_media_is_kept_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(Path(tmp))
            _add_run(store, "run-00", age_days=0)
            result = apply(store, RetentionPolicy(days=30, max_runs=200))
            self.assertEqual(result["stripped_media"], [])
            self.assertTrue((store.root / "run-00" / "steps" / "0000.png").exists())


if __name__ == "__main__":
    unittest.main()
