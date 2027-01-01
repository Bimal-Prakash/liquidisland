import logging
import math
import time
# pyrefly: ignore [missing-import]
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from core.module import BaseModule
from core.ui import ui_font, white

LOGGER = logging.getLogger("isleglass.timer")

ORANGE = QColor(255, 159, 10)  # Apple's system orange (dark appearance)
PRESS_S = 0.22


class TimerModule(BaseModule):
    """
    Focus / Pomodoro Timer Live Activity module for IsleGlass.
    Displays live countdown in idle pill while running, and interactive presets/controls when expanded.
    """

    PRESETS: tuple[tuple[str, int], ...] = (
        ("1 min", 60),
        ("5 min", 5 * 60),
        ("10 min", 10 * 60),
        ("25 min", 25 * 60),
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
        self._track = QRectF()
        self._compute_layout(*self.get_expanded_size())

        # Eased UI state: 0 = choosing a preset, 1 = counting; and the segmented thumb position
        self._counting_t = 0.0
        self._thumb = float(self._preset_index())
        self._pressed: tuple[str, float] = ("", 0.0)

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

    def get_accent_color(self) -> QColor:
        return ORANGE

    def _is_fresh(self) -> bool:
        """Nothing counted down yet, so a preset can be chosen."""
        return not self.running and self.remaining_s >= self.duration_s

    def _preset_index(self) -> int:
        return next((i for i, (_label, secs) in enumerate(self.PRESETS) if secs == self.duration_s), 0)

    def on_tick(self, anim_step: int):
        now = time.monotonic()
        if self._last_tick_t == 0.0:
            self._last_tick_t = now
            return
        dt = now - self._last_tick_t
        self._last_tick_t = now

        ease = 1.0 - math.exp(-dt * 16.0)
        self._counting_t += ((0.0 if self._is_fresh() else 1.0) - self._counting_t) * ease
        self._thumb += (self._preset_index() - self._thumb) * ease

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

    @staticmethod
    def _clock(seconds: float) -> str:
        """Countdown text as on iPhone: no leading zero, and 0:00 only once time is up."""
        mins, secs = divmod(max(0, math.ceil(seconds)), 60)
        return f"{mins}:{secs:02d}"

    # ── Interaction ──────────────────────────────────────────────────
    def on_mouse_press(self, x: int, y: int, state: str):
        if state != "mini_player":
            return
        self._compute_layout(self.island.content_width(), self.island.content_height())
        if self._btn_toggle.contains(x, y):
            self._pressed = ("toggle", time.monotonic())
            self.start_or_pause()
            return
        if self._btn_reset.contains(x, y):
            if not self._is_fresh():
                self._pressed = ("reset", time.monotonic())
                self.reset_timer()
            return
        if not self._is_fresh():
            return  # Presets are hidden while a countdown is in progress
        for r, secs in self._preset_rects:
            if r.contains(x, y):
                self.set_preset(secs)
                return

    # ── Rendering ────────────────────────────────────────────────────
    def _compute_layout(self, w: float, h: float):
        size, margin = 50.0, 26.0
        top = 24.0
        self._btn_toggle = QRectF(margin, top, size, size)
        self._btn_reset = QRectF(margin + size + 12.0, top, size, size)
        self._track = QRectF(margin, h - 50.0, w - margin * 2.0, 28.0)
        seg = self._track.width() / len(self.PRESETS)
        self._preset_rects = [
            (QRectF(self._track.left() + i * seg, self._track.top(), seg, self._track.height()), secs)
            for i, (_label, secs) in enumerate(self.PRESETS)
        ]

    def _progress(self) -> float:
        return max(0.0, min(1.0, self.remaining_s / self.duration_s)) if self.duration_s > 0 else 0.0

    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        finished = time.monotonic() < self._completed_banner_until
        ring = QRectF(13.0, rect.height() / 2.0 - 7.5, 15.0, 15.0)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 159, 10, 70), 2.5))
        painter.drawEllipse(ring)
        span = 1.0 if finished else self._progress()
        if span > 0.0:
            painter.setPen(QPen(ORANGE, 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(ring, 90 * 16, int(360 * 16 * span))

        painter.setPen(ORANGE)
        painter.setFont(ui_font(11, QFont.Weight.DemiBold))
        painter.drawText(
            QRect(34, 0, rect.width() - 49, rect.height()),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "Done" if finished else self._clock(self.remaining_s),
        )

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        self._compute_layout(rect.width(), rect.height())
        finished = not self.running and self.remaining_s <= 0.0

        self._draw_round_button(painter, self._btn_toggle, "toggle", QColor(255, 159, 10, 64), 1.0)
        self._draw_play_pause(painter, self._btn_toggle.center())
        # Cancel has nothing to do until the countdown has started
        cancel = 0.4 + 0.6 * self._counting_t
        self._draw_round_button(painter, self._btn_reset, "reset", white(42), cancel)
        self._draw_cross(painter, self._btn_reset.center(), cancel)

        # Countdown, with a small label sharing its baseline
        text = self._clock(self.remaining_s)
        right, baseline = rect.width() - 26.0, self._btn_toggle.center().y() + 17.0
        big = ui_font(36, QFont.Weight.Light)
        painter.setFont(big)
        painter.setPen(ORANGE)
        text_w = painter.fontMetrics().horizontalAdvance(text)
        painter.drawText(QPointF(right - text_w, baseline), text)
        label = "Done" if finished else ("Paused" if not self.running and not self._is_fresh() else "Timer")
        painter.setFont(ui_font(11, QFont.Weight.Normal))
        label_w = painter.fontMetrics().horizontalAdvance(label)
        painter.drawText(QPointF(right - text_w - 9.0 - label_w, baseline), label)

        base = painter.opacity()
        if self._counting_t < 0.99:
            painter.setOpacity(base * (1.0 - self._counting_t))
            self._draw_presets(painter)
        if self._counting_t > 0.01:
            painter.setOpacity(base * self._counting_t)
            self._draw_progress(painter)
        painter.setOpacity(base)

    def _draw_round_button(self, painter: QPainter, r: QRectF, name: str, color: QColor, strength: float):
        # A pressed button dips slightly and springs back
        age = time.monotonic() - self._pressed[1] if self._pressed[0] == name else PRESS_S
        dip = 2.5 * math.sin(math.pi * age / PRESS_S) if age < PRESS_S else 0.0
        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(color)
        fill.setAlphaF(color.alphaF() * strength)
        painter.setBrush(fill)
        painter.drawEllipse(r.adjusted(dip, dip, -dip, -dip))

    def _draw_play_pause(self, painter: QPainter, c: QPointF):
        painter.setBrush(ORANGE)
        if self.running:
            painter.setPen(Qt.PenStyle.NoPen)
            for x in (c.x() - 7.5, c.x() + 2.5):
                painter.drawRoundedRect(QRectF(x, c.y() - 9.0, 5.0, 18.0), 1.6, 1.6)
        else:
            painter.setPen(QPen(ORANGE, 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPolygon(QPolygonF([
                QPointF(c.x() - 4.5, c.y() - 7.5), QPointF(c.x() + 8.0, c.y()), QPointF(c.x() - 4.5, c.y() + 7.5),
            ]))

    @staticmethod
    def _draw_cross(painter: QPainter, c: QPointF, strength: float):
        painter.setPen(QPen(white(255 * strength), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        a = 6.5
        painter.drawLine(QPointF(c.x() - a, c.y() - a), QPointF(c.x() + a, c.y() + a))
        painter.drawLine(QPointF(c.x() + a, c.y() - a), QPointF(c.x() - a, c.y() + a))

    def _draw_presets(self, painter: QPainter):
        """Segmented control whose thumb glides to the chosen preset."""
        track = self._track
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(white(20))
        painter.drawRoundedRect(track, 14.0, 14.0)
        seg = track.width() / len(self.PRESETS)
        painter.setBrush(white(46))
        painter.drawRoundedRect(QRectF(track.left() + self._thumb * seg + 2, track.top() + 2, seg - 4, track.height() - 4), 12.0, 12.0)
        painter.setFont(ui_font(9, QFont.Weight.DemiBold))
        for i, (r, _secs) in enumerate(self._preset_rects):
            near = max(0.0, 1.0 - abs(self._thumb - i))
            painter.setPen(white(150 + 105 * near))
            painter.drawText(r, Qt.AlignmentFlag.AlignCenter, self.PRESETS[i][0])

    def _draw_progress(self, painter: QPainter):
        bar = QRectF(self._track.left(), self._track.center().y() - 2.0, self._track.width(), 4.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(white(36))
        painter.drawRoundedRect(bar, 2.0, 2.0)
        width = bar.width() * self._progress()
        if width > 0.0:
            painter.setBrush(ORANGE)
            painter.drawRoundedRect(QRectF(bar.left(), bar.top(), max(4.0, width), 4.0), 2.0, 2.0)
