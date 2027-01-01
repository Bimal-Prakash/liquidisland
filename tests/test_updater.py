"""Headless unit tests for semver comparison, update checking, and SHA-256 verification."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from core import updater


class _FakeHTTPResponse(io.BytesIO):
    def __init__(self, body: bytes, *, url: str = "https://objects.githubusercontent.com/IsleGlass.exe"):
        super().__init__(body)
        self._url = url

    def geturl(self) -> str:
        return self._url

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

    def test_trusted_url_and_sha256_parsing(self):
        self.assertTrue(updater.is_trusted_download_url("https://github.com/Bimal-Prakash/IsleGlass/releases/download/v1.0.1/IsleGlass.exe"))
        self.assertTrue(updater.is_trusted_download_url("https://objects.githubusercontent.com/github-production-release-asset/foo"))
        self.assertFalse(updater.is_trusted_download_url("http://github.com/Bimal-Prakash/IsleGlass/releases/download/v1.0.1/IsleGlass.exe"))
        self.assertFalse(updater.is_trusted_download_url("https://evil-github.com/IsleGlass.exe"))
        self.assertFalse(updater.is_trusted_download_url("https://example.com/IsleGlass.exe"))

        digest = "a" * 64
        self.assertEqual(updater.parse_sha256_text(f"{digest.upper()}  IsleGlass.exe\n"), digest)
        self.assertIsNone(updater.parse_sha256_text("not-a-hash"))

    def test_check_for_updates_parses_latest_release_and_filters_untrusted_assets(self):
        exe_url = "https://github.com/Bimal-Prakash/IsleGlass/releases/download/v9.9.9/IsleGlass.exe"
        sha_url = "https://github.com/Bimal-Prakash/IsleGlass/releases/download/v9.9.9/IsleGlass.exe.sha256"
        payload = {
            "tag_name": "v9.9.9",
            "html_url": "https://github.com/Bimal-Prakash/IsleGlass/releases/tag/v9.9.9",
            "body": "Release notes",
            "assets": [
                {"name": "bad.exe", "browser_download_url": "https://untrusted.example.com/bad.exe"},
                {"name": "IsleGlass.exe", "browser_download_url": exe_url},
                {"name": "IsleGlass.exe.sha256", "browser_download_url": sha_url},
            ],
        }
        body = json.dumps(payload).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(body)):
            info = updater.check_for_updates()
        self.assertTrue(info.available)
        self.assertEqual(info.latest_version, "9.9.9")
        self.assertEqual(info.download_url, exe_url)
        self.assertEqual(info.sha256_url, sha_url)
        self.assertEqual(info.error, "")

    def test_check_for_updates_handles_404_cleanly(self):
        err = urllib.error.HTTPError("https://api.github.com", 404, "Not Found", {}, None)
        with patch("urllib.request.urlopen", side_effect=err):
            info = updater.check_for_updates()
        self.assertFalse(info.available)
        self.assertEqual(info.error, "")

    def test_download_and_install_guards_source_and_untrusted_urls(self):
        ok, _msg = updater.download_and_install_exe("")
        self.assertFalse(ok)
        ok_bad, msg_bad = updater.download_and_install_exe("https://example.com/IsleGlass.exe")
        self.assertFalse(ok_bad)
        self.assertIn("untrusted", msg_bad.lower())
        ok_src, msg_src = updater.download_and_install_exe(
            "https://github.com/Bimal-Prakash/IsleGlass/releases/download/v1.0.1/IsleGlass.exe"
        )
        self.assertFalse(ok_src)
        self.assertIn("source", msg_src.lower())

    def test_download_and_install_verifies_sha256_before_launching(self):
        valid_exe = b"MZ" + b"\x00" * 120_000
        good_hash = hashlib.sha256(valid_exe).hexdigest()
        bad_hash = "0" * 64
        dl_url = "https://github.com/Bimal-Prakash/IsleGlass/releases/download/v1.0.1/IsleGlass.exe"
        sha_url = dl_url + ".sha256"

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(updater.sys, "frozen", True, create=True),
            patch.object(updater.sys, "executable", str(Path(tmpdir) / "IsleGlass.exe")),
        ):
            # Missing checksum rejected when required
            ok_miss, msg_miss = updater.download_and_install_exe(dl_url)
            self.assertFalse(ok_miss)
            self.assertIn("checksum", msg_miss.lower())

            # Hash mismatch rejected without spawning cmd.exe
            def fake_urlopen_bad(req, timeout=20.0):
                u = req.full_url
                if u == sha_url:
                    return _FakeHTTPResponse(f"{bad_hash}  IsleGlass.exe\n".encode(), url=sha_url)
                return _FakeHTTPResponse(valid_exe, url="https://objects.githubusercontent.com/asset")

            with (
                patch("urllib.request.urlopen", side_effect=fake_urlopen_bad),
                patch("subprocess.Popen") as mock_popen,
            ):
                ok_bad, msg_bad = updater.download_and_install_exe(dl_url, sha256_url=sha_url)
            self.assertFalse(ok_bad)
            self.assertIn("sha-256", msg_bad.lower())
            mock_popen.assert_not_called()

            # Valid PE header + matching SHA-256 succeeds and spawns updater script
            def fake_urlopen_ok(req, timeout=20.0):
                u = req.full_url
                if u == sha_url:
                    return _FakeHTTPResponse(f"{good_hash}  IsleGlass.exe\n".encode(), url=sha_url)
                return _FakeHTTPResponse(valid_exe, url="https://objects.githubusercontent.com/asset")

            with (
                patch("urllib.request.urlopen", side_effect=fake_urlopen_ok),
                patch("subprocess.Popen") as mock_popen,
            ):
                ok_good, msg_good = updater.download_and_install_exe(dl_url, sha256_url=sha_url)
            self.assertTrue(ok_good)
            self.assertIn("verified", msg_good.lower())
            mock_popen.assert_called_once()


if __name__ == "__main__":
    unittest.main()
