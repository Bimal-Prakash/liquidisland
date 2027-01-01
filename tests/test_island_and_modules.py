"""Headless Qt tests for IsleGlass window settings, module registry, and core modules."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
import unittest.mock
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402
from core.module import BaseModule  # noqa: E402
from modules.battery_module import BatteryModule  # noqa: E402
from modules.bluetooth_module import BluetoothModule  # noqa: E402
from modules.camera_module import CameraModule  # noqa: E402
from modules.control_module import ControlModule  # noqa: E402
from modules.lock_status_module import LockStatusModule  # noqa: E402
from modules.media_module import MediaModule  # noqa: E402
from modules.time_module import TimeModule  # noqa: E402
from modules.timer_module import TimerModule  # noqa: E402
from modules.tray_module import ShelfModule  # noqa: E402
from modules.wifi_module import WifiModule  # noqa: E402


class _FakeQSettings:
    shared_store: dict[str, object] = {}

    def __init__(self, *args, **kwargs):
        pass

    def value(self, key, default=None):
        return self.shared_store.get(key, default)

    def setValue(self, key, val):
        self.shared_store[key] = val


class IslandAndModuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        _FakeQSettings.shared_store = {}
        self._tmpdir = tempfile.TemporaryDirectory()
        self._settings_patch = patch("PySide6.QtCore.QSettings", _FakeQSettings)
        self._shelf_patch = patch(
            "modules.tray_module._shelf_store_path",
            return_value=Path(self._tmpdir.name) / "shelf.json",
        )
        self._settings_patch.start()
        self._shelf_patch.start()

    def tearDown(self):
        self._shelf_patch.stop()
        self._settings_patch.stop()
        self._tmpdir.cleanup()

    def _make_island(self):
        from core.island import IsleGlass

        island = IsleGlass()
        island.timer.stop()
        return island

    def test_base_module_defaults(self):
        island = self._make_island()
        mod = BaseModule(island)
        self.assertEqual(mod.priority, 0)
        self.assertFalse(mod.is_active())
        self.assertEqual(mod.get_idle_size(), (136, 36))
        self.assertEqual(mod.get_expanded_size(), (412, 142))
        self.assertIsNone(mod.get_accent_color())

    def test_island_settings_defaults_and_clamping(self):
        _FakeQSettings.shared_store = {
            "appearance_mode": "invalid-theme",
            "y_pos": 999,
            "auto_hide_fullscreen": "false",
        }
        island = self._make_island()
        self.assertEqual(island.appearance_mode, "glass")
        self.assertEqual(island.y_pos, 48)
        self.assertFalse(island.auto_hide_fullscreen)
        self.assertEqual(island.scroll_sensitivity, 37)

        island.set_appearance_mode("black")
        self.assertEqual(island.appearance_mode, "black")
        self.assertEqual(_FakeQSettings.shared_store["appearance_mode"], "black")

    def test_module_registration_cycle_order_and_time_lock(self):
        island = self._make_island()
        classes = [
            TimeModule,
            MediaModule,
            ControlModule,
            WifiModule,
            BluetoothModule,
            ShelfModule,
            TimerModule,
            CameraModule,
            BatteryModule,
            LockStatusModule,
        ]
        # Avoid spawning OS background hardware polling threads in headless tests.
        for cls in classes:
            with patch.object(cls, "on_start", return_value=None):
                island.register_module(cls)

        cycle_names = [m.__class__.__name__ for m in island.cycle_list[1:]]
        self.assertEqual(
            cycle_names,
            [
                "ControlModule",
                "WifiModule",
                "BluetoothModule",
                "ShelfModule",
                "TimerModule",
                "CameraModule",
                "BatteryModule",
            ],
        )

        time_mod = next(m for m in island.modules if isinstance(m, TimeModule))
        island.set_module_enabled(time_mod, False)
        self.assertTrue(island.is_module_enabled(time_mod))

    def test_timer_module_controls_and_formatting(self):
        island = self._make_island()
        timer = TimerModule(island)
        self.assertEqual(timer._fmt(65), "01:05")
        self.assertFalse(timer.running)

        timer.set_preset(600)
        self.assertEqual(timer.duration_s, 600)
        self.assertEqual(timer.remaining_s, 600.0)

        timer.start_or_pause()
        self.assertTrue(timer.running)
        self.assertTrue(timer.is_active())

        timer.reset_timer()
        self.assertFalse(timer.running)
        self.assertEqual(timer.remaining_s, 600.0)

    def test_media_update_without_timeline_still_updates_track_and_triggers_lyrics(self):
        island = self._make_island()
        media = MediaModule(island)
        media.live_lyrics_enabled = True
        with patch.object(media._lyrics, "get_snapshot") as mock_snap:
            media.update_media("Chrome", "Test Track", "Test Artist", True, -1.0, -1.0, b"")
        self.assertEqual(media.media_title, "Test Track")
        self.assertEqual(media.media_artist, "Test Artist")
        self.assertTrue(media.is_playing)
        mock_snap.assert_called_once()

    def test_shelf_module_dedupe_prune_and_clear(self):
        island = self._make_island()
        shelf = ShelfModule(island)
        root = Path(self._tmpdir.name)
        f1 = root / "Alpha.txt"
        f2 = root / "Beta.txt"
        f1.write_text("a", encoding="utf-8")
        f2.write_text("b", encoding="utf-8")

        shelf.add_paths([str(f1), str(f2)])
        self.assertEqual([Path(p).name for p in shelf.items], ["Beta.txt", "Alpha.txt"])

        # Re-adding f1 with different case moves existing entry without duplicating it.
        shelf.add_paths([str(f1).upper()])
        self.assertEqual(len(shelf.items), 2)
        self.assertEqual(Path(shelf.items[0]).name.lower(), "alpha.txt")

        f2.unlink()
        self.assertTrue(shelf.prune_missing())
        self.assertEqual(len(shelf.items), 1)

        shelf.clear_items()
        self.assertEqual(shelf.items, [])

    def test_lock_status_module_detects_key_toggle(self):
        island = self._make_island()
        states = iter([0, 0, 1, 0])
        with (
            patch("ctypes.windll.user32.GetKeyState", side_effect=lambda _vk: next(states, 0)),
            patch.object(island, "show_module_popup"),
        ):
            mod = LockStatusModule(island)
            self.assertFalse(mod.is_active())
            mod.on_tick(1)
            self.assertEqual(mod.active_alert, ("Caps Lock", True))
            self.assertTrue(mod.is_active())
            self.assertEqual(mod.get_idle_size(), (154, 36))


if __name__ == "__main__":
    unittest.main()
