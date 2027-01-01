import ctypes
from ctypes import wintypes
import math
import os
import threading
import time
import uuid

# pyrefly: ignore [missing-import]
from PySide6.QtGui import QPainter, QColor, QFont, QPen, QBrush, QPainterPath, QLinearGradient, QRadialGradient
# pyrefly: ignore [missing-import]
from PySide6.QtCore import QRect, QRectF, Qt, QPoint, QPointF
from core.module import BaseModule


# ── Windows Core Audio (direct COM via ole32, pycaw-version-independent) ─────
_CLSID_MMDEVENUM = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_IMMDEVENUM = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_IID_IAUDIOENDPOINTVOLUME = "{5CDF2C82-841E-4546-9722-0CF74078229A}"
_CLSCTX_ALL = 23


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _PHYSICAL_MONITOR(ctypes.Structure):
    _fields_ = [
        ("hPhysicalMonitor", wintypes.HANDLE),
        ("szPhysicalMonitorDescription", wintypes.WCHAR * 128),
    ]


_GUID_VIDEO_SUBGROUP = _GUID(
    0x7516B95F,
    0xF776,
    0x4464,
    (ctypes.c_ubyte * 8)(0x8C, 0x53, 0x06, 0x16, 0x7F, 0x40, 0xCC, 0x99),
)
_GUID_VIDEO_BRIGHTNESS = _GUID(
    0xADED5E82,
    0xB909,
    0x4619,
    (ctypes.c_ubyte * 8)(0x99, 0x49, 0xF5, 0xD7, 0x1D, 0xAC, 0x0B, 0xCB),
)


def _com_method(ptr_val: int, vtable_index: int, restype, *argtypes):
    vtable = ctypes.cast(ptr_val, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtable[vtable_index])


def _com_release(ptr_val: int) -> None:
    if ptr_val:
        try:
            _com_method(ptr_val, 2, ctypes.c_ulong)(ptr_val)
        except Exception:
            pass


