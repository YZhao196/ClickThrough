"""Starting the application under test. Design §2.1.

The launcher is the product's front door, and the interesting part of it is what
it does when the application does not cooperate: a start command that dies, a
server that never says where it is listening, a folder with nothing to serve.
Each of those is a real first-run experience, and each should produce a sentence
a person can act on rather than a timeout.

No browser and no model are needed here — only a folder and a command.
"""

from __future__ import annotations

import pathlib
import unittest
import urllib.error
import urllib.request

from clickthrough.target import (
    LaunchError,
    LaunchSpec,
    find_url,
    launch,
    normalise,
)

DEMO_APP = pathlib.Path(__file__).resolve().parent.parent / "fixtures" / "demo_app"


class TestAddressParsing(unittest.TestCase):
    def test_a_bind_address_is_rewritten_to_one_that_connects(self) -> None:
        # A server that reports 0.0.0.0 has told us what it bound, not where to
        # find it. Connecting to 0.0.0.0 works on some platforms by accident.
        self.assertEqual(normalise("http://0.0.0.0:3000/"), "http://127.0.0.1:3000/")
        self.assertEqual(normalise("http://[::]:5173"), "http://127.0.0.1:5173")
        self.assertEqual(normalise("http://[::1]:8080"), "http://127.0.0.1:8080")

    def test_a_real_address_is_left_alone(self) -> None:
        self.assertEqual(normalise("http://localhost:3000/app"), "http://localhost:3000/app")

    def test_trailing_punctuation_from_prose_is_dropped(self) -> None:
        # Servers write their URL into a sentence; the sentence's full stop is
        # not part of the address.
        self.assertEqual(normalise("http://127.0.0.1:8000/."), "http://127.0.0.1:8000/")

    def test_the_last_announced_url_wins(self) -> None:
        # A server that restarts, or reports one URL per interface, settles on
        # the last one it says.
        text = (
            "  Local:   http://localhost:5173/\n"
            "  Network: http://192.168.1.4:5173/\n"
            "  ready in 412ms\n"
            "  Local:   http://localhost:5174/\n"
        )
        self.assertEqual(find_url(text), "http://localhost:5174/")

    def test_output_with_no_url_is_not_a_url(self) -> None:
        self.assertIsNone(find_url("listening on port three thousand"))
        self.assertIsNone(find_url(""))


class TestSpecValidation(unittest.TestCase):
    def test_a_folder_that_does_not_exist_is_refused_immediately(self) -> None:
        with self.assertRaises(LaunchError):
            LaunchSpec(folder="no/such/folder", command="true")

    def test_a_folder_with_nothing_to_serve_and_no_command_is_refused(self) -> None:
        # The failure to prevent is a timeout ninety seconds later that says
        # "did not answer" when the real answer is "there was nothing to run".
        import tempfile

        with tempfile.TemporaryDirectory() as empty:
            with self.assertRaises(LaunchError) as ctx:
                LaunchSpec(folder=empty)
        self.assertIn("index.html", str(ctx.exception))


class TestLaunching(unittest.TestCase):
    def test_a_static_folder_is_served_and_answers(self) -> None:
        target = launch(LaunchSpec(folder=DEMO_APP))
        try:
            self.assertTrue(target.started_here)
            self.assertEqual(target.ready_status, 200)
            with urllib.request.urlopen(target.base_url + "/") as response:
                body = response.read().decode("utf-8")
            self.assertIn("Loftly", body)
        finally:
            target.stop()

    def test_stopping_it_releases_the_port(self) -> None:
        target = launch(LaunchSpec(folder=DEMO_APP))
        url = target.base_url
        target.stop()
        with self.assertRaises(OSError):
            urllib.request.urlopen(url, timeout=3)

    def test_a_command_that_announces_its_own_port_is_found(self) -> None:
        # The port is chosen by the OS and printed, so a launcher that assumed a
        # fixed port would fail here. This is what a real dev server does.
        target = launch(
            LaunchSpec(folder=DEMO_APP, command="python serve.py", ready_timeout=45)
        )
        try:
            self.assertTrue(target.started_here)
            self.assertRegex(target.base_url, r"http://127\.0\.0\.1:\d+")
        finally:
            target.stop()

    def test_a_command_that_dies_is_reported_with_its_output(self) -> None:
        spec = LaunchSpec(
            folder=DEMO_APP,
            command='python -c "import sys; print(\'cannot find module x\'); sys.exit(9)"',
            ready_timeout=30,
        )
        with self.assertRaises(LaunchError) as ctx:
            launch(spec)
        message = str(ctx.exception)
        self.assertIn("exited with code 9", message)
        # Its output is the only useful diagnostic, so it travels with the error.
        self.assertIn("cannot find module x", message)

    def test_a_command_that_never_announces_a_url_says_so(self) -> None:
        spec = LaunchSpec(
            folder=DEMO_APP,
            command='python -c "import time; time.sleep(60)"',
            ready_timeout=1.5,
        )
        with self.assertRaises(LaunchError) as ctx:
            launch(spec)
        message = str(ctx.exception)
        self.assertIn("without printing a URL", message)
        # The message has to point at the two ways out.
        self.assertIn("--ready-timeout", message)
        self.assertIn("--url", message)

    def test_an_application_already_running_is_not_ours_to_stop(self) -> None:
        # Pointed at an app the user had up already, the tool must not kill it
        # on the way out.
        target = launch(LaunchSpec(folder=DEMO_APP))
        try:
            borrowed = launch(LaunchSpec(folder=DEMO_APP, url=target.base_url))
            self.assertFalse(borrowed.started_here)
            borrowed.stop()
            # Still up, because stopping it was not ours to do.
            self.assertEqual(urllib.request.urlopen(target.base_url).status, 200)
        finally:
            target.stop()


if __name__ == "__main__":
    unittest.main()
