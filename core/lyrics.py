"""Live timestamped lyrics fetching, LRC parsing, and playback synchronization via LRCLIB."""

from __future__ import annotations

import bisect
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

LOGGER = logging.getLogger("isleglass.lyrics")

LRCLIB_BASE_URL = "https://lrclib.net/api"
_HEADERS = {"User-Agent": "IsleGlass/1.0"}

_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_FEAT_PAREN_RE = re.compile(
    r"\s*[\(\[]\s*(?:feat\.?|ft\.?|featuring|with|(?:\d{4}\s+)?remaster(?:ed)?|live|version|edit|mono|stereo|"
    r"deluxe|explicit|clean|official|audio|video|lyric|bonus\s+track)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
_DASH_SUFFIX_RE = re.compile(
    r"\s+(?:-|–|\|)\s+(?:(?:\d{4}\s+)?remaster(?:ed)?|live|single|radio\s+edit|bonus\s+track|acoustic|sped\s+up|slowed|official.*|youtube).*$",
    re.IGNORECASE,
)
_FEAT_INLINE_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)


@dataclass(frozen=True)
class LyricsRecord:
    key: str
    status: str  # "synced", "plain", "instrumental", "none"
    synced_lines: tuple[tuple[float, str], ...]
    timestamps: tuple[float, ...]
    plain_lines: tuple[str, ...]
    fetched_at: float
    source: str = "lrclib"
    transient_error: bool = False