def _with_audio_endpoint(fn):
    """Execute `fn(IAudioEndpointVolume_ptr)` on the active default Windows audio output device."""
    if os.name != "nt":
        raise RuntimeError("Windows Core Audio is only supported on Windows.")

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    hr_init = ole32.CoInitializeEx(None, 0x0)
    did_init = hr_init in (0, 1)

    enumerator = ctypes.c_void_p()
    device = ctypes.c_void_p()
    endpoint = ctypes.c_void_p()

    clsid_enum = _GUID.from_str(_CLSID_MMDEVENUM)
    iid_enum = _GUID.from_str(_IID_IMMDEVENUM)
    iid_ep = _GUID.from_str(_IID_IAUDIOENDPOINTVOLUME)

    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long

    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid_enum),
            None,
            _CLSCTX_ALL,
            ctypes.byref(iid_enum),
            ctypes.byref(enumerator),
        )
        if hr < 0 or not enumerator.value:
            raise RuntimeError(f"CoCreateInstance(MMDeviceEnumerator) failed (0x{hr & 0xFFFFFFFF:08x})")

        # IMMDeviceEnumerator::GetDefaultAudioEndpoint (vtable slot 4): eRender=0, eMultimedia=1
        hr = _com_method(
            enumerator.value,
            4,
            ctypes.c_long,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )(enumerator.value, 0, 1, ctypes.byref(device))
        if hr < 0 or not device.value:
            raise RuntimeError(f"GetDefaultAudioEndpoint failed (0x{hr & 0xFFFFFFFF:08x})")

        # IMMDevice::Activate (vtable slot 3)
        hr = _com_method(
            device.value,
            3,
            ctypes.c_long,
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(device.value, ctypes.byref(iid_ep), _CLSCTX_ALL, None, ctypes.byref(endpoint))
        if hr < 0 or not endpoint.value:
            raise RuntimeError(f"IMMDevice::Activate(IAudioEndpointVolume) failed (0x{hr & 0xFFFFFFFF:08x})")

        return fn(endpoint.value)
    finally:
        _com_release(endpoint.value or 0)
        _com_release(device.value or 0)
        _com_release(enumerator.value or 0)
        if did_init:
            ole32.CoUninitialize()


def _read_audio_state() -> tuple[float, bool]:
    def _read(ep_ptr: int) -> tuple[float, bool]:
        scalar = ctypes.c_float()
        hr = _com_method(ep_ptr, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(ep_ptr, ctypes.byref(scalar))
        if hr < 0:
            raise RuntimeError("GetMasterVolumeLevelScalar failed")

        muted = wintypes.BOOL()
        hr = _com_method(ep_ptr, 15, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))(ep_ptr, ctypes.byref(muted))
        if hr < 0:
            raise RuntimeError("GetMute failed")

        return max(0.0, min(1.0, float(scalar.value))), bool(muted.value)

    return _with_audio_endpoint(_read)


def _write_audio_state(scalar: float | None = None, mute: bool | None = None) -> tuple[float, bool]:
    def _apply(ep_ptr: int) -> tuple[float, bool]:
        if scalar is not None:
            clamped = max(0.0, min(1.0, float(scalar)))
            hr = _com_method(ep_ptr, 7, ctypes.c_long, ctypes.c_float, ctypes.c_void_p)(
                ep_ptr, ctypes.c_float(clamped), None
            )
            if hr < 0:
                raise RuntimeError("SetMasterVolumeLevelScalar failed")
            # Auto-unmute when dragging volume up from 0/muted
            if mute is None and clamped > 0.005:
                _com_method(ep_ptr, 14, ctypes.c_long, wintypes.BOOL, ctypes.c_void_p)(
                    ep_ptr, wintypes.BOOL(0), None
                )
        if mute is not None:
            hr = _com_method(ep_ptr, 14, ctypes.c_long, wintypes.BOOL, ctypes.c_void_p)(
                ep_ptr, wintypes.BOOL(1 if mute else 0), None
            )
            if hr < 0:
                raise RuntimeError("SetMute failed")

        # Return fresh state from endpoint
        cur_s = ctypes.c_float()
        cur_m = wintypes.BOOL()
        _com_method(ep_ptr, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(ep_ptr, ctypes.byref(cur_s))
        _com_method(ep_ptr, 15, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))(ep_ptr, ctypes.byref(cur_m))
        return max(0.0, min(1.0, float(cur_s.value))), bool(cur_m.value)

    return _with_audio_endpoint(_apply)


# ── Windows Display Brightness (WMI + powrprof + dxva2 DDC/CI + sbc fallback) ─
def _sync_power_scheme_brightness(pct: int) -> None:
    if os.name != "nt":
        return
    clamped = max(0, min(100, int(pct)))
    try:
        powrprof = ctypes.WinDLL("powrprof")
        kernel32 = ctypes.WinDLL("kernel32")
    except Exception:
        return

    p_scheme = ctypes.POINTER(_GUID)()
    try:
        if powrprof.PowerGetActiveScheme(None, ctypes.byref(p_scheme)) != 0 or not p_scheme:
            return
        powrprof.PowerWriteACValueIndex(
            None, p_scheme, ctypes.byref(_GUID_VIDEO_SUBGROUP), ctypes.byref(_GUID_VIDEO_BRIGHTNESS), wintypes.DWORD(clamped)
        )
        powrprof.PowerWriteDCValueIndex(
            None, p_scheme, ctypes.byref(_GUID_VIDEO_SUBGROUP), ctypes.byref(_GUID_VIDEO_BRIGHTNESS), wintypes.DWORD(clamped)
        )
    except Exception:
        pass
    finally:
        if p_scheme:
            try:
                kernel32.LocalFree(p_scheme)
            except Exception:
                pass


def _wmi_get_brightness() -> int | None:
    try:
        import pythoncom
        import win32com.client
    except Exception:
        return None

    def _read() -> int | None:
        wmi = win32com.client.GetObject(r"winmgmts:\\.\root\wmi")
        items = list(wmi.InstancesOf("WmiMonitorBrightness"))
        if items:
            return int(items[0].CurrentBrightness)
        return None

    pythoncom.CoInitialize()
    try:
        return _read()
    except Exception:
        return None
    finally:
        pythoncom.CoUninitialize()


def _wmi_set_brightness(pct: int) -> bool:
    try:
        import pythoncom
        import win32com.client
    except Exception:
        return False

    clamped = max(0, min(100, int(pct)))
    _sync_power_scheme_brightness(clamped)

    def _exec() -> bool:
        wmi = win32com.client.GetObject(r"winmgmts:\\.\root\wmi")
        methods = list(wmi.InstancesOf("WmiMonitorBrightnessMethods"))
        if not methods:
            return False
        for inst in methods:
            in_params = inst.Methods_("WmiSetBrightness").InParameters.SpawnInstance_()
            in_params.Timeout = 0
            in_params.Brightness = clamped
            inst.ExecMethod_("WmiSetBrightness", in_params)
        return True

    pythoncom.CoInitialize()
    try:
        return _exec()
    except Exception:
        return False
    finally:
        pythoncom.CoUninitialize()


def _dxva2_brightness(new_pct: int | None = None) -> int | None:
    if os.name != "nt":
        return None
    try:
        user32 = ctypes.windll.user32
        dxva2 = ctypes.WinDLL("dxva2")
    except Exception:
        return None

    hmon = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)
    if not hmon:
        return None

    count = wintypes.DWORD()
    if not dxva2.GetNumberOfPhysicalMonitorsFromHMONITOR(hmon, ctypes.byref(count)) or count.value <= 0:
        return None

    arr = (_PHYSICAL_MONITOR * count.value)()
    if not dxva2.GetPhysicalMonitorsFromHMONITOR(hmon, count.value, arr):
        return None

    try:
        hphys = arr[0].hPhysicalMonitor
        min_b, cur_b, max_b = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
        if not dxva2.GetMonitorBrightness(hphys, ctypes.byref(min_b), ctypes.byref(cur_b), ctypes.byref(max_b)):
            return None
        span = max(1, int(max_b.value) - int(min_b.value))
        if new_pct is None:
            pct = ((int(cur_b.value) - int(min_b.value)) / float(span)) * 100.0
            return max(0, min(100, int(round(pct))))
        clamped = max(0, min(100, int(new_pct)))
        raw = int(round(int(min_b.value) + (clamped / 100.0) * span))
        if not dxva2.SetMonitorBrightness(hphys, wintypes.DWORD(raw)):
            return None
        return clamped
    except Exception:
        return None
    finally:
        try:
            dxva2.DestroyPhysicalMonitors(count.value, arr)
        except Exception:
            pass


