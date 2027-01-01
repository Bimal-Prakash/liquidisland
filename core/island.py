import logging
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
from PySide6.QtCore import Qt, QTimer, Signal, QPropertyAnimation, QVariantAnimation, QRect, QRectF, QPoint, QEasingCurve
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QLinearGradient, QCursor, QPainterPath

LOGGER = logging.getLogger("isleglass.island")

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
        self.height_ = 36
        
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
        self._share_ui_open = False
        self._pinned_expanded = False
        self._hard_locked = False
        self._notch_t = 0.0
        self._notch_anim = None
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
        self.setGeometry(self.center_x - 69, screen_geo.top() + self.y_pos, 138, self.height_)

        # Animation state
        self.anim_step = 0
        self._logged_ui_errors: set[str] = set()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_animation)
        self.timer.start(16)
        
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
                if not (hasattr(self, 'geom_anim') and self.geom_anim.state() == QPropertyAnimation.State.Running):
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
        ):
            state = ctypes.windll.user32.GetAsyncKeyState(0x01)
            if state & 0x8000:
                cursor_pos = QCursor.pos()
                if not self.geometry().contains(cursor_pos):
                    self.state_changed_signal.emit("idle")
                    
        self.update()

    def animate_state_change(self, new_state):
        if hasattr(self, 'geom_anim') and self.geom_anim.state() == QPropertyAnimation.State.Running:
            self.geom_anim.stop()
        if self._notch_anim is not None and self._notch_anim.state() == QVariantAnimation.State.Running:
            self._notch_anim.stop()

        if new_state == "ready":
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

        merge_active = (new_state == "mini_player") and getattr(self, 'merge_top_on_expand', True)
        target_notch_t = 1.0 if merge_active else 0.0
        ear_pad = 14 if merge_active else 0

        if new_state == "idle":
            target_width, target_height = self.active_module.get_idle_size()
        else: # mini_player
            mod_w, target_height = self.active_module.get_expanded_size()
            target_width = mod_w + (ear_pad * 2)
            
        scr = self._get_target_screen() or QApplication.primaryScreen()
        screen_geo = scr.availableGeometry() if scr else QRect(0, 0, 1920, 1080)
        full_geo = scr.geometry() if scr else QRect(0, 0, 1920, 1080)
        self.center_x = full_geo.left() + (full_geo.width() // 2)
        target_x = max(full_geo.left(), min(self.center_x - (target_width // 2), full_geo.right() - target_width + 1))
        if merge_active:
            target_y = full_geo.top()
        else:
            target_y = max(full_geo.top(), min(full_geo.top() + self.y_pos, screen_geo.bottom() - target_height + 1))
        
        self.geom_anim = QPropertyAnimation(self, b"geometry")
        self.geom_anim.setDuration(250)
        self.geom_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.geom_anim.setStartValue(self.geometry())
        self.geom_anim.setEndValue(QRect(target_x, target_y, target_width, target_height))
        self.geom_anim.start()

        self._notch_anim = QVariantAnimation(self)
        self._notch_anim.setDuration(250)
        self._notch_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._notch_anim.setStartValue(float(self._notch_t))
        self._notch_anim.setEndValue(float(target_notch_t))
        self._notch_anim.valueChanged.connect(lambda v: setattr(self, '_notch_t', float(v)))
        self._notch_anim.start()

    def _get_corner_radius(self, rect: QRect) -> float:
        max_r = min(rect.width(), rect.height()) / 2.0
        if self.current_state == "idle":
            return max_r
        # True Dynamic Island rounded-rectangle radius (never a giant oval pill when expanded)
        if getattr(self.active_module, 'lyrics_stage', False):
            return min(max_r, 30.0)
        return min(max_r, 28.0)

    def set_appearance_mode(self, mode: str):
        mode = "black" if str(mode).lower() == "black" else "glass"
        self.appearance_mode = mode
        # pyrefly: ignore [missing-import]
        from PySide6.QtCore import QSettings
        QSettings("IsleGlass", "Settings").setValue("appearance_mode", mode)
        self.update()

    @staticmethod
    def _build_mac_notch_paths(rect_f: QRectF, ear_r: float, bottom_r: float) -> tuple[QPainterPath, QPainterPath]:
        """Build MacBook-style notch fill path (top flush at y=0 with concave ears) and open rim path."""
        w = rect_f.width()
        h = rect_f.height()
        ear = max(2.0, min(ear_r, (w - 20.0) / 2.0, h * 0.35))
        br = max(2.0, min(bottom_r, (w - ear * 2.0) / 2.0, h - ear - 2.0))
        k = 0.55228  # cubic Bezier circular arc approximation

        fill = QPainterPath()
        fill.moveTo(0.0, 0.0)
        fill.cubicTo(ear * 0.58, 0.0, ear, ear * 0.42, ear, ear)
        fill.lineTo(ear, h - br)
        fill.cubicTo(ear, h - br * (1.0 - k), ear + br * (1.0 - k), h, ear + br, h)
        fill.lineTo(w - ear - br, h)
        fill.cubicTo(w - ear - br * (1.0 - k), h, w - ear, h - br * (1.0 - k), w - ear, h - br)
        fill.lineTo(w - ear, ear)
        fill.cubicTo(w - ear, ear * 0.42, w - ear * 0.58, 0.0, w, 0.0)
        fill.closeSubpath()

        # Open rim stroke (no line across top edge y=0 so it merges cleanly into display top)
        ins = 0.75
        hb = h - ins
        br_i = max(1.5, br - ins)
        rim = QPainterPath()
        rim.moveTo(0.5, ins)
        rim.cubicTo(ear * 0.58, ins, ear + ins, ear * 0.42, ear + ins, ear)
        rim.lineTo(ear + ins, hb - br_i)
        rim.cubicTo(ear + ins, hb - br_i * (1.0 - k), ear + ins + br_i * (1.0 - k), hb, ear + ins + br_i, hb)
        rim.lineTo(w - ear - ins - br_i, hb)
        rim.cubicTo(w - ear - ins - br_i * (1.0 - k), hb, w - ear - ins, hb - br_i * (1.0 - k), w - ear - ins, hb - br_i)
        rim.lineTo(w - ear - ins, ear)
        rim.cubicTo(w - ear - ins, ear * 0.42, w - ear * 0.58, ins, w - 0.5, ins)
        return fill, rim

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        radius = self._get_corner_radius(rect)
        rect_f = QRectF(rect)
        notch_t = max(0.0, min(1.0, float(getattr(self, '_notch_t', 0.0))))
        use_notch = notch_t > 0.02
        ear = 14.0 * notch_t
        if use_notch:
            fill_path, rim_path = self._build_mac_notch_paths(rect_f, ear, radius)
        else:
            fill_path = QPainterPath()
            fill_path.addRoundedRect(rect_f, radius, radius)
            rim_path = None
        
        if getattr(self, 'appearance_mode', 'glass') == "black":
            # Sleek OLED Black Dynamic Island / Mac Notch
            bg_gradient = QLinearGradient(0, 0, 0, rect.height())
            bg_gradient.setColorAt(0.0, QColor(4, 4, 6, 255) if use_notch else QColor(14, 14, 18, 255))
            bg_gradient.setColorAt(0.35, QColor(5, 5, 8, 255))
            bg_gradient.setColorAt(1.0, QColor(2, 2, 4, 255))
            painter.setBrush(QBrush(bg_gradient))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(fill_path)

            # Subtle hairline border (fades out at y=0 in Mac notch mode; softly echoes media album accent when playing)
            rim_base = QColor(255, 255, 255)
            mod = self.active_module
            if mod is not None and mod.__class__.__name__ == "MediaModule" and self.current_state == "mini_player":
                m_acc = mod.get_accent_color() if hasattr(mod, 'get_accent_color') else None
                if isinstance(m_acc, QColor) and m_acc.isValid():
                    rim_base = QColor(
                        int(round(255 * 0.62 + m_acc.red() * 0.38)),
                        int(round(255 * 0.62 + m_acc.green() * 0.38)),
                        int(round(255 * 0.62 + m_acc.blue() * 0.38)),
                    )

            painter.setBrush(Qt.BrushStyle.NoBrush)
            if use_notch and rim_path is not None:
                rim_grad = QLinearGradient(0, 0, 0, rect.height())
                rim_grad.setColorAt(0.0, QColor(rim_base.red(), rim_base.green(), rim_base.blue(), 0))
                rim_grad.setColorAt(0.14, QColor(rim_base.red(), rim_base.green(), rim_base.blue(), 38))
                rim_grad.setColorAt(1.0, QColor(rim_base.red(), rim_base.green(), rim_base.blue(), 48))
                painter.setPen(QPen(QBrush(rim_grad), 1.0))
                painter.drawPath(rim_path)
            else:
                painter.setPen(QPen(QColor(rim_base.red(), rim_base.green(), rim_base.blue(), 44), 1.0))
                painter.drawRoundedRect(rect_f.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        else:
            # Liquid Glass Background
            bg_gradient = QLinearGradient(0, 0, 0, rect.height())
            bg_gradient.setColorAt(0.0, QColor(20, 20, 25, 80))
            bg_gradient.setColorAt(1.0, QColor(0, 0, 5, 140))
            painter.setBrush(QBrush(bg_gradient))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(fill_path)
            
            gloss_gradient = QLinearGradient(0, 0, 0, rect.height())
            gloss_gradient.setColorAt(0.0, QColor(255, 255, 255, 45 if use_notch else 90))
            gloss_gradient.setColorAt(0.3, QColor(255, 255, 255, 15))
            gloss_gradient.setColorAt(0.4, QColor(255, 255, 255, 0))
            gloss_gradient.setColorAt(0.8, QColor(255, 255, 255, 0))
            gloss_gradient.setColorAt(1.0, QColor(255, 255, 255, 50))
            painter.setBrush(QBrush(gloss_gradient))
            painter.drawPath(fill_path)
            
            pen_gradient = QLinearGradient(0, 0, 0, rect.height())
            pen_gradient.setColorAt(0.0, QColor(255, 255, 255, 0 if use_notch else 180))
            pen_gradient.setColorAt(0.16, QColor(255, 255, 255, 120))
            pen_gradient.setColorAt(0.5, QColor(255, 255, 255, 40))
            pen_gradient.setColorAt(1.0, QColor(255, 255, 255, 100))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QBrush(pen_gradient), 1.5))
            if use_notch and rim_path is not None:
                painter.drawPath(rim_path)
            else:
                painter.drawRoundedRect(rect_f.adjusted(1.0, 1.0, -1.0, -1.0), radius, radius)
        
        painter.setClipPath(fill_path)

        ear_offset = int(round(ear))
        content_w = max(40, rect.width() - (ear_offset * 2))
        content_rect = QRect(0, 0, content_w, rect.height())

        painter.save()
        if ear_offset:
            painter.translate(ear_offset, 0)

        if self.active_module:
            painter.save()
            try:
                if self.current_state == "idle":
                    self.active_module.paint_idle(painter, content_rect, self.anim_step)
                else:
                    self.active_module.paint_expanded(painter, content_rect, self.anim_step)
            except Exception as exc:
                err_key = f"paint:{self.active_module.__class__.__name__}"
                if err_key not in self._logged_ui_errors:
                    self._logged_ui_errors.add(err_key)
                    LOGGER.exception("Module paint error in %s: %s", self.active_module.__class__.__name__, exc)
            finally:
                painter.restore()

        # Subtle bottom-center indicator bar when double-click hard-locked (matches active module / album accent)
        if self.current_state == "mini_player" and getattr(self, '_hard_locked', False) and rect.height() >= 64:
            lock_col = None
            if self.active_module and hasattr(self.active_module, 'get_accent_color'):
                lock_col = self.active_module.get_accent_color()
            if not isinstance(lock_col, QColor) or not lock_col.isValid():
                lock_col = QColor(232, 236, 244)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(lock_col.red(), lock_col.green(), lock_col.blue(), 200))
            bar_w = 22.0
            painter.drawRoundedRect(
                QRectF((content_rect.width() - bar_w) / 2.0, rect.height() - 5.5, bar_w, 2.5),
                1.25,
                1.25,
            )

        painter.restore()

    def _content_x(self, x: float) -> float:
        ear_offset = int(round(14.0 * max(0.0, float(getattr(self, '_notch_t', 0.0)))))
        return x - ear_offset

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
                self.active_module.on_mouse_press(self._content_x(event.position().x()), event.position().y(), self.current_state)

    def mouseMoveEvent(self, event):
        if hasattr(self, 'geom_anim') and self.geom_anim.state() == QPropertyAnimation.State.Running:
            return
                
        if self.active_module:
            self.active_module.on_mouse_move(self._content_x(event.position().x()), event.position().y(), self.current_state)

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
            self.active_module.on_mouse_release(self._content_x(event.position().x()), event.position().y(), self.current_state)

        if not self._hard_locked and not self._pinned_expanded and not self.rect().contains(event.position().toPoint()):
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
        elif delta < 0:
            self.current_slot = (getattr(self, 'current_slot', 0) + 1) % len(self.cycle_list)
            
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
        menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu.setStyleSheet(glass_style)

        sens_menu = QMenu("Sensitivity", self)
        sens_menu.setWindowFlags(sens_menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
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

    def open_settings_dialog(self):
        from core.settings_dialog import IsleGlassSettingsDialog
        if self._settings_dialog is None:
            self._settings_dialog = IsleGlassSettingsDialog(self)
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def open_logs_folder(self):
        try:
            from core.logging_setup import get_log_dir
            os.startfile(str(get_log_dir()))
        except Exception as exc:
            LOGGER.warning("Failed to open logs folder: %s", exc)

    def reposition_to_top_center(self):
        try:
            screen = self._get_target_screen_geometry()
            self.center_x = screen.left() + (screen.width() // 2)
            current_w = self.width()
            merge_active = (self.current_state == "mini_player") and getattr(self, 'merge_top_on_expand', True)
            y_target = screen.top() if merge_active else (screen.top() + self.y_pos)
            self.move(self.center_x - current_w // 2, y_target)
        except Exception as exc:
            LOGGER.warning("Reposition failed: %s", exc)

    def uninstall_app(self):
        import subprocess
        # pyrefly: ignore [missing-import]
        from PySide6.QtWidgets import QMessageBox
        reply = QMessageBox.question(self, "Uninstall IsleGlass", "Are you sure you want to uninstall?",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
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
                
            QMessageBox.information(self, "Uninstalled", "IsleGlass has been uninstalled successfully.")
            self.quit_app()
