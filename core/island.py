import logging
import math
import os
import sys
import time
import winreg
import ctypes
from ctypes import wintypes
from typing import List, Optional
# pyrefly: ignore [missing-import]
from PySide6.QtWidgets import QApplication, QWidget
# pyrefly: ignore [missing-import]
from PySide6.QtCore import Qt, QTimer, Signal, QRect, QRectF, QPointF
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QImage, QPainter, QColor, QPen, QBrush, QLinearGradient, QCursor, QPainterPath, QPixmap

LOGGER = logging.getLogger("isleglass.island")

# The window never resizes while animating: resizing a translucent window every frame
# stutters on Windows. Only the painted shape moves inside this fixed canvas, and Windows
# passes clicks through the fully transparent pixels around it.
CANVAS_SIZE = (580, 280)
EAR = 14.0             # Concave shoulder width of the merged (Mac notch) shape
TICK_S = 0.016         # Module logic rate; animation frames follow the display instead
SNAPSHOT_S = 0.033     # How often moving content is repainted
FADE_S = 0.20          # Cross-fade between two contents
SWITCH_SLIDE = 32.0    # Sideways travel when scrolling between modules
LEAVE_DELAY_MS = 140   # Forgive a cursor that briefly slips off the panel


class Spring:
    """Damped spring with an exact solution per step, so frame rate does not change the motion."""

    def __init__(self, value: float, rest_eps: float):
        self.value = self.target = float(value)
        self.velocity = 0.0
        self.rest_eps = rest_eps

    @property
    def moving(self) -> bool:
        return self.value != self.target or self.velocity != 0.0

    def step(self, dt: float, omega: float, zeta: float):
        if not self.moving:
            return
        d, v = self.value - self.target, self.velocity
        wd = omega * math.sqrt(1.0 - zeta * zeta)
        decay, c, s = math.exp(-zeta * omega * dt), math.cos(wd * dt), math.sin(wd * dt)
        self.value = self.target + decay * (d * c + (v + zeta * omega * d) / wd * s)
        self.velocity = decay * (v * c - (zeta * omega * v + omega * omega * d) / wd * s)
        if abs(self.value - self.target) < self.rest_eps and abs(self.velocity) < self.rest_eps * 20:
            self.value, self.velocity = self.target, 0.0


def _as_bool(val, default=False):
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val).strip().lower() in ("1", "true", "yes", "on")