def _read_display_brightness() -> int | None:
    val = _wmi_get_brightness()
    if val is not None:
        return max(0, min(100, val))
    ddc = _dxva2_brightness(None)
    if ddc is not None:
        return ddc
    try:
        # Lazy import inside worker thread only if WMI + DDC/CI didn't return anything
        import pythoncom
        pythoncom.CoInitialize()
        try:
            # pyrefly: ignore [missing-import]
            import screen_brightness_control as sbc
            vals = sbc.get_brightness()
            if vals:
                return max(0, min(100, int(round(vals[0]))))
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        pass
    return None


def _write_display_brightness(pct: int) -> bool:
    clamped = max(0, min(100, int(pct)))
    if _wmi_set_brightness(clamped):
        return True
    if _dxva2_brightness(clamped) is not None:
        return True
    try:
        import pythoncom
        pythoncom.CoInitialize()
        try:
            # pyrefly: ignore [missing-import]
            import screen_brightness_control as sbc
            sbc.set_brightness(clamped)
            return True
        finally:
            pythoncom.CoUninitialize()
    except Exception:
        pass
    return False


class ControlModule(BaseModule):
    """
    Control Center module for IsleGlass.
    Provides draggable sliders for system Volume (with Mute toggle) and screen Brightness.
    """

    def __init__(self, island):
        super().__init__(island)
        self.is_cycleable = True
        self.volume_level = 0.5
        self.is_muted = False
        self.brightness_level = 0.5
        self.brightness_supported = True

        self.dragging_vol = False
        self.dragging_bright = False
        self._press_x = 0.0
        self._press_on_vol_icon = False
        self._dragged_moved = False

        # Cooldown deadlines (monotonic) so hardware polling never fights an active drag
        self._vol_cooldown_until = 0.0
        self._bright_cooldown_until = 0.0

        # Layout rects (dynamically synced to expanded size 412x142)
        self.vol_rect = QRectF(22, 18, 368, 44)
        self.bright_rect = QRectF(22, 76, 368, 44)

        self._running = False
        self._state_lock = threading.Lock()
        self._pending_vol: float | None = None
        self._pending_mute: bool | None = None
        self._vol_event = threading.Event()

        self._pending_bright: int | None = None
        self._bright_event = threading.Event()

        self._audio_thread = None
        self._bright_thread = None

    @property
    def priority(self) -> int:
        return 2

    def is_active(self) -> bool:
        return True

    def get_idle_size(self):
        return (124, 36)

    def get_expanded_size(self):
        return (412, 142)

    def get_accent_color(self) -> QColor:
        return QColor(255, 255, 255)

    def _compute_rects(self, width: int, height: int) -> tuple[QRectF, QRectF]:
        pad_x = 22.0
        bar_w = max(120.0, width - pad_x * 2.0)
        bar_h = 44.0 if height <= 152 else 48.0
        gap = 14.0 if height <= 152 else 18.0
        top_y = max(12.0, (height - (bar_h * 2.0 + gap)) / 2.0)
        v_rect = QRectF(pad_x, top_y, bar_w, bar_h)
        b_rect = QRectF(pad_x, top_y + bar_h + gap, bar_w, bar_h)
        return v_rect, b_rect

    def on_start(self):
        self._running = True
        self._audio_thread = threading.Thread(target=self._audio_worker, name="isleglass-audio", daemon=True)
        self._audio_thread.start()
        self._bright_thread = threading.Thread(target=self._brightness_worker, name="isleglass-brightness", daemon=True)
        self._bright_thread.start()

    def on_stop(self):
        self._running = False
        self._vol_event.set()
        self._bright_event.set()

    # ── Audio Worker ─────────────────────────────────────────────────
    def _audio_worker(self):
        while self._running:
            with self._state_lock:
                vol_req = self._pending_vol
                mute_req = self._pending_mute
                self._pending_vol = None
                self._pending_mute = None

            if vol_req is not None or mute_req is not None:
                try:
                    cur_v, cur_m = _write_audio_state(scalar=vol_req, mute=mute_req)
                    with self._state_lock:
                        if self._pending_vol is None and not self.dragging_vol:
                            self.volume_level = cur_v
                        if self._pending_mute is None:
                            self.is_muted = cur_m
                except Exception:
                    pass
                # Brief throttle when draining continuous drags so COM isn't flooded
                if self.dragging_vol:
                    time.sleep(0.025)
                continue

            now = time.monotonic()
            if not self.dragging_vol and now >= self._vol_cooldown_until:
                try:
                    cur_v, cur_m = _read_audio_state()
                    self.volume_level = cur_v
                    self.is_muted = cur_m
                except Exception:
                    pass

            self._vol_event.wait(timeout=0.15)
            self._vol_event.clear()

    # ── Brightness Worker ────────────────────────────────────────────
    def _brightness_worker(self):
        last_written_pct: int | None = None
        last_write_t = 0.0

        while self._running:
            with self._state_lock:
                target_pct = self._pending_bright
                if target_pct is not None:
                    self._pending_bright = None

            if target_pct is not None:
                now = time.monotonic()
                # Throttle rapid writes during drag (~55ms), but always write immediately when idle/released
                if self.dragging_bright and (now - last_write_t) < 0.055:
                    with self._state_lock:
                        if self._pending_bright is None:
                            self._pending_bright = target_pct
                    time.sleep(0.02)
                    continue

                if target_pct != last_written_pct or not self.dragging_bright:
                    ok = _write_display_brightness(target_pct)
                    last_written_pct = target_pct
                    last_write_t = time.monotonic()
                    if ok:
                        self.brightness_supported = True
                continue

            now = time.monotonic()
            if not self.dragging_bright and now >= self._bright_cooldown_until:
                val = _read_display_brightness()
                if val is not None:
                    self.brightness_supported = True
                    self.brightness_level = val / 100.0
                    last_written_pct = val
                else:
                    self.brightness_supported = False

            self._bright_event.wait(timeout=0.45)
            self._bright_event.clear()

    # ── Public API ───────────────────────────────────────────────────
    def set_system_volume(self, level: float):
        clamped = max(0.0, min(1.0, float(level)))
        self._vol_cooldown_until = time.monotonic() + 0.6
        with self._state_lock:
            self._pending_vol = clamped
            if clamped > 0.005:
                self.is_muted = False
        self._vol_event.set()

    def toggle_mute(self):
        new_mute = not self.is_muted
        self.is_muted = new_mute
        self._vol_cooldown_until = time.monotonic() + 0.6
        with self._state_lock:
            self._pending_mute = new_mute
        self._vol_event.set()

    def set_system_brightness(self, level: float):
        clamped = max(0.0, min(1.0, float(level)))
        pct = int(round(clamped * 100.0))
        self._bright_cooldown_until = time.monotonic() + 1.2
        with self._state_lock:
            self._pending_bright = pct
        self._bright_event.set()

    # ── Interaction ──────────────────────────────────────────────────
    def on_mouse_press(self, x, y, state):
        if state != "mini_player":
            return
        ear_off = int(round(14.0 * max(0.0, float(getattr(self.island, '_notch_t', 0.0)))))
        content_w = max(120, self.island.width() - ear_off * 2)
        v_rect, b_rect = self._compute_rects(content_w, self.island.height())
        self.vol_rect = v_rect
        self.bright_rect = b_rect

        if v_rect.adjusted(-4, -4, 4, 4).contains(x, y):
            self.dragging_vol = True
            self._press_x = float(x)
            self._dragged_moved = False
            self._press_on_vol_icon = x <= (v_rect.left() + 42.0)
            if not self._press_on_vol_icon:
                self.update_level_from_mouse(x, True)
        elif b_rect.adjusted(-4, -4, 4, 4).contains(x, y):
            self.dragging_bright = True
            self._press_x = float(x)
            self._dragged_moved = False
            self.update_level_from_mouse(x, False)

    def on_mouse_move(self, x, y, state):
        if state != "mini_player":
            return
        if self.dragging_vol:
            if abs(float(x) - self._press_x) >= 4.0:
                self._dragged_moved = True
            if self._dragged_moved or not self._press_on_vol_icon:
                self.update_level_from_mouse(x, True)
        elif self.dragging_bright:
            self.update_level_from_mouse(x, False)

    def on_mouse_release(self, x, y, state):
        if self.dragging_vol:
            was_icon_tap = self._press_on_vol_icon and not self._dragged_moved
            self.dragging_vol = False
            self._press_on_vol_icon = False
            if was_icon_tap:
                self.toggle_mute()
            else:
                # Flush final position
                self.set_system_volume(self.volume_level)
        if self.dragging_bright:
            self.dragging_bright = False
            # Flush final brightness immediately without drag throttle
            self.set_system_brightness(self.brightness_level)

    def update_level_from_mouse(self, x: float, is_vol: bool):
        rect = self.vol_rect if is_vol else self.bright_rect
        # Slight inner margin so dragging near rounded ends cleanly reaches exact 0% and 100%
        pad = 10.0
        usable_w = max(20.0, rect.width() - pad * 2.0)
        clamped_x = max(rect.left() + pad, min(float(x), rect.right() - pad))
        percentage = max(0.0, min(1.0, (clamped_x - (rect.left() + pad)) / usable_w))

        if is_vol:
            self.volume_level = percentage
            self.set_system_volume(percentage)
        else:
            self.brightness_level = percentage
            self.set_system_brightness(percentage)

        if hasattr(self.island, 'reset_inactivity_timer'):
            self.island.reset_inactivity_timer()
        if hasattr(self.island, 'update'):
            self.island.update()

    # ── Rendering ────────────────────────────────────────────────────
    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        cx = rect.width() / 2.0
        cy = rect.height() / 2.0
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        pw, ph = 26.0, 4.0
        inset = 0.8
        inner_h = ph - inset * 2.0
        rad_o = ph / 2.0
        rad_i = inner_h / 2.0

        vol_disp = 0.0 if self.is_muted else self.volume_level
        for i, level in enumerate([vol_disp, self.brightness_level]):
            ty = cy + (i * 8.0) - 6.0
            painter.setPen(QPen(QColor(255, 255, 255, 30), 0.5))
            painter.setBrush(QColor(40, 40, 45, 180))
            painter.drawRoundedRect(QRectF(cx - pw / 2.0, ty, pw, ph), rad_o, rad_o)

            if level > 0.01:
                lw = max(inner_h, (pw - inset * 2.0) * level)
                painter.setPen(QPen(QColor(255, 255, 255, 70), 0.5))
                painter.setBrush(QColor(110, 125, 145, 210))
                painter.drawRoundedRect(QRectF(cx - pw / 2.0 + inset, ty + inset, lw, inner_h), rad_i, rad_i)

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.vol_rect, self.bright_rect = self._compute_rects(rect.width(), rect.height())
        self._draw_liquid_glass(painter, self.vol_rect, self.volume_level, True)
        self._draw_liquid_glass(painter, self.bright_rect, self.brightness_level, False)

    def _draw_liquid_glass(self, painter: QPainter, r: QRectF, level: float, is_vol: bool):
        rad = r.height() / 2.0
        eff_level = 0.0 if (is_vol and self.is_muted) else max(0.0, min(1.0, level))

        # Layer 1 — Outer housing
        bg_grad = QLinearGradient(r.left(), r.top(), r.left(), r.bottom())
        bg_grad.setColorAt(0.0, QColor(45, 45, 50, 185))
        bg_grad.setColorAt(1.0, QColor(25, 25, 30, 185))
        painter.setBrush(QBrush(bg_grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(r, rad, rad)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
        painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)

        # Layer 2 — Inner liquid capsule
        inset = 1.5
        inner_h = r.height() - inset * 2.0
        inner_rad = inner_h / 2.0
        inner_max_w = r.width() - inset * 2.0

        if eff_level > 0.005 and (is_vol or self.brightness_supported):
            inner_w = max(inner_h, inner_max_w * eff_level)
            ir = QRectF(r.left() + inset, r.top() + inset, inner_w, inner_h)

            fill_grad = QLinearGradient(ir.left(), ir.top(), ir.left(), ir.bottom())
            fill_grad.setColorAt(0.0, QColor(85, 92, 105, 155))
            fill_grad.setColorAt(1.0, QColor(52, 58, 66, 155))
            painter.setBrush(QBrush(fill_grad))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(ir, inner_rad, inner_rad)

            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 255, 255, 85), 1.0))
            painter.drawRoundedRect(ir.adjusted(0.5, 0.5, -0.5, -0.5), inner_rad, inner_rad)

            # Soft icy fluid highlight at right edge
            painter.save()
            clip_path = QPainterPath()
            clip_path.addRoundedRect(ir, inner_rad, inner_rad)
            painter.setClipPath(clip_path)

            glow_radius = ir.height() * 1.5
            glow_center = QPointF(ir.right() - glow_radius * 0.4, ir.center().y())
            glow_grad = QRadialGradient(glow_center, glow_radius)
            glow_grad.setColorAt(0.0, QColor(220, 235, 255, 220))
            glow_grad.setColorAt(0.5, QColor(180, 210, 255, 80))
            glow_grad.setColorAt(1.0, QColor(100, 150, 255, 0))

            painter.setBrush(QBrush(glow_grad))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRect(ir)

            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(220, 235, 255, 200), 2.0))
            painter.drawRoundedRect(ir.adjusted(1, 1, -1, -1), inner_rad, inner_rad)
            painter.restore()

        # Top glass gloss
        painter.save()
        gloss_path = QPainterPath()
        gloss_path.addRoundedRect(r, rad, rad)
        painter.setClipPath(gloss_path)

        gloss_h = r.height() * 0.4
        gloss_rect = QRectF(r.left(), r.top(), r.width(), gloss_h)
        gloss_grad = QLinearGradient(r.left(), r.top(), r.left(), r.top() + gloss_h)
        gloss_grad.setColorAt(0.0, QColor(255, 255, 255, 42))
        gloss_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(QBrush(gloss_grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRect(gloss_rect)
        painter.restore()

        # Icon + percentage readout
        icon_s = 14.0
        lx = r.left() + inset + 14.0
        cy = r.center().y()
        iy = cy - icon_s / 2.0 + 1.0
        dimmed = (not is_vol and not self.brightness_supported) or (is_vol and self.is_muted)
        tc = QColor(180, 188, 202, 210) if dimmed else QColor(255, 255, 255, 255)

        painter.setPen(QPen(tc, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))

        if is_vol:
            sp = QPainterPath()
            sp.moveTo(lx + 1, iy + 3.5)
            sp.lineTo(lx + 3.5, iy + 3.5)
            sp.lineTo(lx + 7, iy + 0.5)
            sp.lineTo(lx + 7, iy + 11.5)
            sp.lineTo(lx + 3.5, iy + 8.5)
            sp.lineTo(lx + 1, iy + 8.5)
            sp.closeSubpath()
            painter.setBrush(tc)
            painter.drawPath(sp)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.is_muted or level <= 0.005:
                painter.drawLine(QPointF(lx + 9.0, iy + 3.0), QPointF(lx + 14.0, iy + 9.0))
                painter.drawLine(QPointF(lx + 14.0, iy + 3.0), QPointF(lx + 9.0, iy + 9.0))
            else:
                painter.drawArc(QRectF(lx + 6.5, iy + 3.0, 4.5, 6.0), -50 * 16, 100 * 16)
                if level >= 0.5:
                    painter.drawArc(QRectF(lx + 6.5, iy + 1.0, 8.0, 10.0), -50 * 16, 100 * 16)
        else:
            scx = lx + icon_s / 2.0
            scy = cy
            sr = 2.6
            painter.setBrush(tc)
            painter.drawEllipse(QRectF(scx - sr, scy - sr, sr * 2.0, sr * 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(8):
                a = i * 45.0 * (math.pi / 180.0)
                painter.drawLine(
                    QPointF(scx + math.cos(a) * (sr + 1.8), scy + math.sin(a) * (sr + 1.8)),
                    QPointF(scx + math.cos(a) * (sr + 4.0), scy + math.sin(a) * (sr + 4.0)),
                )

        if is_vol:
            label_txt = "Muted" if self.is_muted else f"{int(round(level * 100))}%"
        else:
            label_txt = f"{int(round(level * 100))}%" if self.brightness_supported else "N/A"

        f = QFont("Segoe UI", 9, QFont.Weight.DemiBold)
        painter.setFont(f)
        painter.setPen(tc)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawText(
            QRectF(lx + icon_s + 7.0, r.top(), 48.0, r.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label_txt,
        )
