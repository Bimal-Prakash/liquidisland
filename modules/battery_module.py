import asyncio
import ctypes
from ctypes import wintypes
import logging
import math
import re
import subprocess
import threading
import time
import uuid
# pyrefly: ignore [missing-import]
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from core.module import BaseModule
from core.ui import ui_font, white

LOGGER = logging.getLogger("isleglass.battery")

# Apple's system colours (dark appearance)
GREEN = QColor(48, 209, 88)
YELLOW = QColor(255, 214, 10)
RED = QColor(255, 69, 58)

_SAVER_OVERLAY_GUID = "961cc777-2547-4f9d-8174-7d86181b8a7a"
_BALANCED_SCHEME_GUID = "381b4222-f694-41f0-9685-ff5bb260df2e"

# Windows 11 Energy Saver WNF state names (user-mode quick settings / tray & kernel state)
_WNF_PO_ENERGY_SAVER_OVERRIDE = 0x41C6013DA3BC3075  # DWORD: 0=Auto, 1=On, 2=Off
_WNF_PO_ENERGY_SAVER_STATUS = 0x41C6013DA3BDC875    # DWORD: bit 0x80 set when engaged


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

    def to_str(self) -> str:
        return str(uuid.UUID(bytes_le=bytes(self)))


_GUID_SUB_PROCESSOR = _GUID.from_str("54533251-82be-4824-96c1-47b60b740d00")
_GUID_PROCTHROTTLEMAX = _GUID.from_str("bc5038f7-23e0-4960-96da-33abaf5935ec")
_GUID_SUB_ENERGYSAVER = _GUID.from_str("de830923-a562-41af-a086-e3a2c6bad2da")
_GUID_ESBATTTHRESHOLD = _GUID.from_str("e69653ca-cf7f-4f05-aa73-cb833fa90ad4")


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", wintypes.BYTE),
        ("BatteryFlag", wintypes.BYTE),
        ("BatteryLifePercent", wintypes.BYTE),
        ("SystemStatusFlag", wintypes.BYTE),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


