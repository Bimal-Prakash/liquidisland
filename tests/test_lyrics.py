"""Headless unit tests for LRC parsing, track cleanup, and LyricsManager."""

from __future__ import annotations

import unittest
import unittest.mock

from core.lyrics import (
    LyricsManager,
    LyricsRecord,
    clean_track_and_artist,
    parse_lrc,
)


class LyricsTests(unittest.TestCase):
    def test_clean_track_and_artist_strips_tags_and_featured_artists(self):
        title, artist = clean_track_and_artist(
            "Midnight City (feat. Someone) [2023 Remastered] - YouTube",
            "M83, Other Artist",
        )
        self.assertEqual(title, "Midnight City")
        self.assertEqual(artist, "M83")

    def test_parse_lrc_handles_fractions_sorting_and_repeats(self):
        raw = "\n".join(
            [
                "[ti:Demo]",
                "[00:20.5]Third line",
                "[00:05.00]",
                "[00:05.50]",
                "[00:10.00][00:30.250]Chorus line",
            ]
        )
        parsed = parse_lrc(raw)
        self.assertEqual(
            parsed,
            [
                (5.0, "• • •"),
                (10.0, "Chorus line"),
                (20.5, "Third line"),
                (30.25, "Chorus line"),
            ],
        )

    def test_parse_lrc_prefers_lyric_over_break_on_same_timestamp(self):
        parsed = parse_lrc("[00:12.00]\n[00:12.01]First vocal")
        self.assertEqual(parsed, [(12.01, "First vocal")])

    def test_lyrics_manager_snapshot_progression(self):
        mgr = LyricsManager()
        key = mgr.track_key("Sunset Horizon", "Lofi Collective")
        mgr._cache[key] = LyricsRecord(
            key=key,
            status="synced",
            synced_lines=(
                (5.0, "Line A"),
                (15.0, "Line B"),
                (25.0, "Line C"),
            ),
            timestamps=(5.0, 15.0, 25.0),
            plain_lines=("Line A", "Line B", "Line C"),
            fetched_at=1.0,
        )

        intro = mgr.get_snapshot("Sunset Horizon", "Lofi Collective", 0.5, trigger_fetch=False)
        self.assertEqual(intro["status"], "synced")
        self.assertEqual(intro["current"], "• • •")
        self.assertEqual(intro["next"], "Line A")

        mid = mgr.get_snapshot("Sunset Horizon", "Lofi Collective", 16.0, trigger_fetch=False)
        self.assertEqual(mid["prev"], "Line A")
        self.assertEqual(mid["current"], "Line B")
        self.assertEqual(mid["next"], "Line C")
        self.assertGreater(mid["line_progress"], 0.0)

    def test_lyrics_manager_retries_transient_error_after_cooldown(self):
        calls = 0

        def flaky_fetcher(title, artist, *, album="", duration_s=0.0):
            nonlocal calls
            calls += 1
            if calls == 1:
                return LyricsRecord("song|artist", "none", (), (), (), 1.0, transient_error=True)
            return LyricsRecord(
                "song|artist",
                "synced",
                ((1.0, "Hello again"),),
                (1.0,),
                ("Hello again",),
                20.0,
            )

        mgr = LyricsManager(fetcher=flaky_fetcher)
        # Seed expired transient error (older than 15s cooldown) and verify re-fetch occurs.
        key = mgr.track_key("Song", "Artist")
        mgr._cache[key] = LyricsRecord(key, "none", (), (), (), 0.0, transient_error=True)
        with unittest.mock.patch("core.lyrics.time.monotonic", return_value=25.0):
            snap = mgr.get_snapshot("Song", "Artist", 2.0, trigger_fetch=True)
        self.assertEqual(snap["status"], "loading")


if __name__ == "__main__":
    unittest.main()
