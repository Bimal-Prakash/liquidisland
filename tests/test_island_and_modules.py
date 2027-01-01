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
        # Pin system_has_battery()=True so cycle order stays deterministic on desktop VMs/CI.
        with patch.object(BatteryModule, "system_has_battery", return_value=True):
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

    def test_timer_clicks_follow_visible_controls(self):
        island = self._make_island()
        timer = TimerModule(island)
        island._layer = (timer, False, timer.get_expanded_size())

        def click(rect):
            timer.on_mouse_press(rect.center().x(), rect.center().y(), "mini_player")

        click(timer._preset_rects[1][0])
        self.assertEqual(timer.duration_s, 300)
        click(timer._btn_toggle)
        self.assertTrue(timer.running)

        # Presets are hidden during a countdown, so a click there must not change it
        timer.remaining_s = 200.0
        click(timer._preset_rects[3][0])
        self.assertEqual((timer.duration_s, timer.remaining_s, timer.running), (300, 200.0, True))

        click(timer._btn_reset)
        self.assertEqual((timer.remaining_s, timer.running), (300.0, False))
        self.assertEqual([timer._clock(s) for s in (300, 59.2, 0.4, 0)], ["5:00", "1:00", "0:01", "0:00"])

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

    def test_battery_module_filters_desktop_without_battery(self):
        import ctypes

        def fake_status(ptr):
            st = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_ubyte * 12)).contents
            st[1] = 128  # BatteryFlag = 128 (No system battery)
            return 1

        island = self._make_island()
        with patch("ctypes.windll.kernel32.GetSystemPowerStatus", side_effect=fake_status):
            self.assertFalse(BatteryModule.system_has_battery())
            with patch.object(BatteryModule, "on_start", return_value=None):
                island.register_module(BatteryModule)
        bat = next(m for m in island.modules if isinstance(m, BatteryModule))
        self.assertFalse(bat.has_battery)
        self.assertFalse(bat.is_cycleable)
        self.assertFalse(bat.is_active())
        self.assertNotIn(bat, island.cycle_list)

    def test_battery_switch_click_area_colour_and_status(self):
        bat = BatteryModule(self._make_island())
        bat.has_battery = True
        with patch("modules.battery_module.threading.Thread") as thread:
            bat.on_mouse_press(40.0, 49.0, "mini_player")  # battery glyph
            bat.on_mouse_press(60.0, bat._saver_rect.center().y(), "mini_player")  # row label
            thread.assert_not_called()
            bat.on_mouse_press(bat._saver_rect.center().x(), bat._saver_rect.center().y(), "mini_player")
            thread.assert_called_once()

        seen = []
        for percent, charging, saver, left in ((80, False, False, 11520), (60, True, False, -1), (100, True, False, -1), (15, False, False, -1), (15, False, True, -1)):
            bat.percent, bat.is_charging, bat.energy_saver_on, bat.life_time_s = percent, charging, saver, left
            seen.append((bat._status_text(), bat.get_accent_color().name()))
        self.assertEqual(
            seen,
            [
                ("3h 12m left", "#ffffff"),
                ("Charging", "#30d158"),
                ("Charged", "#30d158"),
                ("Low Battery", "#ff453a"),
                ("Low Battery", "#ffd60a"),
            ],
        )

    def test_camera_module_uses_os_startfile_and_closes_winreg_keys(self):
        island = self._make_island()
        cam = CameraModule(island)
        with patch("os.startfile") as mock_start:
            cam.launch_camera_app()
        mock_start.assert_called_once_with("microsoft.windows.camera:")

        opened = []
        closed = []

        class FakeKey:
            def __init__(self, path):
                self.path = path
                opened.append(path)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                closed.append(self.path)
                return False

        def fake_open(_root, subkey):
            return FakeKey(subkey)

        def fake_enum(key, idx):
            if key.path.endswith("webcam") and idx == 0:
                return "PackagedApp"
            raise OSError("end")

        def fake_query(_key, name):
            return (12345 if name == "LastUsedTimeStart" else 0, 11)

        with (
            patch("winreg.OpenKey", side_effect=fake_open),
            patch("winreg.EnumKey", side_effect=fake_enum),
            patch("winreg.QueryValueEx", side_effect=fake_query),
        ):
            self.assertTrue(cam.check_webcam_active())
        self.assertEqual(len(opened), 2)
        self.assertEqual(closed, opened)

    def test_prompt_install_supports_portable_mode_and_uses_app_version(self):
        import main as app_main

        fake_box = unittest.mock.MagicMock()
        portable_btn = object()
        fake_box.addButton.side_effect = ["install", portable_btn, "cancel"]
        fake_box.clickedButton.return_value = portable_btn

        fake_msg_cls = unittest.mock.MagicMock(return_value=fake_box)
        fake_msg_cls.Icon = app_main.QMessageBox.Icon
        fake_msg_cls.StandardButton = app_main.QMessageBox.StandardButton
        fake_msg_cls.ButtonRole = app_main.QMessageBox.ButtonRole

        with (
            patch.object(app_main.sys, "frozen", True, create=True),
            patch.object(app_main.sys, "executable", r"C:\Downloads\IsleGlass.exe"),
            patch("os.getenv", return_value=r"C:\Users\Tester\AppData\Roaming"),
            patch.object(app_main, "QMessageBox", fake_msg_cls),
        ):
            app_main.prompt_install()  # Should return cleanly without calling sys.exit

        text_src = Path(app_main.__file__).read_text(encoding="utf-8")
        self.assertIn('"DisplayVersion", 0, winreg.REG_SZ, APP_VERSION', text_src)

    def test_media_defers_qpixmap_creation_to_main_thread(self):
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QColor, QImage

        img = QImage(16, 16, QImage.Format.Format_RGBA8888)
        img.fill(QColor(240, 120, 40))
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        img.save(buf, "PNG")
        png_bytes = bytes(buf.data())

        island = self._make_island()
        media = MediaModule(island)
        media.live_lyrics_enabled = False

        with patch("modules.media_module.QPixmap.fromImage") as mock_from_img:
            media.update_media("Spotify", "Song", "Artist", True, 1.0, 120.0, png_bytes)
            mock_from_img.assert_not_called()
            self.assertIsNone(media.media_thumb_pixmap)

        # Now convert on GUI thread during tick
        media.on_tick(1)
        self.assertIsNotNone(media.media_thumb_pixmap)
        self.assertFalse(media.media_thumb_pixmap.isNull())

        # Empty bytes clear queued/existing pixmap cleanly on next flush
        media.update_media("Spotify", "Song", "Artist", True, 2.0, 120.0, b"")
        media.on_tick(2)
        self.assertIsNone(media.media_thumb_pixmap)

    def test_island_isolates_faulty_module_tick_and_paint(self):
        from PySide6.QtGui import QImage

        class BrokenModule(BaseModule):
            @property
            def priority(self) -> int:
                return 99

            def is_active(self) -> bool:
                return True

            def on_tick(self, _step: int):
                raise RuntimeError("boom tick")

            def paint_idle(self, _painter, _rect, _step):
                raise RuntimeError("boom paint")

        island = self._make_island()
        mod = BrokenModule(island)
        mod._enabled = True
        island.modules = [mod]
        island.active_module = mod

        with (
            patch.object(island, "_is_fullscreen_active", return_value=False),
            patch("core.island.LOGGER"),
        ):
            island.update_animation()

            canvas = QImage(136, 36, QImage.Format.Format_ARGB32_Premultiplied)
            island.resize(136, 36)
            island.render(canvas)
        self.assertIn("tick:BrokenModule", island._logged_ui_errors)
        self.assertIn("paint:BrokenModule", island._logged_ui_errors)

    def _make_island_with_two_modules(self):
        island = self._make_island()
        for cls in (TimeModule, ControlModule):
            with patch.object(cls, "on_start", return_value=None):
                island.register_module(cls)
        island.active_module = island.get_active_module()
        return island

    @staticmethod
    def _settle(island, seconds: float = 1.0, frame: float = 1 / 240):
        island._last_frame_t = 0.0
        for i in range(1, int(seconds / frame) + 1):
            island._advance_shape(i * frame)

    def test_expand_and_collapse_reach_exact_shape_without_resizing_window(self):
        island = self._make_island_with_two_modules()
        window = island.size()

        island.animate_state_change("mini_player")
        self._settle(island)
        rect = island._shape_rect()
        self.assertEqual((rect.width(), rect.height(), rect.top()), (412 + 28, 142, 0))
        self.assertEqual(island._notch.value, 1.0)

        island.animate_state_change("idle")
        self._settle(island)
        rect = island._shape_rect()
        self.assertEqual((rect.width(), rect.height(), rect.top()), (124, 36, island.y_pos))
        self.assertEqual(island._notch.value, 0.0)
        self.assertEqual(island.size(), window)

    def test_motion_is_the_same_at_any_refresh_rate(self):
        widths = []
        for rate in (60, 240):
            island = self._make_island_with_two_modules()
            island.animate_state_change("idle")
            self._settle(island)
            island.animate_state_change("mini_player")
            self._settle(island, seconds=0.1, frame=1 / rate)
            widths.append(island._shape_w.value)
        self.assertAlmostEqual(widths[0], widths[1], delta=0.5)

    def test_reversing_mid_animation_keeps_position_and_velocity(self):
        island = self._make_island_with_two_modules()
        island.animate_state_change("mini_player")
        self._settle(island, seconds=0.05)
        before = (island._shape_w.value, island._shape_w.velocity)
        island.animate_state_change("idle")
        self.assertEqual((island._shape_w.value, island._shape_w.velocity), before)
        self.assertGreater(before[1], 0.0)

    def test_scrolling_cross_fades_between_modules(self):
        island = self._make_island_with_two_modules()
        island.animate_state_change("mini_player")
        island._prev_layer = None
        island.current_slot = 1
        island.active_module = island.get_active_module()
        island.animate_state_change("mini_player")
        self.assertIsInstance(island._layer[0], ControlModule)
        self.assertIsInstance(island._prev_layer[0], TimeModule)

    def test_dialogs_stay_topmost_and_below_expanded_island(self):
        from PySide6.QtCore import QRect, Qt
        from PySide6.QtWidgets import QMessageBox

        island = self._make_island()
        island.current_state = "mini_player"
        fake_scr = unittest.mock.MagicMock()
        fake_scr.availableGeometry.return_value = QRect(0, 0, 1920, 1040)
        vis_rect = QRect(726, 0, 468, 182)

        with (
            patch.object(island, "_get_target_screen", return_value=fake_scr),
            patch.object(island, "visible_geometry", return_value=vis_rect),
            patch.object(island, "_bring_dialog_to_front") as mock_front,
        ):
            box = QMessageBox(None)
            box.setText("Confirm?")
            island._position_dialog_below_island(box, force_size=True)
            self.assertTrue(bool(box.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
            self.assertGreaterEqual(box.y(), vis_rect.bottom() + 18)

            island.open_settings_dialog()
            dlg = island._settings_dialog
            try:
                self.assertIsNotNone(dlg)
                self.assertIsNone(dlg.parent())
                self.assertTrue(bool(dlg.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
                self.assertGreaterEqual(dlg.y(), vis_rect.bottom() + 18)
                mock_front.assert_called_once_with(dlg)
            finally:
                if dlg is not None:
                    dlg.close()

        island._dialog_open = True
        with patch.object(island, "_shape_contains_cursor", return_value=False):
            island._on_leave_timeout()
        self.assertEqual(island.current_state, "mini_player")


if __name__ == "__main__":
    unittest.main()
