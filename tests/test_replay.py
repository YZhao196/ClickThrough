"""The replay bundle, its download route, and the optional GIF."""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from clickthrough.replay import ReplayUnavailable, _read_ref, build_gif, build_zip
from clickthrough.report.html import _replay_actions
from clickthrough.report.server import make_server
from clickthrough.schema import Action, ActionKind, Outcome, Run, Scenario, Step
from clickthrough.store import TraceStore

# A real 1x1 PNG: the slideshow embeds it, and the GIF path reads pixels.
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
    "/x8AAusB9Y9ZQmcAAAAASUVORK5CYII="
)
RUN_ID = "demo-run-00"


def make_store(root: Path, *, video: bytes | None = None) -> TraceStore:
    store = TraceStore(root / "runs")
    store.save_scenario(
        Scenario(
            id="demo",
            tenant_id="tenant",
            goal_text="Create a workspace",
            success_condition="A workspace exists.",
        )
    )
    run = Run(
        id=RUN_ID,
        scenario_id="demo",
        agent_model="stub",
        started_at="2026-12-07T00:00:00+00:00",
        outcome=Outcome.GOAL_REACHED,
        substrate="chromium",
    )
    for index in range(2):
        text_ref = store.save_step_artifact(
            run.id, index, "screen.txt", f"screen {index}"
        )
        png_ref = (
            store.save_step_artifact(run.id, index, "png", PNG_1PX)
            if index == 0
            else None
        )
        run.steps.append(
            Step(
                run_id=run.id,
                index=index,
                action=Action(
                    kind=ActionKind.CLICK,
                    point=(10, 20),
                    believed_label="Get started",
                ),
                timestamp=float(index),
                screenshot_ref=text_ref,
                screenshot_png=png_ref,
            )
        )
    if video is not None:
        run.video_ref = store.save_video(run.id, video)
    store.save_run(run)
    return store


def tiny_webm() -> bytes | None:
    """A one-second test recording, or None when ffmpeg cannot make one."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory() as temporary:
        target = Path(temporary) / "tiny.webm"
        result = subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=64x64:rate=10",
                "-t",
                "1",
                "-pix_fmt",
                "yuv420p",
                str(target),
            ],
            capture_output=True,
            timeout=60,
        )
        if result.returncode != 0 or not target.is_file():
            return None
        return target.read_bytes()


class TestTheReplayBundle(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.store = make_store(Path(self.temporary.name))

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_the_zip_carries_the_slideshow_the_trace_and_the_pixels(self) -> None:
        data, name = build_zip(self.store, "demo")
        self.assertEqual(name, "demo-replay.zip")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            self.assertIn("replay.html", names)
            self.assertIn("trace.json", names)
            self.assertNotIn("recording.webm", names)
            document = archive.read("replay.html").decode("utf-8")
            self.assertIn("Create a workspace", document)
            self.assertIn(base64.b64encode(PNG_1PX).decode("ascii"), document)
            trace = json.loads(archive.read("trace.json"))
            self.assertEqual(trace["id"], RUN_ID)
            self.assertEqual(len(trace["steps"]), 2)

    def test_a_store_with_no_runs_has_no_replay(self) -> None:
        empty = TraceStore(Path(self.temporary.name) / "empty")
        with self.assertRaises(ReplayUnavailable):
            build_zip(empty, "demo")

    def test_a_ref_that_escapes_the_store_is_refused(self) -> None:
        self.assertIsNone(_read_ref(self.store, "../outside.txt"))
        self.assertIsNone(_read_ref(self.store, "/etc/passwd"))


class TestTheGif(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_without_a_recording_the_answer_is_why(self) -> None:
        store = make_store(Path(self.temporary.name))
        with self.assertRaises(ReplayUnavailable) as caught:
            build_gif(store, "demo")
        self.assertIn("no browser recording", str(caught.exception))

    def test_a_recording_becomes_a_gif(self) -> None:
        video = tiny_webm()
        if video is None:
            self.skipTest("ffmpeg is not installed or cannot encode a test clip")
        store = make_store(Path(self.temporary.name), video=video)
        data, name = build_gif(store, "demo")
        self.assertEqual(name, "demo-replay.gif")
        self.assertTrue(data.startswith(b"GIF8"), data[:8])


class TestTheOffer(unittest.TestCase):
    def test_a_recording_adds_the_gif(self) -> None:
        actions = _replay_actions("demo", {"runs": [{"video_ref": "demo/video/a.webm"}]})
        self.assertIn("/run/demo/replay.zip", actions)
        self.assertIn("/run/demo/replay.gif", actions)

    def test_no_recording_offers_only_the_zip(self) -> None:
        actions = _replay_actions("demo", {"runs": [{"video_ref": None}]})
        self.assertIn("/run/demo/replay.zip", actions)
        self.assertNotIn("/run/demo/replay.gif", actions)


class TestTheDownloadRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.store = make_store(Path(cls.temporary.name))
        cls.server = make_server(cls.store, None, port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)
        cls.temporary.cleanup()

    def _open(self, path: str):
        # The replay bundle and the run page are store reads, so they carry the
        # launch token like every other gated route (R-01/R-02).
        request = urllib.request.Request(
            self.base + path,
            headers={"X-ClickThrough-Token": self.server.auth_token},
        )
        return urllib.request.urlopen(request)

    def test_the_zip_is_offered_as_an_attachment(self) -> None:
        with self._open("/run/demo/replay.zip") as response:
            self.assertEqual(response.headers.get_content_type(), "application/zip")
            self.assertIn(
                "attachment", response.headers.get("Content-Disposition", "")
            )
            data = response.read()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertIn("replay.html", archive.namelist())

    def test_a_run_without_a_recording_says_so_for_the_gif(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._open("/run/demo/replay.gif")
        self.assertEqual(caught.exception.code, 409)
        self.assertIn("No replay", caught.exception.read().decode("utf-8"))

    def test_the_run_page_offers_the_replay(self) -> None:
        with self._open("/run/demo") as response:
            page = response.read().decode("utf-8")
        self.assertIn("/run/demo/replay.zip", page)
        # No recording here, so no GIF to offer.
        self.assertNotIn("/run/demo/replay.gif", page)


if __name__ == "__main__":
    unittest.main()
