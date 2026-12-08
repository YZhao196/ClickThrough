"""The GitHub update check, without the network."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from clickthrough import updates


class TheVersionOrder(unittest.TestCase):
    def test_tags_compare_by_number(self) -> None:
        self.assertGreater(updates._version("v0.10.0"), updates._version("0.9.9"))
        self.assertEqual(updates._version("v0.3.2"), (0, 3, 2))
        self.assertEqual(updates._version("0.3"), (0, 3, 0))

    def test_a_prerelease_still_compares_by_its_numbers(self) -> None:
        self.assertEqual(updates._version("v0.4.0-beta.1"), (0, 4, 0))


class TheOfferedUpdate(unittest.TestCase):
    def setUp(self) -> None:
        updates._cache.update(at=0.0, payload=None)

    def test_a_newer_tag_is_offered(self) -> None:
        payload = updates.status(
            now=100.0,
            fetch=lambda: {
                "tag": "v9.9.9",
                "url": "https://example.test/app.exe",
            },
        )
        self.assertTrue(payload["available"])
        self.assertEqual(payload["latest"], "9.9.9")
        self.assertEqual(payload["name"], "v9.9.9")
        self.assertEqual(payload["url"], "https://example.test/app.exe")

    def test_the_same_version_is_not_offered(self) -> None:
        payload = updates.status(
            now=100.0,
            fetch=lambda: {"tag": "v" + updates.__version__, "url": ""},
        )
        self.assertFalse(payload["available"])

    def test_a_failed_check_is_silent(self) -> None:
        payload = updates.status(now=100.0, fetch=lambda: None)
        self.assertFalse(payload["available"])
        self.assertEqual(payload["latest"], "")
        self.assertEqual(payload["url"], "")

    def test_a_public_manifest_can_supply_the_release(self) -> None:
        with mock.patch.dict(
            os.environ, {updates.ENV_MANIFEST: "https://example.test/latest.json"}
        ), mock.patch.object(
            updates,
            "_fetch_json",
            lambda url: {
                "latest": "v9.9.9",
                "url": "https://example.test/app.exe",
            },
        ):
            latest = updates._latest()
        self.assertEqual(latest["tag"], "v9.9.9")
        self.assertEqual(latest["url"], "https://example.test/app.exe")

    def test_the_result_is_cached(self) -> None:
        calls = []

        def fetch():
            calls.append(1)
            return {"tag": "v9.9.9", "url": ""}

        updates.status(now=100.0, fetch=fetch)
        updates.status(now=101.0, fetch=fetch)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
