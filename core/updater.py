"""Lightweight GitHub Releases update checker and installer for IsleGlass."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from core.version import APP_VERSION, GITHUB_REPO

LOGGER = logging.getLogger("isleglass.updater")
_HEADERS = {
    "User-Agent": f"IsleGlass/{APP_VERSION}",
    "Accept": "application/vnd.github+json",
}


@dataclass(frozen=True)
class UpdateInfo:
    available: bool
    current_version: str
    latest_version: str
    release_url: str
    download_url: str
    sha256_url: str = ""
    notes: str = ""
    error: str = ""


def parse_semver(tag: str) -> tuple[int, ...]:
    cleaned = (tag or "").strip().lstrip("vV")
    nums = [int(p) for p in re.findall(r"\d+", cleaned.split("-")[0])]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    a = parse_semver(latest)
    b = parse_semver(current)
    n = max(len(a), len(b))
    a_pad = a + (0,) * (n - len(a))
    b_pad = b + (0,) * (n - len(b))
    return a_pad > b_pad


def is_trusted_download_url(url: str) -> bool:
    """Allow only HTTPS URLs hosted on GitHub or GitHub release asset domains."""
    if not url:
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    return (
        host == "github.com"
        or host == "githubusercontent.com"
        or host.endswith(".githubusercontent.com")
    )


def parse_sha256_text(text: str) -> str | None:
    """Extract a 64-character hex SHA-256 digest from checksum file contents."""
    m = re.search(r"\b([a-fA-F0-9]{64})\b", text or "")
    return m.group(1).lower() if m else None


def check_for_updates(timeout_s: float = 6.0) -> UpdateInfo:
    """Query GitHub Releases API for the latest IsleGlass release."""
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    req = urllib.request.Request(url, headers=_HEADERS, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # No published release yet
            return UpdateInfo(
                available=False,
                current_version=APP_VERSION,
                latest_version=APP_VERSION,
                release_url=f"https://github.com/{GITHUB_REPO}/releases",
                download_url="",
            )
        LOGGER.debug("Update check HTTP error %s", exc.code)
        return UpdateInfo(
            available=False,
            current_version=APP_VERSION,
            latest_version=APP_VERSION,
            release_url=f"https://github.com/{GITHUB_REPO}/releases",
            download_url="",
            error=f"HTTP {exc.code}",
        )
    except Exception as exc:
        LOGGER.debug("Update check failed: %s", exc)
        return UpdateInfo(
            available=False,
            current_version=APP_VERSION,
            latest_version=APP_VERSION,
            release_url=f"https://github.com/{GITHUB_REPO}/releases",
            download_url="",
            error=str(exc),
        )

    tag = str(payload.get("tag_name") or "").strip()
    html_url = str(payload.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases")
    body = str(payload.get("body") or "").strip()
    dl_url = ""
    sha_url = ""
    for asset in payload.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        asset_url = str(asset.get("browser_download_url") or "")
        if not is_trusted_download_url(asset_url):
            continue
        if name.endswith(".exe") and not dl_url:
            dl_url = asset_url
        elif (name.endswith(".exe.sha256") or name.endswith(".sha256")) and not sha_url:
            sha_url = asset_url

    newer = bool(tag and is_newer_version(tag, APP_VERSION))
    return UpdateInfo(
        available=newer,
        current_version=APP_VERSION,
        latest_version=tag.lstrip("vV") or APP_VERSION,
        release_url=html_url,
        download_url=dl_url,
        sha256_url=sha_url,
        notes=body,
    )


def download_and_install_exe(
    download_url: str,
    *,
    sha256_url: str = "",
    expected_sha256: str = "",
    require_checksum: bool = True,
    on_status: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Download, verify SHA-256, and apply an updated IsleGlass.exe on restart."""
    if not download_url:
        return False, "No executable download URL provided."
    if not is_trusted_download_url(download_url):
        return False, "Untrusted update download URL."
    if not getattr(sys, "frozen", False):
        return False, "Running from source; open the release page to pull/update."

    expected_hex = parse_sha256_text(expected_sha256) if expected_sha256 else None
    if expected_hex is None and sha256_url:
        if not is_trusted_download_url(sha256_url):
            return False, "Untrusted checksum URL."
        try:
            if on_status:
                on_status("Fetching release checksum…")
            creq = urllib.request.Request(sha256_url, headers=_HEADERS, method="GET")
            with urllib.request.urlopen(creq, timeout=20.0) as cresp:
                final_curl = str(getattr(cresp, "geturl", lambda: sha256_url)() or sha256_url)
                if not is_trusted_download_url(final_curl):
                    return False, "Checksum redirected to untrusted host."
                expected_hex = parse_sha256_text(cresp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            LOGGER.warning("Failed fetching release checksum: %s", exc)
            return False, f"Could not fetch SHA-256 checksum: {exc}"

    if require_checksum and not expected_hex:
        return False, "Missing release SHA-256 checksum; update aborted."

    current_exe = Path(sys.executable).resolve()
    staging_dir = Path(tempfile.mkdtemp(prefix="isleglass-upd-"))
    staging_exe = staging_dir / "IsleGlass_update.exe"
    bat_path = staging_dir / "apply_update.bat"

    try:
        if on_status:
            on_status("Downloading update…")
        req = urllib.request.Request(download_url, headers=_HEADERS, method="GET")
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            final_url = str(getattr(resp, "geturl", lambda: download_url)() or download_url)
            if not is_trusted_download_url(final_url):
                shutil.rmtree(staging_dir, ignore_errors=True)
                return False, "Update redirected to untrusted host."
            data = resp.read()

        if len(data) < 100_000 or data[:2] != b"MZ":
            shutil.rmtree(staging_dir, ignore_errors=True)
            return False, "Downloaded binary looks incomplete or invalid."

        if expected_hex:
            actual_hex = hashlib.sha256(data).hexdigest().lower()
            if actual_hex != expected_hex:
                shutil.rmtree(staging_dir, ignore_errors=True)
                LOGGER.error("Update SHA-256 mismatch: expected %s, got %s", expected_hex, actual_hex)
                return False, "Update SHA-256 verification failed."

        staging_exe.write_bytes(data)

        pid = os.getpid()
        bat_script = (
            "@echo off\n"
            f":waitloop\n"
            f"tasklist /FI \"PID eq {pid}\" 2>NUL | find /I \"{pid}\" >NUL\n"
            "if not errorlevel 1 (\n"
            "  timeout /t 1 /nobreak >NUL\n"
            "  goto waitloop\n"
            ")\n"
            f"move /Y \"{staging_exe}\" \"{current_exe}\" >NUL\n"
            f"start \"\" \"{current_exe}\"\n"
            f"start \"\" /B cmd.exe /c \"timeout /t 2 /nobreak >NUL & rmdir /S /Q \\\"{staging_dir}\\\" >NUL 2>&1\"\n"
        )
        bat_path.write_text(bat_script, encoding="utf-8")
        subprocess.Popen(
            ["cmd.exe", "/c", str(bat_path)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        return True, "Applying verified update and restarting…"
    except Exception as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        LOGGER.warning("Update download/install failed: %s", exc)
        return False, f"Update failed: {exc}"