def clean_track_and_artist(title: str, artist: str) -> tuple[str, str]:
    """Strip '(feat. ...)', remaster tags, and secondary featured artists for clean matching."""
    t = " ".join((title or "").split())
    t = _FEAT_PAREN_RE.sub("", t)
    t = _DASH_SUFFIX_RE.sub("", t)
    t = _FEAT_INLINE_RE.sub("", t).strip(" -")

    a = " ".join((artist or "").split())
    # Split multi-artist SMTC strings like "Lil Uzi Vert, Don Toliver" -> "Lil Uzi Vert"
    a = re.split(
        r"\s*(?:,|;|•|\bfeat\.?\b|\bft\.?\b)\s*",
        a,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()
    return t or (title or "").strip(), a or (artist or "").strip()


def parse_lrc(lrc_text: str) -> list[tuple[float, str]]:
    """Parse LRC text into sorted `(seconds, line_text)` entries."""
    if not lrc_text or not lrc_text.strip():
        return []

    parsed: list[tuple[float, str]] = []
    for raw_line in lrc_text.splitlines():
        matches = list(_TIMESTAMP_RE.finditer(raw_line))
        if not matches:
            continue
        lyric = _TIMESTAMP_RE.sub("", raw_line).strip()
        # Keep brief instrumental markers for empty timestamp lines so breaks feel intentional.
        display_line = lyric if lyric else "• • •"
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac_raw = m.group(3) or "0"
            if len(frac_raw) == 1:
                frac = int(frac_raw) / 10.0
            elif len(frac_raw) == 2:
                frac = int(frac_raw) / 100.0
            else:
                frac = int(frac_raw) / 1000.0
            ts = round(mins * 60.0 + secs + frac, 3)
            parsed.append((ts, display_line))

    parsed.sort(key=lambda item: item[0])
    # Deduplicate contiguous identical timestamps while collapsing trailing repeats.
    deduped: list[tuple[float, str]] = []
    for ts, text in parsed:
        if deduped and text == "• • •" and deduped[-1][1] == "• • •" and abs(ts - deduped[-1][0]) < 1.5:
            continue
        if deduped and abs(ts - deduped[-1][0]) < 0.05 and text != "• • •":
            if deduped[-1][1] == "• • •":
                deduped[-1] = (ts, text)
                continue
        deduped.append((ts, text))
    return deduped


def _pick_best_search_hit(
    items: list[dict[str, Any]],
    clean_title: str,
    clean_artist: str,
    duration_s: float,
) -> dict[str, Any] | None:
    if not items:
        return None
    low_t = clean_title.lower()
    low_a = clean_artist.lower()

    def _score(item: dict[str, Any]) -> tuple[int, float]:
        synced = bool(str(item.get("syncedLyrics") or "").strip())
        plain = bool(str(item.get("plainLyrics") or "").strip())
        it_name = str(item.get("trackName") or item.get("name") or "").lower()
        it_artist = str(item.get("artistName") or "").lower()
        it_dur = float(item.get("duration") or 0.0)

        tier = 0
        if synced:
            tier += 100
        elif plain:
            tier += 30
        if low_t and low_t in it_name:
            tier += 25
        if low_a and (low_a in it_artist or it_artist in low_a):
            tier += 20
        dur_penalty = abs(it_dur - duration_s) if (duration_s > 0 and it_dur > 0) else 0.0
        if duration_s > 0 and dur_penalty <= 4.0:
            tier += 15
        return (tier, -dur_penalty)

    return max(items, key=_score)


def _http_get_json(url: str, params: dict[str, Any], timeout_s: float) -> tuple[int, Any]:
    """Perform a lightweight GET request returning `(status_code, parsed_json_or_none)`."""
    qs = urllib.parse.urlencode(params)
    full_url = f"{url}?{qs}" if qs else url
    req = urllib.request.Request(full_url, headers=_HEADERS, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read().decode("utf-8", errors="replace")
            return status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        return int(exc.code), None
    except Exception:
        return 0, None


def _safe_filename_stem(text: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "", (text or "").strip())
    return " ".join(cleaned.split()).lower()


def find_local_lrc_record(
    title: str,
    artist: str,
    local_dir: str,
    *,
    norm_key: str,
) -> LyricsRecord | None:
    """Search `local_dir` for matching `.lrc` files before hitting the network."""
    if not local_dir or not title:
        return None
    root = Path(os.path.expanduser(local_dir))
    if not root.is_dir():
        return None

    clean_t, clean_a = clean_track_and_artist(title, artist)
    t_variants = {_safe_filename_stem(title), _safe_filename_stem(clean_t)} - {""}
    a_variants = {_safe_filename_stem(artist), _safe_filename_stem(clean_a)} - {""}

    candidate_names: set[str] = set()
    for tv in t_variants:
        candidate_names.add(f"{tv}.lrc")
        for av in a_variants:
            candidate_names.add(f"{av} - {tv}.lrc")
            candidate_names.add(f"{tv} - {av}.lrc")

    try:
        for entry in root.iterdir():
            if not entry.is_file() or entry.suffix.lower() != ".lrc":
                continue
            if entry.name.lower() in candidate_names:
                raw_text = entry.read_text(encoding="utf-8", errors="replace")
                parsed = parse_lrc(raw_text)
                if parsed:
                    return LyricsRecord(
                        key=norm_key,
                        status="synced",
                        synced_lines=tuple(parsed),
                        timestamps=tuple(ts for ts, _ in parsed),
                        plain_lines=tuple(ln for _, ln in parsed if ln and ln != "• • •"),
                        fetched_at=time.monotonic(),
                        source="local",
                    )
                plain = tuple(ln.strip() for ln in raw_text.splitlines() if ln.strip())
                if plain:
                    return LyricsRecord(
                        key=norm_key,
                        status="plain",
                        synced_lines=(),
                        timestamps=(),
                        plain_lines=plain,
                        fetched_at=time.monotonic(),
                        source="local",
                    )
    except Exception as exc:
        LOGGER.debug("Local LRC lookup failed in %s: %s", root, exc)
    return None


def fetch_lyrics_record(
    title: str,
    artist: str,
    *,
    album: str = "",
    duration_s: float = 0.0,
    timeout_s: float = 5.0,
    local_dir: str = "",
    source_mode: str = "hybrid",
) -> LyricsRecord:
    """Resolve synced/plain lyrics from local `.lrc` files and/or LRCLIB."""
    raw_t = " ".join((title or "").split())
    raw_a = " ".join((artist or "").split())
    clean_t, clean_a = clean_track_and_artist(raw_t, raw_a)
    norm_key = f"{clean_t.lower()}|{clean_a.lower()}"

    if not raw_t:
        return LyricsRecord(norm_key, "none", (), (), (), time.monotonic())

    if local_dir:
        local_rec = find_local_lrc_record(raw_t, raw_a, local_dir, norm_key=norm_key)
        if local_rec is not None:
            return local_rec

    if source_mode == "local":
        return LyricsRecord(norm_key, "none", (), (), (), time.monotonic(), source="local")

    attempts: list[dict[str, Any]] = []
    p1: dict[str, Any] = {"track_name": raw_t, "artist_name": raw_a}
    if album.strip():
        p1["album_name"] = album.strip()
    if duration_s > 5.0:
        p1["duration"] = int(round(duration_s))
    if raw_t and raw_a:
        attempts.append(p1)

    if (clean_t, clean_a) != (raw_t, raw_a) and clean_t and clean_a:
        p2: dict[str, Any] = {"track_name": clean_t, "artist_name": clean_a}
        if duration_s > 5.0:
            p2["duration"] = int(round(duration_s))
        attempts.append(p2)

    best_payload: dict[str, Any] | None = None
    had_transient = False
    had_definitive = False
    try:
        for params in attempts:
            status, data = _http_get_json(f"{LRCLIB_BASE_URL}/get", params, timeout_s)
            if status in (200, 404):
                had_definitive = True
            elif status == 0 or status == 429 or status >= 500:
                had_transient = True
            if status == 200 and isinstance(data, dict) and (
                data.get("syncedLyrics") or data.get("plainLyrics") or data.get("instrumental")
            ):
                best_payload = data
                break

        if best_payload is None or not str(best_payload.get("syncedLyrics") or "").strip():
            q_params: dict[str, Any] = {"track_name": clean_t}
            if clean_a:
                q_params["artist_name"] = clean_a
            s_status, items = _http_get_json(f"{LRCLIB_BASE_URL}/search", q_params, timeout_s)
            if s_status in (200, 404):
                had_definitive = True
            elif s_status == 0 or s_status == 429 or s_status >= 500:
                had_transient = True
            if s_status == 200 and isinstance(items, list) and items:
                hit = _pick_best_search_hit(items, clean_t, clean_a, duration_s)
                if hit and (
                    best_payload is None
                    or (hit.get("syncedLyrics") and not best_payload.get("syncedLyrics"))
                ):
                    best_payload = hit
    except Exception as exc:
        had_transient = True
        LOGGER.debug("LRCLIB lookup failed for %r by %r: %s", title, artist, exc)

    if not best_payload:
        return LyricsRecord(
            norm_key,
            "none",
            (),
            (),
            (),
            time.monotonic(),
            transient_error=(had_transient and not had_definitive),
        )

    if best_payload.get("instrumental") and not best_payload.get("syncedLyrics"):
        return LyricsRecord(norm_key, "instrumental", (), (), ("Instrumental",), time.monotonic())

    synced_raw = str(best_payload.get("syncedLyrics") or "").strip()
    plain_raw = str(best_payload.get("plainLyrics") or "").strip()
    parsed = parse_lrc(synced_raw)
    if parsed:
        timestamps = tuple(ts for ts, _ in parsed)
        return LyricsRecord(
            key=norm_key,
            status="synced",
            synced_lines=tuple(parsed),
            timestamps=timestamps,
            plain_lines=tuple(ln for ln in plain_raw.splitlines() if ln.strip()),
            fetched_at=time.monotonic(),
        )

    if plain_raw:
        plines = tuple(ln.strip() for ln in plain_raw.splitlines() if ln.strip())
        return LyricsRecord(norm_key, "plain", (), (), plines, time.monotonic())

    return LyricsRecord(norm_key, "none", (), (), (), time.monotonic())


class LyricsManager:
    """Thread-safe non-blocking manager caching synced lyrics and resolving active lines."""

    def __init__(
        self,
        *,
        on_update: Callable[[], None] | None = None,
        fetcher: Callable[..., LyricsRecord] = fetch_lyrics_record,
        max_cache: int = 32,
        source_mode: str = "hybrid",
        local_dir: str = "",
    ) -> None:
        self._lock = threading.RLock()
        self._on_update = on_update
        self._fetcher = fetcher
        self._max_cache = max_cache
        self._source_mode = source_mode if source_mode in ("hybrid", "local") else "hybrid"
        self._local_dir = local_dir
        self._cache: dict[str, LyricsRecord] = {}
        self._in_flight: set[str] = set()

    def set_source_config(self, source_mode: str, local_dir: str = "") -> None:
        mode = source_mode if source_mode in ("hybrid", "local") else "hybrid"
        ldir = (local_dir or "").strip()
        with self._lock:
            if mode != self._source_mode or ldir != self._local_dir:
                self._source_mode = mode
                self._local_dir = ldir
                self._cache.clear()
                self._in_flight.clear()

    @staticmethod
    def track_key(title: str, artist: str) -> str:
        clean_t, clean_a = clean_track_and_artist(title, artist)
        if not clean_t:
            return ""
        return f"{clean_t.lower()}|{clean_a.lower()}"

    def _spawn_fetch(
        self,
        key: str,
        title: str,
        artist: str,
        album: str,
        duration_s: float,
    ) -> None:
        with self._lock:
            mode = self._source_mode
            local_dir = self._local_dir

        def _worker() -> None:
            try:
                if self._fetcher is fetch_lyrics_record:
                    rec = self._fetcher(
                        title,
                        artist,
                        album=album,
                        duration_s=duration_s,
                        local_dir=local_dir,
                        source_mode=mode,
                    )
                else:
                    rec = self._fetcher(
                        title,
                        artist,
                        album=album,
                        duration_s=duration_s,
                    )
            except Exception:
                rec = LyricsRecord(key, "none", (), (), (), time.monotonic(), transient_error=True)
            with self._lock:
                self._in_flight.discard(key)
                self._cache[key] = rec
                if len(self._cache) > self._max_cache:
                    oldest = min(self._cache.items(), key=lambda kv: kv[1].fetched_at)[0]
                    self._cache.pop(oldest, None)
            if self._on_update is not None:
                try:
                    self._on_update()
                except Exception:
                    pass

        threading.Thread(target=_worker, name="isleglass-lyrics-fetch", daemon=True).start()

    def get_snapshot(
        self,
        title: str,
        artist: str,
        pos_s: float,
        *,
        album: str = "",
        duration_s: float = 0.0,
        trigger_fetch: bool = True,
    ) -> dict[str, Any]:
        """Return `{status, current, prev, next, line_progress, index}` for `pos_s`."""
        key = self.track_key(title, artist)
        if not key:
            return {
                "status": "none",
                "current": "",
                "prev": "",
                "next": "",
                "line_progress": 0.0,
                "index": -1,
            }

        with self._lock:
            rec = self._cache.get(key)
            if (
                rec is not None
                and rec.transient_error
                and trigger_fetch
                and (time.monotonic() - rec.fetched_at) > 15.0
            ):
                self._cache.pop(key, None)
                rec = None
            loading = key in self._in_flight
            if rec is None and not loading and trigger_fetch:
                self._in_flight.add(key)
                self._spawn_fetch(key, title, artist, album, duration_s)
                loading = True

        if rec is None:
            return {
                "status": "loading" if loading else "none",
                "current": "",
                "prev": "",
                "next": "",
                "line_progress": 0.0,
                "index": -1,
            }

        if rec.status == "synced" and rec.synced_lines:
            # Slight lookahead (0.18s) feels natural right as each vocal phrase begins.
            lookup_t = max(0.0, float(pos_s) + 0.18)
            idx = bisect.bisect_right(rec.timestamps, lookup_t) - 1
            if idx < 0:
                first_ts, first_line = rec.synced_lines[0]
                return {
                    "status": "synced",
                    "current": "• • •" if first_ts > 2.5 else first_line,
                    "prev": "",
                    "next": first_line if first_ts > 2.5 else (
                        rec.synced_lines[1][1] if len(rec.synced_lines) > 1 else ""
                    ),
                    "line_progress": 0.0,
                    "index": -1,
                }

            cur_ts, cur_line = rec.synced_lines[idx]
            prev_line = rec.synced_lines[idx - 1][1] if idx > 0 else ""
            if idx + 1 < len(rec.synced_lines):
                next_ts, next_line = rec.synced_lines[idx + 1]
                span = max(0.25, next_ts - cur_ts)
                prog = max(0.0, min(1.0, (lookup_t - cur_ts) / span))
            else:
                next_line = ""
                prog = 1.0
            return {
                "status": "synced",
                "current": cur_line,
                "prev": prev_line,
                "next": next_line,
                "line_progress": prog,
                "index": idx,
            }

        if rec.status == "plain" and rec.plain_lines:
            return {
                "status": "plain",
                "current": rec.plain_lines[0],
                "prev": "",
                "next": rec.plain_lines[1] if len(rec.plain_lines) > 1 else "",
                "line_progress": 0.0,
                "index": 0,
                "plain_lines": rec.plain_lines,
            }

        return {
            "status": rec.status,
            "current": "Instrumental" if rec.status == "instrumental" else "",
            "prev": "",
            "next": "",
            "line_progress": 0.0,
            "index": -1,
        }
