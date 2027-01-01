"""Lightweight GitHub Releases update checker and installer for IsleGlass."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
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
    for asset in payload.get("assets") or []:
        name = str(asset.get("name") or "").lower()
        if name.endswith(".exe"):
            dl_url = str(asset.get("browser_download_url") or "")
            break

    newer = bool(tag and is_newer_version(tag, APP_VERSION))
    return UpdateInfo(
        available=newer,
        current_version=APP_VERSION,
        latest_version=tag.lstrip("vV") or APP_VERSION,
        release_url=html_url,
        download_url=dl_url,
        notes=body,
    )


def download_and_install_exe(
    download_url: str,
    *,
    on_status: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Download an updated IsleGlass.exe and swap the frozen executable on restart."""
    if not download_url:
        return False, "No executable download URL provided."
    if not getattr(sys, "frozen", False):
        return False, "Running from source; open the release page to pull/update."

    current_exe = Path(sys.executable).resolve()
    staging_exe = Path(tempfile.gettempdir()) / "IsleGlass_update.exe"
    bat_path = Path(tempfile.gettempdir()) / "isleglass_apply_update.bat"

    try:
        if on_status:
            on_status("Downloading update…")
        req = urllib.request.Request(download_url, headers=_HEADERS, method="GET")
        with urllib.request.urlopen(req, timeout=60.0) as resp:
            data = resp.read()
        if len(data) < 100_000:
            return False, "Downloaded binary looks incomplete."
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
            "del \"%~f0\"\n"
        )
        bat_path.write_text(bat_script, encoding="utf-8")
        subprocess.Popen(
            ["cmd.exe", "/c", str(bat_path)],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        return True, "Applying update and restarting…"
    except Exception as exc:
        LOGGER.warning("Update download/install failed: %s", exc)
        return False, f"Update failed: {exc}"
