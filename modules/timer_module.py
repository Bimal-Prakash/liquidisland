import logging
import time
# pyrefly: ignore [missing-import]
from PySide6.QtCore import QRect, QRectF, Qt
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from core.module import BaseModule

LOGGER = logging.getLogger("isleglass.timer")


class TimerModule(BaseModule):
    """
    Focus / Pomodoro Timer Live Activity module for IsleGlass.
    Displays live countdown in idle pill while running, and interactive presets/controls when expanded.
    """

    PRESETS: tuple[tuple[str, int], ...] = (
        ("25m", 25 * 60),
        ("10m", 10 * 60),
        ("5m", 5 * 60),
        ("1m", 60),
    )

    def __init__(self, island):
        super().__init__(island)
        self.is_cycleable = True
        self.duration_s = 25 * 60
        self.remaining_s = float(self.duration_s)
        self.running = False
        self._last_tick_t = 0.0
        self._completed_banner_until = 0.0

        self._btn_toggle = QRectF()
        self._btn_reset = QRectF()
        self._preset_rects: list[tuple[QRectF, int]] = []

    @property
    def priority(self) -> int:
        # Show in idle automatically when a timer is actively running (below Media=10)
        return 6 if (self.running or time.monotonic() < self._completed_banner_until) else 2

    def is_active(self) -> bool:
        return self.running or time.monotonic() < self._completed_banner_until

    def has_live_activity(self) -> bool:
        return self.is_active()

    def get_idle_size(self):
        return (132, 36)

    def get_expanded_size(self):
        return (412, 142)

    def on_tick(self, anim_step: int):
        now = time.monotonic()
        if self._last_tick_t == 0.0:
            self._last_tick_t = now
            return
        dt = now - self._last_tick_t
        self._last_tick_t = now

        if self.running:
            self.remaining_s = max(0.0, self.remaining_s - dt)
            if self.remaining_s <= 0.0:
                self.running = False
                self._completed_banner_until = now + 4.5
                self._notify_complete()

    def _notify_complete(self):
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
        except Exception:
            pass
        try:
            if hasattr(self.island, "popup_requested_signal"):
                self.island.popup_requested_signal.emit(self, 4000)
        except Exception as exc:
            LOGGER.debug("Timer completion popup failed: %s", exc)

    def start_or_pause(self):
        if self.remaining_s <= 0.0:
            self.remaining_s = float(self.duration_s)
        self.running = not self.running
        self._completed_banner_until = 0.0
        self._last_tick_t = time.monotonic()

    def reset_timer(self):
        self.running = False
        self._completed_banner_until = 0.0
        self.remaining_s = float(self.duration_s)

    def set_preset(self, seconds: int):
        self.duration_s = max(10, int(seconds))
        self.remaining_s = float(self.duration_s)
        self.running = False
        self._completed_banner_until = 0.0

    @staticmethod
    def _fmt(seconds: float) -> str:
        tot = max(0, int(round(seconds)))
        mins, secs = divmod(tot, 60)
        return f"{mins:02d}:{secs:02d}"

    # ── Interaction ──────────────────────────────────────────────────
    def on_mouse_press(self, x: int, y: int, state: str):
        if state != "mini_player":
            return
        if self._btn_toggle.contains(x, y):
            self.start_or_pause()
            return
        if self._btn_reset.contains(x, y):
            self.reset_timer()
            return
        for r, secs in self._preset_rects:
            if r.contains(x, y):
                self.set_preset(secs)
                return

    # ── Rendering ────────────────────────────────────────────────────
    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        finished = time.monotonic() < self._completed_banner_until
        accent = QColor(52, 199, 89) if finished else (QColor(251, 146, 60) if self.running else QColor(148, 163, 184))

        dot_r = 4.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(QRectF(16.0, rect.height() / 2.0 - dot_r, dot_r * 2.0, dot_r * 2.0))

        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Segoe UI", 11, QFont.Weight.DemiBold))
        txt = "Done!" if finished else self._fmt(self.remaining_s)
        painter.drawText(QRect(30, 0, rect.width() - 40, rect.height()), Qt.AlignmentFlag.AlignCenter, txt)
        painter.restore()

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = rect.width(), rect.height()
        finished = time.monotonic() < self._completed_banner_until
        accent = QColor(52, 199, 89) if finished else (QColor(251, 146, 60) if self.running else QColor(56, 189, 248))

        # Left circular progress ring + big countdown
        ring_sz = 64.0
        rx, ry = 26.0, (h - ring_sz) / 2.0
        ring_rect = QRectF(rx, ry, ring_sz, ring_sz)
        painter.setPen(QPen(QColor(255, 255, 255, 32), 4.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(ring_rect)

        pct = (self.remaining_s / self.duration_s) if self.duration_s > 0 else 0.0
        if pct > 0.0:
            painter.setPen(QPen(accent, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(ring_rect, 90 * 16, int(-360 * 16 * max(0.0, min(1.0, pct))))

        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Segoe UI", 12, QFont.Weight.Bold))
        painter.drawText(ring_rect, Qt.AlignmentFlag.AlignCenter, "Done" if finished else self._fmt(self.remaining_s))

        # Right side: status + presets + Start/Pause & Reset buttons
        right_x = rx + ring_sz + 24.0
        right_w = w - right_x - 24.0

        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Segoe UI", 11, QFont.Weight.Bold))
        lbl = "Focus Complete!" if finished else ("Focus Running" if self.running else "Focus Timer")
        painter.drawText(QRectF(right_x, 16, right_w, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, lbl)

        # Preset chips
        self._preset_rects = []
        chip_w = (right_w - 3 * 8.0) / 4.0
        chip_y = 46.0
        for idx, (plabel, secs) in enumerate(self.PRESETS):
            cr = QRectF(right_x + idx * (chip_w + 8.0), chip_y, chip_w, 26.0)
            self._preset_rects.append((cr, secs))
            selected = (self.duration_s == secs)
            painter.setBrush(QColor(255, 255, 255, 44 if selected else 18))
            painter.setPen(QPen(accent if selected else QColor(255, 255, 255, 36), 1.0))
            painter.drawRoundedRect(cr, 13.0, 13.0)
            painter.setPen(QColor(255, 255, 255))
            painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
            painter.drawText(cr, Qt.AlignmentFlag.AlignCenter, plabel)

        # Action buttons
        btn_y = 86.0
        btn_h = 34.0
        toggle_w = (right_w - 10.0) * 0.62
        reset_w = (right_w - 10.0) * 0.38
        self._btn_toggle = QRectF(right_x, btn_y, toggle_w, btn_h)
        self._btn_reset = QRectF(right_x + toggle_w + 10.0, btn_y, reset_w, btn_h)

        painter.setBrush(accent)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(self._btn_toggle, 17.0, 17.0)
        painter.setPen(QColor(12, 16, 24))
        painter.setFont(QFont("Segoe UI", 10, QFont.Weight.Bold))
        painter.drawText(self._btn_toggle, Qt.AlignmentFlag.AlignCenter, "Pause" if self.running else "Start")

        painter.setBrush(QColor(255, 255, 255, 26))
        painter.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
        painter.drawRoundedRect(self._btn_reset, 17.0, 17.0)
        painter.setPen(QColor(235, 240, 248))
        painter.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        painter.drawText(self._btn_reset, Qt.AlignmentFlag.AlignCenter, "Reset")

        painter.restore()
