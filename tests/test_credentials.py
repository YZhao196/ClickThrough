"""Bring your own key: storing it, using it, and never showing it. §2.7, §4.5.

This is one person's tool holding one person's credential, so the tests are
about the three ways that goes wrong: the key ending up somewhere it gets
shared, the key being displayed back, and the key being ignored in favour of
nothing.

Skipped without the model extra only where a request is actually made; the
storage behaviour needs nothing installed.
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import unittest
from contextlib import contextmanager

from clickthrough import credentials
from clickthrough.credentials import StoredCredentials

SECRET = "sk-ant-api03-EXAMPLEKEYVALUE-never-log-me-4f2a"


@contextmanager
def sandbox():
    """A private home, and an environment with no key in it."""
    with tempfile.TemporaryDirectory() as temporary:
        previous = {
            key: os.environ.get(key)
            for key in (
                credentials.ENV_HOME,
                credentials.ENV_API_KEY,
                credentials.ENV_AUTH_TOKEN,
                credentials.ENV_BASE_URL,
            )
        }
        for key in previous:
            os.environ.pop(key, None)
        os.environ[credentials.ENV_HOME] = temporary
        try:
            yield pathlib.Path(temporary)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


class TestStoring(unittest.TestCase):
    def test_nothing_stored_is_not_an_error(self) -> None:
        with sandbox():
            loaded = credentials.load()
            self.assertEqual(loaded.api_key, "")
            self.assertFalse(loaded.configured)
            self.assertEqual(loaded.source, "not set")

    def test_a_key_round_trips(self) -> None:
        with sandbox():
            path = credentials.save(StoredCredentials(api_key=SECRET, model="claude-opus-5"))
            self.assertTrue(path.is_file())
            loaded = credentials.load()
            self.assertEqual(loaded.api_key, SECRET)
            self.assertEqual(loaded.model, "claude-opus-5")

    def test_it_is_written_outside_the_project_and_owner_only(self) -> None:
        with sandbox() as home:
            credentials.save(StoredCredentials(api_key=SECRET))
            self.assertEqual(credentials.credentials_path().parent, home)
            if os.name == "posix":
                self.assertEqual(credentials.mode_of(), 0o600)

    def test_a_corrupt_file_does_not_stop_the_tool_starting(self) -> None:
        # A settings file somebody hand-edited badly should read as "not set",
        # not as a crash before the settings page that could fix it.
        with sandbox():
            credentials.credentials_path().write_text("{ not json", encoding="utf-8")
            self.assertEqual(credentials.load().api_key, "")

    def test_clearing_removes_it(self) -> None:
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            credentials.clear()
            self.assertFalse(credentials.credentials_path().exists())
            credentials.clear()  # clearing twice is not an error

    def test_the_file_holds_only_what_was_asked_for(self) -> None:
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET, model="m", effort="low"))
            stored = json.loads(credentials.credentials_path().read_text(encoding="utf-8"))
            key_field = (
                "api_key_protected"
                if credentials.protection() == credentials.PROTECTION_WINDOWS
                else "api_key"
            )
            self.assertEqual(
                sorted(stored),
                sorted([key_field, "protection", "base_url", "effort", "model"]),
            )


class TestAtRestProtection(unittest.TestCase):
    """Encrypted where the platform can, plain where it cannot, and never a lie."""

    def test_the_module_says_which_protection_is_in_force(self) -> None:
        sentence = credentials.describe_protection()
        if credentials.protection() == credentials.PROTECTION_WINDOWS:
            self.assertIn("encrypted", sentence)
        else:
            # The honest alternative to a feature nobody wrote.
            self.assertIn("plain text", sentence)
            self.assertIn("not implemented", sentence)

    @unittest.skipUnless(
        credentials.protection() == credentials.PROTECTION_WINDOWS,
        "DPAPI is Windows-only",
    )
    def test_the_key_is_not_readable_in_the_file(self) -> None:
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            raw = credentials.credentials_path().read_text(encoding="utf-8")
            self.assertNotIn(SECRET, raw)
            self.assertNotIn(SECRET[10:30], raw)
            self.assertIn("api_key_protected", raw)
            self.assertEqual(credentials.load().api_key, SECRET)

    @unittest.skipUnless(
        credentials.protection() == credentials.PROTECTION_WINDOWS,
        "DPAPI is Windows-only",
    )
    def test_encryption_is_bound_to_this_account(self) -> None:
        # Decrypting somebody else's blob must fail closed — an unusable key,
        # not a crash and not a wrong value. Simulated by feeding the loader a
        # blob that was never encrypted by DPAPI in the first place.
        with sandbox():
            credentials.credentials_path().write_text(
                json.dumps(
                    {
                        "api_key_protected": "bm90LWEtZHBhcGktYmxvYg==",
                        "protection": "dpapi",
                        "base_url": "",
                        "model": "",
                        "effort": "",
                    }
                ),
                encoding="utf-8",
            )
            loaded = credentials.load()
            self.assertEqual(loaded.api_key, "")
            self.assertFalse(loaded.configured)

    def test_a_file_from_before_this_change_still_loads(self) -> None:
        # An upgrade must not silently forget the key somebody already saved.
        with sandbox():
            credentials.credentials_path().write_text(
                json.dumps(
                    {"api_key": SECRET, "base_url": "", "model": "m", "effort": "low"}
                ),
                encoding="utf-8",
            )
            loaded = credentials.load()
            self.assertEqual(loaded.api_key, SECRET)
            self.assertEqual(loaded.model, "m")


class TestNeverShowingIt(unittest.TestCase):
    def test_the_fingerprint_cannot_be_used_as_a_key(self) -> None:
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            shown = credentials.load().fingerprint()
            self.assertNotIn(SECRET, shown)
            self.assertNotIn(SECRET[6:-4], shown)
            self.assertTrue(shown.startswith(SECRET[:6]))
            self.assertTrue(shown.endswith(SECRET[-4:]))

    def test_a_short_value_does_not_leak_through_the_fingerprint(self) -> None:
        with sandbox():
            credentials.save(StoredCredentials(api_key="abc123"))
            self.assertEqual(credentials.load().fingerprint(), "………")

    def test_no_credential_is_ever_written_into_the_trace_store(self) -> None:
        # The store is what gets copied, mailed and committed. A key in it is a
        # key published, which is the whole reason it lives in a separate file.
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            from clickthrough.store import TraceStore
            from clickthrough.schema import Run, Scenario

            store = TraceStore(pathlib.Path(os.environ[credentials.ENV_HOME]) / "runs")
            store.save_scenario(
                Scenario(id="s", tenant_id="local", goal_text="log in", success_condition="x")
            )
            store.save_run(
                Run(id="r", scenario_id="s", agent_model="a", started_at="now")
            )
            for path in store.root.rglob("*"):
                if path.is_file():
                    self.assertNotIn(
                        SECRET, path.read_text(encoding="utf-8", errors="ignore")
                    )

    def test_what_a_page_can_show_carries_no_part_of_the_key(self) -> None:
        # The display surface is `fingerprint`, `source` and `configured`. A
        # page built from those cannot render the credential even by accident.
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            loaded = credentials.load()
            shown = json.dumps(
                {
                    "fingerprint": loaded.fingerprint(),
                    "source": loaded.source,
                    "configured": loaded.configured,
                }
            )
            self.assertNotIn(SECRET, shown)
            for fragment in (SECRET[:12], SECRET[12:24], SECRET[-12:]):
                self.assertNotIn(fragment, shown)

    def test_no_interface_module_touches_the_credential_object(self) -> None:
        # `to_dict` necessarily holds the key, because it is the file's format.
        # What keeps it safe is that nothing renders it: the settings page is
        # given the key with `credentials.load()`, but must display only the
        # fingerprint. This is the mechanical half of that rule — the reading
        # half is that a page can only show what those three properties say.
        package = pathlib.Path(__file__).resolve().parent.parent / "clickthrough"
        offenders = []
        for path in (package / "report").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "credentials" in text and (
                ".to_dict()" in text or ".api_key" in text
            ):
                offenders.append(path.name)
        self.assertEqual(
            offenders,
            [],
            f"an interface module reaches for the raw credential: {offenders}",
        )

    def test_saving_is_the_only_path_that_returns_the_key(self) -> None:
        with sandbox():
            loaded = credentials.load()
            # `effective_key` exists to make a request, not to be displayed, and
            # the module offers nothing else that hands the value back.
            public = {
                name
                for name in dir(loaded)
                if not name.startswith("_")
                and isinstance(getattr(loaded, name, None), str)
            }
            self.assertIn("effective_key", public)
            self.assertNotIn("reveal", public)
            self.assertNotIn("api_key_for_display", public)


class TestPrecedence(unittest.TestCase):
    def test_the_environment_beats_the_stored_key(self) -> None:
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET, base_url="http://stored"))
            os.environ[credentials.ENV_API_KEY] = "sk-ant-from-the-environment"
            loaded = credentials.load()
            self.assertEqual(loaded.effective_key, "sk-ant-from-the-environment")
            self.assertIn("environment", loaded.source)

    def test_a_stored_key_is_used_when_the_environment_is_silent(self) -> None:
        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            self.assertEqual(credentials.load().effective_key, SECRET)
            self.assertIn("credentials.json", credentials.load().source)

    def test_configuration_falls_back_to_what_was_stored(self) -> None:
        from clickthrough.model.config import DEFAULT_EFFORT, DEFAULT_MODEL, ModelConfig

        with sandbox():
            credentials.save(
                StoredCredentials(api_key=SECRET, model="claude-sonnet-5", effort="low")
            )
            config = ModelConfig.from_env()
            self.assertEqual(config.model, "claude-sonnet-5")
            self.assertEqual(config.effort, "low")
        with sandbox():
            config = ModelConfig.from_env()
            self.assertEqual(config.model, DEFAULT_MODEL)
            self.assertEqual(config.effort, DEFAULT_EFFORT)

    def test_the_environment_beats_a_stored_model_too(self) -> None:
        from clickthrough.model.config import ModelConfig

        with sandbox():
            credentials.save(StoredCredentials(model="claude-sonnet-5"))
            os.environ["CLICKTHROUGH_MODEL"] = "claude-haiku-4-5"
            self.assertEqual(ModelConfig.from_env().model, "claude-haiku-4-5")


class TestTheKeyReachesTheWire(unittest.TestCase):
    """End to end: a stored key is what the request actually carries."""

    def setUp(self) -> None:
        try:
            from clickthrough.model.config import available
        except ImportError:  # pragma: no cover
            raise unittest.SkipTest("the model extra is absent")
        if not available():
            raise unittest.SkipTest("the model extra is absent")

    def test_a_stored_key_is_sent(self) -> None:
        import anthropic

        from clickthrough.model.client import ModelClient
        from tests.stub_model import StubModel, replies

        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            with StubModel(replies("{}")) as stub:
                # The stub's address comes from the environment, exactly as a
                # self-hosted endpoint or a proxy would.
                os.environ[credentials.ENV_BASE_URL] = stub.base_url
                client = ModelClient()
                client.complete(system="s", content="c", max_tokens=16)
            self.assertEqual(stub.last_key_sent(), SECRET)

    def test_the_environment_key_wins_on_the_wire_too(self) -> None:
        from clickthrough.model.client import ModelClient
        from tests.stub_model import StubModel, replies

        with sandbox():
            credentials.save(StoredCredentials(api_key=SECRET))
            with StubModel(replies("{}")) as stub:
                os.environ[credentials.ENV_BASE_URL] = stub.base_url
                os.environ[credentials.ENV_API_KEY] = "sk-ant-exported-for-one-command"
                ModelClient().complete(system="s", content="c", max_tokens=16)
            self.assertEqual(stub.last_key_sent(), "sk-ant-exported-for-one-command")

    def test_no_key_anywhere_is_reported_rather_than_guessed(self) -> None:
        from clickthrough.model.client import ModelClient

        with sandbox():
            with self.assertRaises(Exception) as ctx:
                ModelClient().complete(system="s", content="c", max_tokens=16)
            # The SDK's own wording, passed through rather than swallowed.
            self.assertIn("authentication", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()