class BatteryModule(BaseModule):
    """
    Battery status & explicit Energy Saver toggle card for IsleGlass.
    """

    def __init__(self, island):
        super().__init__(island)
        self.has_battery = self.system_has_battery()
        self.is_cycleable = self.has_battery
        self.percent = 100
        self.is_charging = False
        self.life_time_s = -1
        self.energy_saver_on = False
        self._running = False
        self._busy_toggling = False
        self._sync_cooldown_until = 0.0
        self._fallback_saver_on = False

        self._saver_rect = QRectF()
        self._compute_layout(*self.get_expanded_size())

        # Eased UI state; None until the first tick, so nothing animates in from a default
        self._last_tick_t = 0.0
        self._switch_t: float | None = None
        self._level: float | None = None
        self._rgb: list[float] | None = None

        self._prev_wnf_override: int | None = None
        self._prev_overlay_guid: str | None = None
        self._prev_scheme_guid: str | None = None
        self._prev_throttle_ac: int | None = None
        self._prev_throttle_dc: int | None = None
        self._prev_es_threshold_ac: int | None = None
        self._prev_es_threshold_dc: int | None = None
        self._prev_brightness: int | None = None
        self._changed_overlay = False
        self._changed_scheme = False
        self._changed_throttle = False
        self._changed_es_threshold = False

    @property
    def priority(self) -> int:
        return 1

    @staticmethod
    def system_has_battery() -> bool:
        """Return False when Windows reports no system battery (BatteryFlag & 128 on desktops)."""
        try:
            status = SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
                flag = int(status.BatteryFlag)
                if flag != 255 and (flag & 128):
                    return False
        except Exception:
            pass
        return True

    def is_active(self) -> bool:
        return bool(self.has_battery)

    def get_idle_size(self):
        return (136, 36)

    def get_expanded_size(self):
        return (412, 142)

    def get_accent_color(self) -> QColor:
        """Battery colour as on iPhone: yellow saving power, green charging, red when low, otherwise white."""
        if self.energy_saver_on:
            return YELLOW
        if self.is_charging:
            return GREEN
        if self.percent <= 20:
            return RED
        return QColor(255, 255, 255)

    def on_start(self):
        self._running = True
        self.poll_thread = threading.Thread(target=self.start_poller, name="isleglass-battery", daemon=True)
        self.poll_thread.start()

    def on_stop(self):
        self._running = False

    def on_tick(self, anim_step):
        now = time.monotonic()
        ease = 1.0 - math.exp(-(now - self._last_tick_t) * 14.0)
        self._last_tick_t = now
        color = self.get_accent_color()
        rgb = [float(color.red()), float(color.green()), float(color.blue())]
        on = 1.0 if self.energy_saver_on else 0.0
        if self._rgb is None:
            self._rgb, self._switch_t, self._level = rgb, on, float(self.percent)
            return
        self._rgb = [c + (t - c) * ease for c, t in zip(self._rgb, rgb)]
        self._switch_t += (on - self._switch_t) * ease
        self._level += (self.percent - self._level) * ease

    def start_poller(self):
        asyncio.run(self.poll_battery())

    @staticmethod
    def _get_ntdll():
        try:
            ntdll = ctypes.WinDLL("ntdll")
            ntdll.NtQueryWnfStateData.argtypes = [
                ctypes.POINTER(ctypes.c_uint64),
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.DWORD),
                ctypes.c_void_p,
                ctypes.POINTER(wintypes.DWORD),
            ]
            ntdll.NtQueryWnfStateData.restype = ctypes.c_long
            ntdll.RtlPublishWnfStateData.argtypes = [
                ctypes.c_uint64,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.ULONG,
                ctypes.c_void_p,
            ]
            ntdll.RtlPublishWnfStateData.restype = ctypes.c_long
            return ntdll
        except Exception:
            return None

    @classmethod
    def _query_wnf_dword(cls, wnf_id: int) -> int | None:
        ntdll = cls._get_ntdll()
        if ntdll is None:
            return None
        try:
            state_name = ctypes.c_uint64(wnf_id)
            changestamp = wintypes.DWORD()
            val = wintypes.DWORD()
            size = wintypes.DWORD(ctypes.sizeof(val))
            status = ntdll.NtQueryWnfStateData(
                ctypes.byref(state_name),
                None,
                None,
                ctypes.byref(changestamp),
                ctypes.byref(val),
                ctypes.byref(size),
            )
            if status == 0 and size.value >= 4:
                return int(val.value)
        except Exception:
            pass
        return None

    @classmethod
    def _publish_wnf_dword(cls, wnf_id: int, value: int) -> bool:
        ntdll = cls._get_ntdll()
        if ntdll is None:
            return False
        try:
            val = wintypes.DWORD(int(value))
            status = ntdll.RtlPublishWnfStateData(
                ctypes.c_uint64(wnf_id),
                None,
                ctypes.byref(val),
                ctypes.sizeof(val),
                None,
            )
            return status == 0
        except Exception:
            return False

    @staticmethod
    def _get_overlay_guid() -> str | None:
        try:
            powrprof = ctypes.WinDLL("powrprof")
            g = _GUID()
            if powrprof.PowerGetActualOverlayScheme(ctypes.byref(g)) == 0:
                return g.to_str().lower()
        except Exception:
            pass
        return None

    @classmethod
    def _is_windows_energy_saver_engaged(cls, sys_status_flag: int | None = None) -> bool:
        wnf_status = cls._query_wnf_dword(_WNF_PO_ENERGY_SAVER_STATUS)
        if wnf_status is not None and (wnf_status & 0x80):
            return True

        if sys_status_flag is None:
            try:
                st = SYSTEM_POWER_STATUS()
                if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
                    sys_status_flag = int(st.SystemStatusFlag)
            except Exception:
                sys_status_flag = 0
        if sys_status_flag:
            return True

        try:
            # pyrefly: ignore [missing-import]
            import winsdk.windows.system.power as winpower
            # EnergySaverStatus enum: 0=Disabled, 1=Off, 2=On
            if int(winpower.PowerManager.energy_saver_status) == 2:
                return True
        except Exception:
            pass
        return False

    async def poll_battery(self):
        prev_charging = None
        while self._running:
            try:
                status = SYSTEM_POWER_STATUS()
                sys_flag = 0
                if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
                    b_flag = int(status.BatteryFlag)
                    no_battery = (b_flag != 255) and bool(b_flag & 128)
                    new_has_battery = not no_battery
                    if new_has_battery != self.has_battery:
                        self.has_battery = new_has_battery
                        self.is_cycleable = new_has_battery
                        if hasattr(self.island, "cycle_rebuild_requested_signal"):
                            self.island.cycle_rebuild_requested_signal.emit()
                        elif hasattr(self.island, "rebuild_cycle_list"):
                            self.island.rebuild_cycle_list()

                    if self.has_battery:
                        p = status.BatteryLifePercent
                        if p != 255:
                            self.percent = max(0, min(100, int(p)))
                        charging = (status.ACLineStatus == 1)
                        if not charging and 60 <= int(status.BatteryLifeTime) < 0xFFFFFFFF:
                            self.life_time_s = int(status.BatteryLifeTime)
                        else:
                            self.life_time_s = -1

                        if prev_charging is not None and not prev_charging and charging:
                            if hasattr(self.island, "popup_requested_signal"):
                                self.island.popup_requested_signal.emit(self, 3000)
                        self.is_charging = charging
                        prev_charging = charging
                    else:
                        self.is_charging = False
                        self.life_time_s = -1
                    sys_flag = int(status.SystemStatusFlag)

                if not self._busy_toggling and time.monotonic() >= self._sync_cooldown_until:
                    win_on = bool(self._is_windows_energy_saver_engaged(sys_flag) or self._fallback_saver_on)
                    if self.energy_saver_on and not win_on:
                        self._prev_brightness = None
                        self._prev_wnf_override = None
                    self.energy_saver_on = win_on
            except Exception as exc:
                LOGGER.debug("Battery poll error: %s", exc)
            await asyncio.sleep(2)

    # ── Rendering ────────────────────────────────────────────────────
    def _compute_layout(self, w: float, h: float):
        switch_w, switch_h = 46.0, 27.0
        self._saver_rect = QRectF(w - 26.0 - switch_w, h - 49.0, switch_w, switch_h)

    def _status_text(self) -> str:
        if not self.has_battery:
            return "No Battery"
        if self.is_charging:
            return "Charged" if self.percent >= 100 else "Charging"
        if self.life_time_s >= 60:
            hrs, rem = divmod(self.life_time_s, 3600)
            mins = rem // 60
            return f"{hrs}h {mins}m left" if hrs else f"{mins}m left"
        return "Low Battery" if self.percent <= 20 else "Battery"

    def _draw_battery(self, painter: QPainter, x: float, cy: float, width: float):
        """Flat battery glyph: thin outline, solid level, small cap."""
        body_w, height = width * 0.91, width * 0.44
        line = max(1.2, width * 0.032)
        body = QRectF(x, cy - height / 2.0, body_w, height)
        radius = height * 0.32

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(white(110), line))
        half = line / 2.0
        painter.drawRoundedRect(body.adjusted(half, half, -half, -half), radius - half, radius - half)

        cap_w, cap_h = width * 0.045, height * 0.36
        cap = QPainterPath()
        cap.addRoundedRect(QRectF(x + width - cap_w, cy - cap_h / 2.0, cap_w, cap_h), cap_w * 0.5, cap_w * 0.5)
        painter.fillPath(cap, white(110))

        gap = line * 2.1
        inner = body.adjusted(gap, gap, -gap, -gap)
        level = self.percent if self._level is None else self._level
        level = max(0.0, min(100.0, level)) / 100.0
        if level > 0.0:
            color = QColor(*(int(round(c)) for c in self._rgb)) if self._rgb else self.get_accent_color()
            # Clip the full shape, so a nearly empty battery keeps its rounded left edge
            shape = QPainterPath()
            shape.addRoundedRect(inner, radius - gap * 0.8, radius - gap * 0.8)
            cut = QPainterPath()
            cut.addRect(QRectF(inner.left(), inner.top(), max(line * 1.5, inner.width() * level), inner.height()))
            painter.fillPath(shape.intersected(cut), color)

        if self.is_charging:
            self._draw_bolt(painter, body.center(), height * 0.80)

    @staticmethod
    def _draw_bolt(painter: QPainter, c: QPointF, size: float):
        bolt = QPainterPath()
        points = ((0.10, -0.50), (-0.30, 0.08), (-0.03, 0.08), (-0.10, 0.50), (0.30, -0.08), (0.03, -0.08))
        bolt.moveTo(c.x() + points[0][0] * size, c.y() + points[0][1] * size)
        for px, py in points[1:]:
            bolt.lineTo(c.x() + px * size, c.y() + py * size)
        bolt.closeSubpath()
        # Dark keyline keeps the bolt readable on any fill colour
        painter.strokePath(bolt, QPen(QColor(0, 0, 0, 120), size * 0.14, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.fillPath(bolt, QColor(255, 255, 255))

    def _draw_switch(self, painter: QPainter, r: QRectF):
        t = self._switch_t if self._switch_t is not None else float(self.energy_saver_on)
        radius = r.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(white(48 * (1.0 - t)))
        painter.drawRoundedRect(r, radius, radius)
        on = QColor(GREEN)
        on.setAlphaF(max(0.0, min(1.0, t)))
        painter.setBrush(on)
        painter.drawRoundedRect(r, radius, radius)
        knob = r.height() - 4.0
        x = r.left() + 2.0 + (r.width() - knob - 4.0) * t
        painter.setBrush(QColor(0, 0, 0, 40))
        painter.drawEllipse(QRectF(x, r.top() + 2.8, knob, knob))
        painter.setBrush(QColor(255, 255, 255))
        painter.drawEllipse(QRectF(x, r.top() + 2.0, knob, knob))

    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        self._draw_battery(painter, 14.0, rect.height() / 2.0, 29.0)
        painter.setPen(white(255))
        painter.setFont(ui_font(11, QFont.Weight.DemiBold))
        painter.drawText(
            QRect(46, 0, rect.width() - 61, rect.height()),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"{self.percent}%" if self.has_battery else "AC",
        )

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        self._compute_layout(rect.width(), rect.height())
        margin, center_y = 26.0, 49.0

        self._draw_battery(painter, margin, center_y, 76.0)

        # Percentage, with the status sharing its baseline
        text = f"{self.percent}%" if self.has_battery else "AC"
        right, baseline = rect.width() - margin, center_y + 17.0
        painter.setPen(white(255))
        painter.setFont(ui_font(36, QFont.Weight.Light))
        text_w = painter.fontMetrics().horizontalAdvance(text)
        painter.drawText(QPointF(right - text_w, baseline), text)
        status = self._status_text()
        painter.setPen(white(160))
        painter.setFont(ui_font(11, QFont.Weight.Normal))
        status_w = painter.fontMetrics().horizontalAdvance(status)
        painter.drawText(QPointF(right - text_w - 9.0 - status_w, baseline), status)

        # Energy Saver row
        row = self._saver_rect
        painter.setPen(white(230))
        painter.setFont(ui_font(11, QFont.Weight.Normal))
        painter.drawText(
            QRectF(margin, row.top(), row.left() - margin - 10.0, row.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "Energy Saver",
        )
        self._draw_switch(painter, row)

    def on_mouse_press(self, x: int, y: int, state: str):
        if state == "mini_player" and self._saver_rect.adjusted(-6, -6, 6, 6).contains(x, y):
            if not self._busy_toggling:
                threading.Thread(target=self.toggle_energy_saver_sync, name="isleglass-energy-saver", daemon=True).start()

    @staticmethod
    def _read_power_setting_indices(subgroup_guid: _GUID, setting_guid: _GUID) -> tuple[int | None, int | None]:
        try:
            powrprof = ctypes.WinDLL("powrprof")
            kernel32 = ctypes.WinDLL("kernel32")
            p_scheme = ctypes.POINTER(_GUID)()
            if powrprof.PowerGetActiveScheme(None, ctypes.byref(p_scheme)) != 0 or not p_scheme:
                return None, None
            try:
                ac_val = wintypes.DWORD()
                dc_val = wintypes.DWORD()
                r_ac = powrprof.PowerReadACValueIndex(
                    None, p_scheme, ctypes.byref(subgroup_guid), ctypes.byref(setting_guid), ctypes.byref(ac_val)
                )
                r_dc = powrprof.PowerReadDCValueIndex(
                    None, p_scheme, ctypes.byref(subgroup_guid), ctypes.byref(setting_guid), ctypes.byref(dc_val)
                )
                return (int(ac_val.value) if r_ac == 0 else None, int(dc_val.value) if r_dc == 0 else None)
            finally:
                kernel32.LocalFree(p_scheme)
        except Exception:
            return None, None

    @staticmethod
    def _write_power_setting_indices(
        subgroup_guid: _GUID,
        setting_guid: _GUID,
        ac: int | None,
        dc: int | None,
        min_val: int = 0,
        max_val: int = 100,
    ) -> bool:
        try:
            powrprof = ctypes.WinDLL("powrprof")
            kernel32 = ctypes.WinDLL("kernel32")
            p_scheme = ctypes.POINTER(_GUID)()
            if powrprof.PowerGetActiveScheme(None, ctypes.byref(p_scheme)) != 0 or not p_scheme:
                return False
            wrote = False
            try:
                if ac is not None:
                    val = wintypes.DWORD(max(min_val, min(max_val, int(ac))))
                    if powrprof.PowerWriteACValueIndex(None, p_scheme, ctypes.byref(subgroup_guid), ctypes.byref(setting_guid), val) == 0:
                        wrote = True
                if dc is not None:
                    val = wintypes.DWORD(max(min_val, min(max_val, int(dc))))
                    if powrprof.PowerWriteDCValueIndex(None, p_scheme, ctypes.byref(subgroup_guid), ctypes.byref(setting_guid), val) == 0:
                        wrote = True
                if wrote:
                    powrprof.PowerSetActiveScheme(None, p_scheme)
                return wrote
            finally:
                kernel32.LocalFree(p_scheme)
        except Exception:
            return False

    @classmethod
    def _read_throttle_limits(cls) -> tuple[int | None, int | None]:
        return cls._read_power_setting_indices(_GUID_SUB_PROCESSOR, _GUID_PROCTHROTTLEMAX)

    @classmethod
    def _write_throttle_limits(cls, ac: int | None, dc: int | None) -> bool:
        return cls._write_power_setting_indices(_GUID_SUB_PROCESSOR, _GUID_PROCTHROTTLEMAX, ac, dc, min_val=10, max_val=100)

    def _find_control_module(self):
        for mod in getattr(self.island, "modules", ()) or ():
            if mod.__class__.__name__ == "ControlModule":
                return mod
        return None

    def _read_current_brightness(self) -> int | None:
        try:
            from modules.control_module import _read_display_brightness
            val = _read_display_brightness()
            if val is not None:
                return max(0, min(100, int(val)))
        except Exception:
            pass
        ctrl = self._find_control_module()
        if ctrl is not None and getattr(ctrl, "brightness_supported", False):
            return max(0, min(100, int(round(float(ctrl.brightness_level) * 100.0))))
        return None

    def _apply_brightness(self, pct: int) -> None:
        clamped = max(0, min(100, int(pct)))
        ctrl = self._find_control_module()
        if ctrl is not None and getattr(ctrl, "_running", False):
            ctrl.brightness_level = clamped / 100.0
            ctrl.set_system_brightness(clamped / 100.0)
            return
        try:
            from modules.control_module import _write_display_brightness
            _write_display_brightness(clamped)
        except Exception:
            pass

    @staticmethod
    def _get_active_scheme_guid() -> str | None:
        try:
            NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            out = subprocess.check_output(["powercfg", "/getactivescheme"], text=True, errors="ignore", creationflags=NO_WINDOW)
            m = re.search(r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})", out)
            return m.group(1) if m else None
        except Exception:
            return None

    def toggle_energy_saver_sync(self):
        self._busy_toggling = True
        self._sync_cooldown_until = time.monotonic() + 3.0
        try:
            NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            new_state = not bool(self.energy_saver_on)
            self.energy_saver_on = new_state

            powrprof = None
            try:
                powrprof = ctypes.WinDLL("powrprof")
            except Exception:
                pass

            if new_state:
                # 1. Snapshot exact pre-toggle state BEFORE modifying Windows settings
                self._prev_wnf_override = self._query_wnf_dword(_WNF_PO_ENERGY_SAVER_OVERRIDE)
                self._prev_brightness = self._read_current_brightness()

                cur_overlay = self._get_overlay_guid()
                self._prev_overlay_guid = cur_overlay
                self._prev_scheme_guid = self._get_active_scheme_guid()
                self._prev_throttle_ac, self._prev_throttle_dc = self._read_throttle_limits()
                self._prev_es_threshold_ac, self._prev_es_threshold_dc = self._read_power_setting_indices(
                    _GUID_SUB_ENERGYSAVER, _GUID_ESBATTTHRESHOLD
                )

                self._changed_overlay = False
                self._changed_scheme = False
                self._changed_throttle = False
                self._changed_es_threshold = False
                self._fallback_saver_on = False

                # 2. Engage real Windows Energy Saver via WNF so Windows Tray & Quick Settings reflect ON
                self._publish_wnf_dword(_WNF_PO_ENERGY_SAVER_OVERRIDE, 1)
                time.sleep(0.18)

                if not self._is_windows_energy_saver_engaged():
                    # Fallback for older Windows 10/11 builds using ESBATTTHRESHOLD
                    if self._write_power_setting_indices(_GUID_SUB_ENERGYSAVER, _GUID_ESBATTTHRESHOLD, 100, 100):
                        self._changed_es_threshold = True
                        time.sleep(0.12)
                    if not self._is_windows_energy_saver_engaged():
                        self._fallback_saver_on = True

                # 3. Apply Power Mode Efficiency overlay & CPU cap only when permitted
                if powrprof is not None and cur_overlay != _SAVER_OVERLAY_GUID:
                    try:
                        rc = powrprof.PowerSetActiveOverlayScheme(ctypes.byref(_GUID.from_str(_SAVER_OVERLAY_GUID)))
                        if rc == 0 and self._get_overlay_guid() == _SAVER_OVERLAY_GUID:
                            self._changed_overlay = True
                    except Exception:
                        pass

                self._changed_throttle = self._write_throttle_limits(70, 65)

                # 4. Gently dim brightness if above 45% and Windows didn't already dim it
                time.sleep(0.15)
                if self._prev_brightness is not None and self._prev_brightness > 45:
                    cur_b = self._read_current_brightness()
                    if cur_b is None or cur_b >= self._prev_brightness - 3:
                        self._apply_brightness(45)
            else:
                # 1. Disengage real Windows Energy Saver so Windows Tray & Quick Settings reflect OFF
                target_wnf = 2
                if self._prev_wnf_override == 0:
                    target_wnf = 0
                self._publish_wnf_dword(_WNF_PO_ENERGY_SAVER_OVERRIDE, target_wnf)
                time.sleep(0.15)

                if target_wnf == 0 and self._is_windows_energy_saver_engaged():
                    # Low battery auto-threshold kept saver engaged; explicitly turn it OFF
                    self._publish_wnf_dword(_WNF_PO_ENERGY_SAVER_OVERRIDE, 2)
                    time.sleep(0.12)

                if self._changed_es_threshold:
                    self._write_power_setting_indices(
                        _GUID_SUB_ENERGYSAVER,
                        _GUID_ESBATTTHRESHOLD,
                        self._prev_es_threshold_ac if self._prev_es_threshold_ac is not None else 0,
                        self._prev_es_threshold_dc if self._prev_es_threshold_dc is not None else 30,
                    )
                    self._changed_es_threshold = False
                self._fallback_saver_on = False

                # 2. Restore Power Mode overlay & scheme ONLY if we actually modified them
                if self._changed_overlay and powrprof is not None:
                    target_ov = self._prev_overlay_guid or "00000000-0000-0000-0000-000000000000"
                    try:
                        powrprof.PowerSetActiveOverlayScheme(ctypes.byref(_GUID.from_str(target_ov)))
                    except Exception:
                        pass
                    self._changed_overlay = False

                if self._changed_scheme and self._prev_scheme_guid:
                    try:
                        subprocess.run(
                            ["powercfg", "/setactive", self._prev_scheme_guid],
                            capture_output=True,
                            creationflags=NO_WINDOW,
                        )
                    except Exception:
                        pass
                    self._changed_scheme = False

                if self._changed_throttle:
                    self._write_throttle_limits(
                        self._prev_throttle_ac if self._prev_throttle_ac is not None else 100,
                        self._prev_throttle_dc if self._prev_throttle_dc is not None else 100,
                    )
                    self._changed_throttle = False

                # 3. Wait for Windows native un-dimming to settle, then restore exact previous brightness
                time.sleep(0.20)
                if self._prev_brightness is not None:
                    target_b = int(self._prev_brightness)
                    cur_b = self._read_current_brightness()
                    if cur_b is None or cur_b != target_b:
                        self._apply_brightness(target_b)
                        time.sleep(0.25)
                        check_b = self._read_current_brightness()
                        if check_b is not None and abs(check_b - target_b) >= 2:
                            self._apply_brightness(target_b)
                    self._prev_brightness = None

                self._prev_wnf_override = None
        except Exception as exc:
            LOGGER.warning("Failed toggling Energy Saver: %s", exc)
        finally:
            self._sync_cooldown_until = time.monotonic() + 1.5
            self._busy_toggling = False
