"""Headless unit tests for semver comparison and update checker logic."""

from __future__ import annotations

import io
import json
import urllib.error
from unittest.mock import patch
import unittest

from core import updater


class _FakeHTTPResponse(io.BytesIO):
    def __init__(self, payload: dict):
        super().__init__(json.dumps(payload).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class UpdaterTests(unittest.TestCase):
    def test_parse_semver_formats(self):
        self.assertEqual(updater.parse_semver("v1.0.0"), (1, 0, 0))
        self.assertEqual(updater.parse_semver("V2.10.3"), (2, 10, 3))
        self.assertEqual(updater.parse_semver("1.2.3-beta.1"), (1, 2, 3))
        self.assertEqual(updater.parse_semver(""), (0,))

    def test_is_newer_version(self):
        self.assertTrue(updater.is_newer_version("v1.0.1", "1.0.0"))
        self.assertTrue(updater.is_newer_version("1.2", "1.1.9"))
        self.assertTrue(updater.is_newer_version("2.0.0", "1.99.99"))
        self.assertFalse(updater.is_newer_version("v1.0.0", "1.0.0"))
        self.assertFalse(updater.is_newer_version("0.9.9", "1.0.0"))

    def test_check_for_updates_parses_latest_release(self):
        payload = {
            "tag_name": "v9.9.9",
            "html_url": "https://github.com/Bimal-Prakash/IsleGlass/releases/tag/v9.9.9",
            "body": "Release notes",
            "assets": [
                {"name": "checksums.txt", "browser_download_url": "https://example.com/checksums.txt"},
                {"name": "IsleGlass.exe", "browser_download_url": "https://example.com/IsleGlass.exe"},
            ],
        }
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(payload)):
            info = updater.check_for_updates()
        self.assertTrue(info.available)
        self.assertEqual(info.latest_version, "9.9.9")
        self.assertEqual(info.download_url, "https://example.com/IsleGlass.exe")
        self.assertEqual(info.error, "")

    def test_check_for_updates_handles_404_cleanly(self):
        err = urllib.error.HTTPError("https://api.github.com", 404, "Not Found", {}, None)
        with patch("urllib.request.urlopen", side_effect=err):
            info = updater.check_for_updates()
        self.assertFalse(info.available)
        self.assertEqual(info.error, "")

    def test_download_and_install_guards_source_mode(self):
        ok, _msg = updater.download_and_install_exe("")
        self.assertFalse(ok)
        ok_src, msg_src = updater.download_and_install_exe("https://example.com/IsleGlass.exe")
        self.assertFalse(ok_src)
        self.assertIn("source", msg_src.lower())


if __name__ == "__main__":
    unittest.main()