class IsleGlass(QWidget):
    state_changed_signal = Signal(str)
    popup_requested_signal = Signal(object, int)
    update_available_signal = Signal(object)
    cycle_rebuild_requested_signal = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("IsleGlass")
        icon = QApplication.windowIcon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        
        self.current_state = "idle"
        
        self.modules = []
        self.cycle_list = [None]
        self.current_slot = 0
        self.active_module = None
        
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        settings = QSettings("IsleGlass", "Settings")
        self.scroll_sensitivity = int(settings.value("scroll_sensitivity", 37))
        self.appearance_mode = str(settings.value("appearance_mode", "glass")).lower()
        if self.appearance_mode not in ("glass", "black"):
            self.appearance_mode = "glass"
        self.auto_hide_fullscreen = _as_bool(settings.value("auto_hide_fullscreen", True), True)
        self.merge_top_on_expand = _as_bool(settings.value("merge_top_on_expand", True), True)
        self.auto_check_updates = _as_bool(settings.value("auto_check_updates", True), True)
        self.target_screen_index = int(settings.value("target_screen_index", -1))
        self.y_pos = max(0, min(48, int(settings.value("y_pos", 10))))
        self._hidden_for_fullscreen = False
        self._last_fullscreen_check = 0.0
        self._settings_dialog = None
        self._quitting = False
        self._menu_open = False
        self._dialog_open = False
        self._share_ui_open = False
        self._pinned_expanded = False
        self._hard_locked = False

        # Visible shape: width, height, top offset, and 0 (floating pill) to 1 (merged notch)
        self._shape_w = Spring(138, 0.1)
        self._shape_h = Spring(36, 0.1)
        self._shape_y = Spring(self.y_pos, 0.1)
        self._notch = Spring(0.0, 0.002)
        self._last_frame_t = 0.0
        self._last_tick_t = 0.0

        # Painted content as (module, is_idle, size), and the one fading out beneath it
        self._layer = None
        self._prev_layer = None
        self._snapshots = {}
        self._fade_start = 0.0
        self._slide_dir = 0
        self.latest_update_info = None
        
        # Initial geometry & monitor tracking
        app = QApplication.instance()
        if app:
            app.screenAdded.connect(lambda _s: self.reposition_to_top_center())
            app.screenRemoved.connect(lambda _s: self.reposition_to_top_center())
            app.aboutToQuit.connect(self._cleanup_modules)
        primary_screen = QApplication.primaryScreen()
        if primary_screen:
            primary_screen.geometryChanged.connect(self.reposition_to_top_center)
            primary_screen.logicalDotsPerInchChanged.connect(self.reposition_to_top_center)
        screen_geo = self._get_target_screen_geometry()
        self.center_x = screen_geo.left() + (screen_geo.width() // 2)
        self.resize(*CANVAS_SIZE)
        self._place_canvas()

        # Animation state
        self.anim_step = 0
        self._logged_ui_errors: set[str] = set()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._on_frame)
        self.timer.start(16)

        self.leave_timer = QTimer(self)
        self.leave_timer.setSingleShot(True)
        self.leave_timer.setInterval(LEAVE_DELAY_MS)
        self.leave_timer.timeout.connect(self._on_leave_timeout)
        
        self.state_changed_signal.connect(self.animate_state_change)
        self.popup_requested_signal.connect(self.show_module_popup)
        self.cycle_rebuild_requested_signal.connect(self.rebuild_cycle_list)
        
        self.accent_color = QColor(0, 255, 204)
        self.update_system_accent_color()

    def _get_target_screen(self):
        screens = QApplication.screens()
        idx = getattr(self, 'target_screen_index', -1)
        if 0 <= idx < len(screens):
            return screens[idx]
        return QApplication.primaryScreen()

    def _get_target_screen_geometry(self) -> QRect:
        scr = self._get_target_screen()
        return scr.geometry() if scr else QRect(0, 0, 1920, 1080)

    def set_display_position(self, screen_index: int, y_offset: int):
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        self.target_screen_index = int(screen_index)
        self.y_pos = max(0, min(48, int(y_offset)))
        settings = QSettings("IsleGlass", "Settings")
        settings.setValue("target_screen_index", self.target_screen_index)
        settings.setValue("y_pos", self.y_pos)
        self.reposition_to_top_center()

    def set_auto_hide_fullscreen(self, enabled: bool):
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        self.auto_hide_fullscreen = bool(enabled)
        QSettings("IsleGlass", "Settings").setValue("auto_hide_fullscreen", self.auto_hide_fullscreen)
        if not self.auto_hide_fullscreen and self._hidden_for_fullscreen:
            self._hidden_for_fullscreen = False
            self.show()

    def set_merge_top_on_expand(self, enabled: bool):
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        self.merge_top_on_expand = bool(enabled)
        QSettings("IsleGlass", "Settings").setValue("merge_top_on_expand", self.merge_top_on_expand)
        self.animate_state_change(self.current_state)

    def _is_fullscreen_active(self) -> bool:
        """Detect fullscreen games/videos/presentations on the target monitor."""
        try:
            # 1. Windows Shell notification state: 2=BUSY(fullscreen), 3=RUNNING_D3D_FULL_SCREEN, 4=PRESENTATION_MODE
            state = ctypes.c_int(0)
            hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
            if hr == 0 and state.value in (2, 3, 4):
                return True

            # 2. Check foreground window rect against target monitor geometry
            fg = ctypes.windll.user32.GetForegroundWindow()
            if not fg or int(fg) == int(self.winId()):
                return False
            if ctypes.windll.user32.IsIconic(fg):
                return False

            # Ignore desktop / shell windows
            cls_buf = ctypes.create_unicode_buffer(64)
            ctypes.windll.user32.GetClassNameW(fg, cls_buf, 64)
            if cls_buf.value in ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
                return False

            rc = wintypes.RECT()
            if not ctypes.windll.user32.GetWindowRect(fg, ctypes.byref(rc)):
                return False

            scr = self._get_target_screen()
            if not scr:
                return False
            dpr = scr.devicePixelRatio() or 1.0
            sgeo = scr.geometry()
            # Convert logical Qt rect to physical screen coordinates to compare with Win32 GetWindowRect
            s_left = int(round(sgeo.left() * dpr))
            s_top = int(round(sgeo.top() * dpr))
            s_right = int(round((sgeo.left() + sgeo.width()) * dpr))
            s_bottom = int(round((sgeo.top() + sgeo.height()) * dpr))

            tol = 4
            return (
                rc.left <= s_left + tol
                and rc.top <= s_top + tol
                and rc.right >= s_right - tol
                and rc.bottom >= s_bottom - tol
            )
        except Exception:
            return False

    def closeEvent(self, event):
        if getattr(self, '_quitting', False):
            self._cleanup_modules()
            event.accept()
        else:
            event.ignore()

    def quit_app(self):
        self._quitting = True
        self._cleanup_modules()
        try:
            if self._settings_dialog is not None:
                self._settings_dialog.close()
        except Exception:
            pass
        self.close()
        app = QApplication.instance()
        if app:
            app.quit()

    def _cleanup_modules(self):
        for mod in self.modules:
            try:
                mod.on_stop()
            except Exception as exc:
                LOGGER.warning("Error stopping module %s: %s", mod.__class__.__name__, exc)

    def show_module_popup(self, module, duration_ms: int = 3000):
        if hasattr(self, 'cycle_list') and module in self.cycle_list:
            self.current_slot = self.cycle_list.index(module)
        self.active_module = module
        self.state_changed_signal.emit("mini_player")
        
        if not hasattr(self, 'popup_timer'):
            self.popup_timer = QTimer(self)
            self.popup_timer.setSingleShot(True)
            self.popup_timer.timeout.connect(self._on_popup_timeout)
        else:
            self.popup_timer.stop()
            
        self.popup_timer.start(duration_ms)

    def _on_popup_timeout(self):
        if self.current_state == "mini_player" and not self._pinned_expanded and not self._hard_locked:
            self.state_changed_signal.emit("idle")


    def register_module(self, module_class):
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        mod = module_class(self)
        cls_name = mod.__class__.__name__
        settings = QSettings("IsleGlass", "Settings")
        enabled = _as_bool(settings.value(f"enabled_modules/{cls_name}", True), True)
        if cls_name == "TimeModule":
            enabled = True
        mod._enabled = enabled
        self.modules.append(mod)
        self.modules.sort(key=lambda m: m.priority, reverse=True)
        self.rebuild_cycle_list()
        if mod._enabled:
            mod.on_start()

    def is_module_enabled(self, mod) -> bool:
        return bool(getattr(mod, '_enabled', True))

    def set_module_enabled(self, mod, enabled: bool):
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        cls_name = mod.__class__.__name__
        if cls_name == "TimeModule":
            enabled = True
        enabled = bool(enabled)
        if getattr(mod, '_enabled', True) == enabled:
            return
        mod._enabled = enabled
        QSettings("IsleGlass", "Settings").setValue(f"enabled_modules/{cls_name}", enabled)
        if enabled:
            try:
                mod.on_start()
            except Exception as exc:
                LOGGER.warning("Failed starting module %s: %s", cls_name, exc)
        else:
            try:
                mod.on_stop()
            except Exception as exc:
                LOGGER.warning("Failed stopping module %s: %s", cls_name, exc)
        self.current_slot = 0
        self.rebuild_cycle_list()
        self.active_module = self.get_active_module()
        self.animate_state_change(self.current_state)

    _CYCLE_ORDER = (
        "ControlModule",
        "WifiModule",
        "BluetoothModule",
        "ShelfModule",
        "TimerModule",
        "CameraModule",
        "BatteryModule",
    )

    def rebuild_cycle_list(self):
        order_idx = {name: i for i, name in enumerate(self._CYCLE_ORDER)}
        cycleable = [
            m for m in self.modules
            if self.is_module_enabled(m) and getattr(m, 'is_cycleable', False)
        ]
        cycleable.sort(key=lambda m: order_idx.get(m.__class__.__name__, len(order_idx)))
        self.cycle_list = [None] + cycleable

    def get_active_module(self):
        if getattr(self, 'current_slot', 0) > 0 and self.current_slot < len(self.cycle_list):
            return self.cycle_list[self.current_slot]

        candidates = [m for m in self.modules if self.is_module_enabled(m)]
        candidates.sort(key=lambda m: m.priority, reverse=True)
        for mod in candidates:
            is_non_cycle = not getattr(mod, 'is_cycleable', False)
            live_fn = getattr(mod, 'has_live_activity', None)
            is_live = bool(live_fn()) if callable(live_fn) else False
            if (is_non_cycle and mod.is_active()) or is_live:
                return mod

        for mod in reversed(candidates):
            return mod
        return self.modules[-1] if self.modules else None

    def set_auto_check_updates(self, enabled: bool):
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        self.auto_check_updates = bool(enabled)
        QSettings("IsleGlass", "Settings").setValue("auto_check_updates", self.auto_check_updates)

    def start_background_update_check(self):
        if not getattr(self, 'auto_check_updates', True):
            return
        import threading
        def _run():
            try:
                from core.updater import check_for_updates
                info = check_for_updates(timeout_s=5.0)
                self.latest_update_info = info
                if info.available:
                    LOGGER.info("Update available: v%s", info.latest_version)
                    self.update_available_signal.emit(info)
            except Exception as exc:
                LOGGER.debug("Startup update check failed: %s", exc)
        threading.Thread(target=_run, name="isleglass-update-check", daemon=True).start()

    @staticmethod
    def _startup_command() -> str:
        if getattr(sys, 'frozen', False):
            return f'"{sys.executable}"'
        py_path = Path(sys.executable) if 'Path' in globals() else __import__('pathlib').Path(sys.executable)
        pythonw = py_path.with_name("pythonw.exe")
        exe = str(pythonw) if pythonw.exists() else str(py_path)
        main_py = str(__import__('pathlib').Path(__file__).resolve().parent.parent / "main.py")
        return f'"{exe}" "{main_py}"'

    @staticmethod
    def is_startup_enabled() -> bool:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
            try:
                val, _ = winreg.QueryValueEx(key, "IsleGlass")
                return bool(val)
            finally:
                winreg.CloseKey(key)
        except OSError:
            return False

    @classmethod
    def set_startup_enabled(cls, enabled: bool) -> bool:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
            try:
                if enabled:
                    winreg.SetValueEx(key, "IsleGlass", 0, winreg.REG_SZ, cls._startup_command())
                else:
                    try:
                        winreg.DeleteValue(key, "IsleGlass")
                    except FileNotFoundError:
                        pass
                return True
            finally:
                winreg.CloseKey(key)
        except OSError as exc:
            LOGGER.warning("Failed updating Windows startup key: %s", exc)
            return False

    def enable_windows_acrylic(self):
        try:
            from ctypes import c_int, Structure, POINTER, pointer
            class ACCENTPOLICY(Structure):
                _fields_ = [("AccentState", c_int), ("AccentFlags", c_int), ("GradientColor", c_int), ("AnimationId", c_int)]
            class WINDOWCOMPOSITIONATTRIBDATA(Structure):
                _fields_ = [("Attribute", c_int), ("Data", POINTER(ACCENTPOLICY)), ("SizeOfData", c_int)]
            
            hwnd = int(self.winId())
            accent = ACCENTPOLICY()
            accent.AccentState = 3 # ACCENT_ENABLE_BLURBEHIND
            accent.GradientColor = 0x01000000
            
            data = WINDOWCOMPOSITIONATTRIBDATA()
            data.Attribute = 19
            data.Data = pointer(accent)
            data.SizeOfData = ctypes.sizeof(accent)
            
            ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, pointer(data))
        except Exception:
            pass

    def update_system_accent_color(self):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
                value, _ = winreg.QueryValueEx(key, "ColorizationColor")
            r = (value >> 16) & 0xFF
            g = (value >> 8) & 0xFF
            b = value & 0xFF
            self.accent_color = QColor(r, g, b)
        except Exception:
            pass

    def _is_animating(self) -> bool:
        return self._prev_layer is not None or any(
            s.moving for s in (self._shape_w, self._shape_h, self._shape_y, self._notch)
        )

    def _frame_interval(self) -> int:
        scr = self.screen() or QApplication.primaryScreen()
        rate = scr.refreshRate() if scr else 60.0
        return max(4, min(16, int(1000.0 / max(rate, 1.0))))

    def _on_frame(self):
        """Runs at the display's refresh rate while animating and at the tick rate otherwise."""
        now = time.perf_counter()
        if self._is_animating():
            self._advance_shape(now)
            if now - self._last_tick_t >= TICK_S - 0.001:
                self._last_tick_t = now
                self.update_animation()
            self.repaint()  # update() would wait for Qt's own timer and drop frames
        else:
            self._last_tick_t = now
            self._snapshots.clear()
            self.update_animation()
            if self.current_state == "idle" and self.active_module and self.anim_step % 60 == 0:
                self._warm_up([self.active_module])  # New track or lyric since the last opening
        interval = self._frame_interval() if self._is_animating() else 16
        if self.timer.interval() != interval:
            self.timer.setInterval(interval)

    def _advance_shape(self, now: float):
        dt = max(0.0, min(0.032, now - self._last_frame_t))
        self._last_frame_t = now
        # A touch of overshoot when opening; closing settles without any
        omega, zeta = (21.0, 0.80) if self.current_state == "mini_player" else (23.0, 0.97)
        for spring in (self._shape_w, self._shape_h):
            spring.step(dt, omega, zeta)
        for spring in (self._shape_y, self._notch):
            spring.step(dt, omega, 0.97)

    def _warm_up(self, modules):
        """Paint off screen so loading fonts, glyphs and artwork never stalls an opening."""
        for mod in modules:
            try:
                w, h = mod.get_expanded_size()
                image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
                painter = QPainter(image)
                try:
                    mod.paint_expanded(painter, QRect(0, 0, w, h), self.anim_step)
                finally:
                    painter.end()
            except Exception as exc:
                LOGGER.debug("Warm-up paint failed in %s: %s", mod.__class__.__name__, exc)

    def _shape_rect(self) -> QRectF:
        """The visible island, in window coordinates."""
        w = self._shape_w.value
        return QRectF((self.width() - w) / 2.0, max(0.0, self._shape_y.value), w, self._shape_h.value)

    def visible_geometry(self) -> QRect:
        """Screen rectangle of the open or resting island, for placing other windows next to it."""
        w, h = int(self._shape_w.target), int(self._shape_h.target)
        return QRect(self.center_x - w // 2, self.y() + int(self._shape_y.target), w, h)

    def _shape_contains_cursor(self) -> bool:
        return self._shape_rect().contains(QPointF(self.mapFromGlobal(QCursor.pos())))

    def _place_canvas(self):
        screen = self._get_target_screen_geometry()
        self.center_x = screen.left() + (screen.width() // 2)
        self.move(self.center_x - self.width() // 2, screen.top())

    def update_animation(self):
        self.anim_step += 1
        
        if self.anim_step % 50 == 0:
            self.update_system_accent_color()

        now_m = time.monotonic()
        if self.auto_hide_fullscreen and (now_m - self._last_fullscreen_check) >= 0.35:
            self._last_fullscreen_check = now_m
            fs_active = self._is_fullscreen_active()
            if fs_active and not self._hidden_for_fullscreen:
                self._hidden_for_fullscreen = True
                self.hide()
                return
            elif not fs_active and self._hidden_for_fullscreen:
                self._hidden_for_fullscreen = False
                self.show()

        if self._hidden_for_fullscreen:
            return
            
        # Do not switch active module while a popup timer (e.g. LockStatusModule) is currently active
        if not (hasattr(self, 'popup_timer') and self.popup_timer.isActive()):
            new_active = self.get_active_module()
            if new_active != self.active_module:
                self.active_module = new_active
                self.animate_state_change(self.current_state)
            
        for mod in self.modules:
            if self.is_module_enabled(mod) and hasattr(mod, 'on_tick'):
                try:
                    mod.on_tick(self.anim_step)
                except Exception as exc:
                    err_key = f"tick:{mod.__class__.__name__}"
                    if err_key not in self._logged_ui_errors:
                        self._logged_ui_errors.add(err_key)
                        LOGGER.exception("Module tick error in %s: %s", mod.__class__.__name__, exc)
            
        # Global click detection for dismissal (skipped when double-click hard-locked or Share UI open)
        if (
            self.current_state == "mini_player"
            and not self._hard_locked
            and not self._share_ui_open
            and not self._is_dragging_active()
            and not self._menu_open
            and not getattr(self, '_dialog_open', False)
        ):
            state = ctypes.windll.user32.GetAsyncKeyState(0x01)
            if state & 0x8000:
                if not self._shape_contains_cursor():
                    self.state_changed_signal.emit("idle")
                    
        self.update()

    def animate_state_change(self, new_state):
        if new_state == "ready":
            self._warm_up([m for m in self.modules if self.is_module_enabled(m)])
            def _initial_show():
                if not (self.auto_hide_fullscreen and self._is_fullscreen_active()):
                    self.show()
                else:
                    self._hidden_for_fullscreen = True
            QTimer.singleShot(300, _initial_show)
            new_state = "idle"
            
        if new_state == "idle":
            self._pinned_expanded = False
            self._hard_locked = False
            self.current_slot = 0
            for mod in self.modules:
                if getattr(mod, 'lyrics_stage', False):
                    mod.lyrics_stage = False
                if getattr(mod, 'dragging_vol', False):
                    mod.dragging_vol = False
                if getattr(mod, 'dragging_bright', False):
                    mod.dragging_bright = False
                if getattr(mod, 'dragging_progress', False):
                    mod.dragging_progress = False
            if hasattr(self, 'cycle_list'):
                self.active_module = self.get_active_module()
            
        self.current_state = new_state
        
        if not self.active_module:
            return

        self._sync_layer()
        self._retarget_shape()

    def _sync_layer(self):
        """Make the painted content follow the active module and state, fading out what it replaces."""
        mod = self.active_module
        if mod is None:
            return
        is_idle = self.current_state == "idle"
        size = mod.get_idle_size() if is_idle else mod.get_expanded_size()
        if self._layer is not None and self._layer[:2] != (mod, is_idle):
            self._prev_layer = self._layer
            self._fade_start = time.perf_counter()
            if is_idle or self._layer[1]:
                self._slide_dir = 0  # Only module switches slide
        self._layer = (mod, is_idle, size)

    def _retarget_shape(self):
        if self._layer is None:
            return
        _mod, is_idle, (width, height) = self._layer
        merged = not is_idle and self.merge_top_on_expand
        if merged:
            width += int(EAR * 2)
        # Leave room for the overshoot and the largest top offset
        need_w, need_h = int(width * 1.06), int(height * 1.06) + self.y_pos
        if need_w > self.width() or need_h > self.height():
            self.resize(max(need_w, self.width()), max(need_h, self.height()))
            self._place_canvas()
        if not self._is_animating():
            self._last_frame_t = time.perf_counter()
        self._shape_w.target = float(width)
        self._shape_h.target = float(height)
        self._shape_y.target = 0.0 if merged else float(self.y_pos)
        self._notch.target = 1.0 if merged else 0.0
        if self._is_animating():
            self.timer.setInterval(self._frame_interval())
        self.update()

    def content_width(self) -> int:
        """Width the active module is laid out in, excluding the shoulders."""
        return self._layer[2][0] if self._layer else int(self._shape_w.target)

    def content_height(self) -> int:
        return self._layer[2][1] if self._layer else int(self._shape_h.target)

    def set_appearance_mode(self, mode: str):
        mode = "black" if str(mode).lower() == "black" else "glass"
        self.appearance_mode = mode
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        QSettings("IsleGlass", "Settings").setValue("appearance_mode", mode)
        self.update()

    @staticmethod
    def _build_island_path(w: float, h: float, ear: float, top_r: float, bottom_r: float, inset: float = 0.0) -> QPainterPath:
        """Outline of the island. With `ear` it flares into the screen edge; otherwise the top corners are round.

        The path is left open along the top edge when it flares, so a stroke shows no seam there.
        """
        k = 0.55228  # cubic Bezier circular arc approximation
        left, right, bottom = ear + inset, w - ear - inset, h - inset
        br = max(0.0, bottom_r - inset)
        path = QPainterPath()
        if ear > 0.0:
            path.moveTo(0.0, 0.0)
            path.cubicTo(ear * 0.58, 0.0, left, ear * 0.42, left, ear)
        else:
            tr = max(0.0, top_r - inset)
            path.moveTo(left + tr, inset)
            path.cubicTo(left + tr * (1.0 - k), inset, left, inset + tr * (1.0 - k), left, inset + tr)
        path.lineTo(left, bottom - br)
        path.cubicTo(left, bottom - br * (1.0 - k), left + br * (1.0 - k), bottom, left + br, bottom)
        path.lineTo(right - br, bottom)
        path.cubicTo(right - br * (1.0 - k), bottom, right, bottom - br * (1.0 - k), right, bottom - br)
        if ear > 0.0:
            path.lineTo(right, ear)
            path.cubicTo(right, ear * 0.42, w - ear * 0.58, 0.0, w, 0.0)
        else:
            path.lineTo(right, inset + tr)
            path.cubicTo(right, inset + tr * (1.0 - k), right - tr * (1.0 - k), inset, right - tr, inset)
            path.closeSubpath()
        return path

    def paintEvent(self, event):
        if self.active_module is not None:
            is_idle = self.current_state == "idle"
            if self._layer is None or self._layer[:2] != (self.active_module, is_idle):
                self._sync_layer()
                self._retarget_shape()

        blend = 1.0
        if self._prev_layer is not None:
            t = (time.perf_counter() - self._fade_start) / FADE_S
            if t >= 1.0:
                self._prev_layer = None
                self._slide_dir = 0
            else:
                blend = 1.0 - (1.0 - max(0.0, t)) ** 3

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shape = self._shape_rect()
        w, h = shape.width(), shape.height()
        painter.translate(shape.topLeft())

        # First half of the morph squares off the top corners, second half grows the shoulders
        notch_t = max(0.0, min(1.0, self._notch.value))
        pill = max(0.0, 1.0 - notch_t * 2.0)
        ear = min(EAR * max(0.0, notch_t * 2.0 - 1.0), h * 0.35)
        radius = min(w / 2.0, h / 2.0, 28.0)

        def outline(inset: float) -> QPainterPath:
            return self._build_island_path(w, h, ear, radius * pill, radius, inset)

        def mix(merged: float, floating: float) -> int:
            return int(round(merged + (floating - merged) * pill))

        fill_path = outline(0.0)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.appearance_mode == "black":
            # Sleek OLED Black Dynamic Island / Mac Notch
            bg_gradient = QLinearGradient(0, 0, 0, h)
            bg_gradient.setColorAt(0.0, QColor(mix(4, 14), mix(4, 14), mix(6, 18), 255))
            bg_gradient.setColorAt(0.35, QColor(5, 5, 8, 255))
            bg_gradient.setColorAt(1.0, QColor(2, 2, 4, 255))
            painter.fillPath(fill_path, QBrush(bg_gradient))

            # Subtle hairline border (fades out at y=0 in Mac notch mode; softly echoes media album accent when playing)
            rim = (255, 255, 255)
            mod = self.active_module
            if mod is not None and mod.__class__.__name__ == "MediaModule" and self.current_state == "mini_player":
                acc = mod.get_accent_color()
                if isinstance(acc, QColor) and acc.isValid():
                    amount = 0.38 * blend
                    rim = tuple(int(round(255 * (1.0 - amount) + c * amount)) for c in (acc.red(), acc.green(), acc.blue()))
            rim_grad = QLinearGradient(0, 0, 0, h)
            rim_grad.setColorAt(0.0, QColor(*rim, mix(0, 44)))
            rim_grad.setColorAt(0.14, QColor(*rim, mix(38, 44)))
            rim_grad.setColorAt(1.0, QColor(*rim, mix(48, 44)))
            painter.strokePath(outline(0.5), QPen(QBrush(rim_grad), 1.0))
        else:
            # Liquid Glass Background
            bg_gradient = QLinearGradient(0, 0, 0, h)
            bg_gradient.setColorAt(0.0, QColor(20, 20, 25, 80))
            bg_gradient.setColorAt(1.0, QColor(0, 0, 5, 140))
            painter.fillPath(fill_path, QBrush(bg_gradient))

            gloss_gradient = QLinearGradient(0, 0, 0, h)
            gloss_gradient.setColorAt(0.0, QColor(255, 255, 255, mix(45, 90)))
            gloss_gradient.setColorAt(0.3, QColor(255, 255, 255, 15))
            gloss_gradient.setColorAt(0.4, QColor(255, 255, 255, 0))
            gloss_gradient.setColorAt(0.8, QColor(255, 255, 255, 0))
            gloss_gradient.setColorAt(1.0, QColor(255, 255, 255, 50))
            painter.fillPath(fill_path, QBrush(gloss_gradient))

            pen_gradient = QLinearGradient(0, 0, 0, h)
            pen_gradient.setColorAt(0.0, QColor(255, 255, 255, mix(0, 180)))
            pen_gradient.setColorAt(0.16, QColor(255, 255, 255, 120))
            pen_gradient.setColorAt(0.5, QColor(255, 255, 255, 40))
            pen_gradient.setColorAt(1.0, QColor(255, 255, 255, 100))
            painter.strokePath(outline(1.0), QPen(QBrush(pen_gradient), 1.5))

        painter.setClipPath(fill_path)
        if self._prev_layer is not None:
            # The outgoing content leaves quickly so the two never read as a double image
            self._paint_layer(painter, self._prev_layer, max(0.0, 1.0 - blend * 1.6), -SWITCH_SLIDE * self._slide_dir * blend)
        if self._layer is not None:
            self._paint_layer(painter, self._layer, blend, SWITCH_SLIDE * self._slide_dir * (1.0 - blend))

        # Subtle bottom-center indicator bar when double-click hard-locked (matches active module / album accent)
        if self.current_state == "mini_player" and self._hard_locked and h >= 64:
            lock_col = self.active_module.get_accent_color() if self.active_module else None
            if not isinstance(lock_col, QColor) or not lock_col.isValid():
                lock_col = QColor(232, 236, 244)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(lock_col.red(), lock_col.green(), lock_col.blue(), 200))
            bar_w = 22.0
            painter.drawRoundedRect(QRectF((w - bar_w) / 2.0, h - 5.5, bar_w, 2.5), 1.25, 1.25)

    def _paint_layer(self, painter: QPainter, layer, opacity: float, dx: float):
        """Paint a module centred. Open panels zoom with the shape, so their edges are never cut off."""
        if opacity <= 0.0:
            return
        _mod, is_idle, (layer_w, _layer_h) = layer
        scale = 1.0
        if not is_idle:
            body_w = self._shape_w.value - 2.0 * EAR * self._notch.value
            scale = max(0.1, min(1.0, body_w / layer_w))
            if scale > 0.998:
                scale = 1.0
        painter.save()
        painter.translate((self._shape_w.value - layer_w * scale) / 2.0 + dx, 0)
        if self._is_animating():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.scale(scale, scale)
            painter.setOpacity(opacity)
            painter.drawPixmap(QPointF(0, 0), self._layer_snapshot(layer))
        else:
            self._paint_module(painter, layer)
        painter.restore()

    def _layer_snapshot(self, layer) -> QPixmap:
        """Picture of a module for the frames of an animation, where painting it anew is too slow."""
        now = time.perf_counter()
        cached = self._snapshots.get(layer[:2])
        if cached is not None:
            pixmap, taken, size = cached
            outgoing = layer is self._prev_layer
            if size == layer[2] and (outgoing or now - taken < SNAPSHOT_S):
                return pixmap
        dpr = self.devicePixelRatioF()
        pixmap = QPixmap(math.ceil(layer[2][0] * dpr), math.ceil(layer[2][1] * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_module(painter, layer)
        painter.end()
        self._snapshots[layer[:2]] = (pixmap, now, layer[2])
        return pixmap

    def _paint_module(self, painter: QPainter, layer):
        mod, is_idle, (layer_w, layer_h) = layer
        painter.save()
        try:
            rect = QRect(0, 0, layer_w, layer_h)
            if is_idle:
                mod.paint_idle(painter, rect, self.anim_step)
            else:
                mod.paint_expanded(painter, rect, self.anim_step)
        except Exception as exc:
            err_key = f"paint:{mod.__class__.__name__}"
            if err_key not in self._logged_ui_errors:
                self._logged_ui_errors.add(err_key)
                LOGGER.exception("Module paint error in %s: %s", mod.__class__.__name__, exc)
        finally:
            painter.restore()

    def _content_pos(self, event) -> tuple[float, float]:
        """Mouse position in the active module's own coordinates."""
        pos = event.position()
        return pos.x() - (self.width() - self.content_width()) / 2.0, pos.y() - self._shape_rect().top()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.show_context_menu(event.globalPosition().toPoint())
            return

        if event.button() == Qt.MouseButton.LeftButton:
            self._pinned_expanded = True
            if self.current_state == "idle":
                self.state_changed_signal.emit("mini_player")
                return
            
        if self.current_state == "mini_player":
            if self.active_module:
                self.active_module.on_mouse_press(*self._content_pos(event), self.current_state)

    def mouseMoveEvent(self, event):
        if self._shape_w.moving or self._shape_h.moving:
            return

        if self.active_module:
            self.active_module.on_mouse_move(*self._content_pos(event), self.current_state)

    def _get_shelf_module(self):
        return next(
            (m for m in self.modules if m.__class__.__name__ == "ShelfModule" and self.is_module_enabled(m)),
            None,
        )

    def _extract_local_drop_paths(self, mime_data) -> list[str]:
        if mime_data is None or not mime_data.hasUrls():
            return []
        return [u.toLocalFile() for u in mime_data.urls() if u.isLocalFile() and u.toLocalFile()]

    def dragEnterEvent(self, event):
        shelf = self._get_shelf_module()
        paths = self._extract_local_drop_paths(event.mimeData()) if shelf is not None else []
        if shelf is not None and paths:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            shelf.drag_hovering = True
            if shelf in self.cycle_list:
                self.current_slot = self.cycle_list.index(shelf)
            self.active_module = shelf
            self._pinned_expanded = True
            if self.current_state != "mini_player":
                self.state_changed_signal.emit("mini_player")
            else:
                self.animate_state_change("mini_player")
            return
        event.ignore()

    def dragMoveEvent(self, event):
        shelf = self._get_shelf_module()
        paths = self._extract_local_drop_paths(event.mimeData()) if shelf is not None else []
        if shelf is not None and paths:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            return
        event.ignore()

    def dragLeaveEvent(self, event):
        shelf = self._get_shelf_module()
        if shelf is not None and getattr(shelf, 'drag_hovering', False):
            shelf.drag_hovering = False
            self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        shelf = self._get_shelf_module()
        paths = self._extract_local_drop_paths(event.mimeData()) if shelf is not None else []
        if shelf is not None:
            shelf.drag_hovering = False
            if getattr(shelf, '_self_drag_active', False):
                shelf._dropped_on_self = True
        if shelf is not None and paths:
            shelf.add_paths(paths)
            self._pinned_expanded = True
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            return
        event.ignore()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.leave_timer.stop()
        if self.current_state == "idle":
            self.state_changed_signal.emit("mini_player")

    def _is_dragging_active(self) -> bool:
        mod = self.active_module
        return bool(
            mod and (
                getattr(mod, 'dragging_vol', False)
                or getattr(mod, 'dragging_bright', False)
                or getattr(mod, 'dragging_progress', False)
                or getattr(mod, '_self_drag_active', False)
            )
        )

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self.current_state == "mini_player":
            self.leave_timer.start()

    def _on_leave_timeout(self):
        if self._menu_open or getattr(self, '_dialog_open', False) or self._shape_contains_cursor():
            return
        if self.active_module:
            if (
                self._hard_locked
                or self._share_ui_open
                or self._pinned_expanded
                or self._is_dragging_active()
                or getattr(self.active_module, 'lyrics_stage', False)
            ):
                return
        if self.current_state == "mini_player":
            self.state_changed_signal.emit("idle")

    def mouseReleaseEvent(self, event):
        if self.active_module:
            self.active_module.on_mouse_release(*self._content_pos(event), self.current_state)

        if not self._hard_locked and not self._pinned_expanded and not self._shape_rect().contains(event.position()):
            if self.current_state == "mini_player":
                self.state_changed_signal.emit("idle")

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._hard_locked:
                self._hard_locked = False
                self._pinned_expanded = False
                self.state_changed_signal.emit("idle")
            else:
                self._hard_locked = True
                self._pinned_expanded = True
                if self.current_state != "mini_player":
                    self.state_changed_signal.emit("mini_player")
                else:
                    self.update()

    def wheelEvent(self, event):
        if self.current_state != "mini_player":
            return
            
        if not hasattr(self, 'cycle_list') or len(self.cycle_list) <= 1:
            return
            
        import time
        now = time.time()
        sens = getattr(self, 'scroll_sensitivity', 37)
        delay_threshold = 0.02 + (100 - sens) * 0.0036
        if hasattr(self, 'last_scroll_time') and now - self.last_scroll_time < delay_threshold:
            return
        self.last_scroll_time = now
            
        delta = event.angleDelta().y()
        if delta > 0:
            self.current_slot = (getattr(self, 'current_slot', 0) - 1) % len(self.cycle_list)
            self._slide_dir = -1
        elif delta < 0:
            self.current_slot = (getattr(self, 'current_slot', 0) + 1) % len(self.cycle_list)
            self._slide_dir = 1
            
        self.reset_inactivity_timer()
        self.active_module = self.get_active_module()
        self.animate_state_change(self.current_state)

    def reset_inactivity_timer(self):
        if not hasattr(self, 'inactivity_timer'):
            self.inactivity_timer = QTimer(self)
            self.inactivity_timer.timeout.connect(self.on_inactivity_timeout)
        self.inactivity_timer.start(10000)
        
    def on_inactivity_timeout(self):
        if self._hard_locked or self._pinned_expanded or self._is_dragging_active():
            self.reset_inactivity_timer()
            return
        if getattr(self, 'current_slot', 0) != 0:
            self.current_slot = 0
            if self.current_state == "mini_player":
                self.state_changed_signal.emit("idle")
            else:
                self.active_module = self.get_active_module()
                self.animate_state_change("idle")

    def show_context_menu(self, pos):
        # pyrefly: ignore [missing-import]
        from PySide6.QtWidgets import QMenu, QWidgetAction, QSlider, QWidget, QHBoxLayout
        # pyrefly: ignore [missing-import]
        from PySide6.QtGui import QAction
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import Qt

        glass_style = '''
            QMenu {
                background-color: rgba(10, 10, 12, 0.92);
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 16px;
                padding: 6px;
            }
            QMenu::item {
                color: #FFFFFF;
                padding: 10px 22px;
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
                font-weight: 500;
                border-radius: 10px;
                margin: 2px 2px;
            }
            QMenu::item:selected {
                background-color: rgba(255, 255, 255, 0.15);
                color: #FFFFFF;
            }
            QMenu::separator {
                height: 1px;
                background-color: rgba(255, 255, 255, 0.12);
                margin: 6px 8px;
            }
        '''

        menu = QMenu(self)
        menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu.setStyleSheet(glass_style)

        sens_menu = QMenu("Sensitivity", self)
        sens_menu.setWindowFlags(sens_menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        sens_menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        sens_menu.setStyleSheet(glass_style)
        
        sens_action = QWidgetAction(self)
        sens_widget = QWidget()
        sens_layout = QHBoxLayout(sens_widget)
        sens_layout.setContentsMargins(12, 6, 12, 6)
        
        sens_slider = QSlider(Qt.Orientation.Horizontal)
        sens_slider.setRange(25, 50)
        sens_slider.setMinimumWidth(120)
        sens_slider.setValue(getattr(self, 'scroll_sensitivity', 37))
        sens_slider.setStyleSheet('''
            QSlider::groove:horizontal { border-radius: 3px; height: 6px; background: rgba(255, 255, 255, 0.2); }
            QSlider::handle:horizontal { background: #FFFFFF; width: 14px; height: 14px; margin: -4px 0; border-radius: 7px; }
            QSlider::sub-page:horizontal { background: rgba(255, 255, 255, 0.8); border-radius: 3px; }
        ''')
        
        def on_sens_changed(val):
            self.scroll_sensitivity = val
            # pyrefly: ignore [missing-import]
            from PySide6.QtCore import QSettings
            QSettings("IsleGlass", "Settings").setValue("scroll_sensitivity", val)
            
        sens_slider.valueChanged.connect(on_sens_changed)
        
        sens_layout.addWidget(sens_slider)
        sens_action.setDefaultWidget(sens_widget)
        sens_menu.addAction(sens_action)
        
        menu.addMenu(sens_menu)

        # Appearance mode: Glass or Black
        # pyrefly: ignore [missing-import]
        from PySide6.QtGui import QActionGroup
        menu.addSeparator()
        mode_group = QActionGroup(menu)
        mode_group.setExclusive(True)

        glass_action = QAction("Glass", self)
        glass_action.setCheckable(True)
        glass_action.setChecked(getattr(self, 'appearance_mode', 'glass') == "glass")
        glass_action.triggered.connect(lambda: self.set_appearance_mode("glass"))

        black_action = QAction("Black", self)
        black_action.setCheckable(True)
        black_action.setChecked(getattr(self, 'appearance_mode', 'glass') == "black")
        black_action.triggered.connect(lambda: self.set_appearance_mode("black"))

        mode_group.addAction(glass_action)
        mode_group.addAction(black_action)
        menu.addAction(glass_action)
        menu.addAction(black_action)
        menu.addSeparator()

        media_mod = next((m for m in self.modules if m.__class__.__name__ == 'MediaModule'), None)
        if media_mod is not None and hasattr(media_mod, 'set_live_lyrics_enabled'):
            lyrics_action = QAction("Live Lyrics in Island", self)
            lyrics_action.setCheckable(True)
            lyrics_action.setChecked(bool(getattr(media_mod, 'live_lyrics_enabled', True)))
            lyrics_action.triggered.connect(lambda checked: media_mod.set_live_lyrics_enabled(checked))
            menu.addAction(lyrics_action)

        fs_action = QAction("Auto-hide in Fullscreen", self)
        fs_action.setCheckable(True)
        fs_action.setChecked(bool(getattr(self, 'auto_hide_fullscreen', True)))
        fs_action.triggered.connect(lambda checked: self.set_auto_hide_fullscreen(checked))
        menu.addAction(fs_action)

        notch_action = QAction("Merge to Top (Mac Notch)", self)
        notch_action.setCheckable(True)
        notch_action.setChecked(bool(getattr(self, 'merge_top_on_expand', True)))
        notch_action.triggered.connect(lambda checked: self.set_merge_top_on_expand(checked))
        menu.addAction(notch_action)

        menu.addSeparator()
        settings_action = QAction("Settings…", self)
        settings_action.triggered.connect(self.open_settings_dialog)
        menu.addAction(settings_action)

        logs_action = QAction("Open Logs Folder", self)
        logs_action.triggered.connect(self.open_logs_folder)
        menu.addAction(logs_action)

        menu.addSeparator()
        quit_action = QAction("Quit", self)
        quit_action.triggered.connect(self.quit_app)
        
        uninstall_action = QAction("Uninstall", self)
        uninstall_action.triggered.connect(self.uninstall_app)
        
        menu.addAction(quit_action)
        menu.addAction(uninstall_action)
        self._menu_open = True
        try:
            menu.exec(pos)
        finally:
            self._menu_open = False
            if self.current_state == "mini_player":
                self.leave_timer.start()

    def _position_dialog_below_island(self, dialog, *, force_size: bool = False):
        """Ensure dialogs always sit in the foreground above IsleGlass and clear below the island."""
        from PySide6.QtCore import Qt
        dialog.setWindowFlags(dialog.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        if force_size:
            dialog.adjustSize()
        scr = self._get_target_screen() or QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)
        vis = self.visible_geometry()

        dw = max(dialog.width(), dialog.sizeHint().width(), 320)
        dh = max(dialog.height(), dialog.sizeHint().height(), 120)
        if dialog.maximumHeight() < 16777215:
            dh = min(dh, dialog.maximumHeight())

        tx = max(avail.left() + 8, min(vis.center().x() - dw // 2, avail.right() - dw - 8))
        below_y = vis.bottom() + 18
        if below_y + dh <= avail.bottom() - 8:
            ty = below_y
        else:
            ty = max(avail.top() + 8, avail.bottom() - dh - 12)
        dialog.move(tx, ty)

    @staticmethod
    def _bring_dialog_to_front(dialog):
        try:
            dialog.raise_()
            dialog.activateWindow()
            hwnd = int(dialog.winId())
            if hwnd:
                HWND_TOPMOST = wintypes.HWND(-1)
                SWP_NOMOVE = 0x0002
                SWP_NOSIZE = 0x0001
                SWP_SHOWWINDOW = 0x0040
                ctypes.windll.user32.SetWindowPos(
                    wintypes.HWND(hwnd),
                    HWND_TOPMOST,
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW,
                )
                ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(hwnd))
        except Exception:
            pass

    def open_settings_dialog(self):
        from PySide6.QtCore import QTimer
        from core.settings_dialog import IsleGlassSettingsDialog
        if self._settings_dialog is None:
            self._settings_dialog = IsleGlassSettingsDialog(self, parent=None)
        self._position_dialog_below_island(self._settings_dialog)
        self._settings_dialog.show()
        self._bring_dialog_to_front(self._settings_dialog)
        QTimer.singleShot(0, lambda: self._settings_dialog and self._bring_dialog_to_front(self._settings_dialog))

    def open_logs_folder(self):
        try:
            from core.logging_setup import get_log_dir
            os.startfile(str(get_log_dir()))
        except Exception as exc:
            LOGGER.warning("Failed to open logs folder: %s", exc)

    def reposition_to_top_center(self):
        try:
            self._place_canvas()
            self._retarget_shape()
        except Exception as exc:
            LOGGER.warning("Reposition failed: %s", exc)

    def _exec_foreground_box(self, box) -> int:
        from PySide6.QtCore import QTimer
        self._position_dialog_below_island(box, force_size=True)
        QTimer.singleShot(
            0,
            lambda: (self._position_dialog_below_island(box, force_size=True), self._bring_dialog_to_front(box)),
        )
        return box.exec()

    def uninstall_app(self):
        import subprocess
        # pyrefly: ignore [missing-import]
        from PySide6.QtWidgets import QMessageBox

        self._dialog_open = True
        try:
            box = QMessageBox(None)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Uninstall IsleGlass")
            box.setText("Are you sure you want to uninstall?")
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.setDefaultButton(QMessageBox.StandardButton.No)
            if self._exec_foreground_box(box) == QMessageBox.StandardButton.Yes:
                try:
                    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE) as key:
                        winreg.DeleteValue(key, "IsleGlass")
                except Exception:
                    pass

                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\IsleGlass")
                except Exception:
                    pass

                appdata = os.getenv('APPDATA')
                if appdata:
                    install_dir = os.path.normpath(os.path.join(appdata, 'IsleGlass'))
                    expected_dir = os.path.normpath(os.path.abspath(os.path.join(appdata, 'IsleGlass')))
                    if os.path.normcase(os.path.abspath(install_dir)) == os.path.normcase(expected_dir) and os.path.exists(install_dir):
                        subprocess.Popen(
                            ["cmd.exe", "/c", f'ping 127.0.0.1 -n 3 > nul & rmdir /s /q "{install_dir}"'],
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                        )

                done_box = QMessageBox(None)
                done_box.setIcon(QMessageBox.Icon.Information)
                done_box.setWindowTitle("Uninstalled")
                done_box.setText("IsleGlass has been uninstalled successfully.")
                done_box.setStandardButtons(QMessageBox.StandardButton.Ok)
                self._exec_foreground_box(done_box)
                self.quit_app()
        finally:
            self._dialog_open = False
