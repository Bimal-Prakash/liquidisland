import json
import logging
import os
from pathlib import Path
# pyrefly: ignore [missing-import]
from PySide6.QtCore import QFileInfo, QMimeData, QPoint, QPointF, QRect, QRectF, Qt, QUrl
# pyrefly: ignore [missing-import]
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDrag,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
# pyrefly: ignore [missing-import]
from PySide6.QtWidgets import QFileIconProvider
from core.module import BaseModule

LOGGER = logging.getLogger("isleglass.shelf")
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".ico"}


def _shelf_store_path() -> Path:
    base = os.getenv("LOCALAPPDATA") or os.getenv("APPDATA") or str(Path.home())
    d = Path(base) / "IsleGlass"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        import tempfile
        d = Path(tempfile.gettempdir()) / "IsleGlass"
        d.mkdir(parents=True, exist_ok=True)
    return d / "shelf.json"


def _fmt_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.0f} KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f} GB"


class ShelfModule(BaseModule):
    """
    AirDrop-style File Drop Shelf for IsleGlass.
    Drag files/folders onto the island to stash with native thumbnails/icons, and drag out into any app.
    """

    def __init__(self, island):
        super().__init__(island)
        self.is_cycleable = True
        self.items: list[str] = []
        self.drag_hovering = False
        self._item_rects: list[tuple[QRectF, str]] = []
        self._share_rect = QRectF()
        self._clear_rect = QRectF()
        self._pressed_path: str | None = None
        self._pressed_share = False
        self._press_pos = QPoint()
        self._hover_pos = QPointF(-1.0, -1.0)
        self._drag_started = False
        self._self_drag_active = False
        self._dropped_on_self = False
        self._icon_provider = None
        self._icon_cache: dict[str, QPixmap] = {}
        self._load_items()

    @property
    def priority(self) -> int:
        return 3

    def is_active(self) -> bool:
        return self.drag_hovering

    def has_live_activity(self) -> bool:
        return self.drag_hovering

    def get_idle_size(self):
        return (124, 36)

    def get_expanded_size(self):
        return (412, 142)

    def _get_preview_pixmap(self, path: str, size: int = 38) -> QPixmap | None:
        cache_key = f"{path}|{size}"
        cached = self._icon_cache.get(cache_key)
        if cached is not None:
            return cached

        pix: QPixmap | None = None
        ext = Path(path).suffix.lower()
        if ext in _IMAGE_EXTS and os.path.isfile(path):
            try:
                img = QImage(path)
                if not img.isNull():
                    scaled = img.scaled(
                        size,
                        size,
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    cx = max(0, (scaled.width() - size) // 2)
                    cy = max(0, (scaled.height() - size) // 2)
                    cropped = scaled.copy(cx, cy, size, size)
                    out = QPixmap(size, size)
                    out.fill(Qt.GlobalColor.transparent)
                    p = QPainter(out)
                    p.setRenderHint(QPainter.RenderHint.Antialiasing)
                    clip = QPainterPath()
                    clip.addRoundedRect(QRectF(0, 0, size, size), 8.0, 8.0)
                    p.setClipPath(clip)
                    p.drawImage(0, 0, cropped)
                    p.end()
                    pix = out
            except Exception:
                pix = None

        if pix is None:
            try:
                if self._icon_provider is None:
                    self._icon_provider = QFileIconProvider()
                icon = self._icon_provider.icon(QFileInfo(path))
                if not icon.isNull():
                    pix = icon.pixmap(size, size)
            except Exception:
                pix = None

        if pix is not None:
            if len(self._icon_cache) > 32:
                self._icon_cache.clear()
            self._icon_cache[cache_key] = pix
        return pix

    def _load_items(self):
        try:
            p = _shelf_store_path()
            if p.exists():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    self.items = [str(x) for x in raw if os.path.exists(str(x))][:8]
        except Exception as exc:
            LOGGER.debug("Failed loading shelf items: %s", exc)

    def _save_items(self):
        try:
            _shelf_store_path().write_text(json.dumps(self.items[:8]), encoding="utf-8")
        except Exception as exc:
            LOGGER.debug("Failed saving shelf items: %s", exc)

    def add_paths(self, paths: list[str]):
        existing = {os.path.normcase(os.path.abspath(x)): x for x in self.items}
        for p in paths:
            norm = os.path.normpath(p)
            if not os.path.exists(norm):
                continue
            key = os.path.normcase(os.path.abspath(norm))
            if key in existing:
                old = existing[key]
                if old in self.items:
                    self.items.remove(old)
            self.items.insert(0, norm)
            existing[key] = norm
        self.items = self.items[:8]
        self._save_items()
        if hasattr(self.island, "update"):
            self.island.update()

    def clear_items(self):
        self.items.clear()
        self._save_items()

    def remove_item(self, path: str):
        self.items = [p for p in self.items if p != path]
        self._save_items()

    def prune_missing(self) -> bool:
        if not self.items:
            return False
        kept = [p for p in self.items if os.path.exists(p)]
        if len(kept) != len(self.items):
            removed = set(self.items) - set(kept)
            self.items = kept
            for p in removed:
                for k in [ck for ck in self._icon_cache if ck.startswith(f"{p}|")]:
                    self._icon_cache.pop(k, None)
            self._save_items()
            return True
        return False

    def on_tick(self, anim_step: int):
        if self.items and (anim_step % 15 == 0):
            if self.prune_missing() and hasattr(self.island, "update"):
                self.island.update()

    def copy_paths_to_clipboard(self):
        if not self.items:
            return
        try:
            # pyrefly: ignore [missing-import]
            from PySide6.QtWidgets import QApplication
            cb = QApplication.clipboard()
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(p) for p in self.items if os.path.exists(p)])
            mime.setText("\n".join(self.items))
            cb.setMimeData(mime)
        except Exception as exc:
            LOGGER.debug("Clipboard copy failed: %s", exc)

    def _start_system_drag(self, paths):
        valid = [p for p in (paths if isinstance(paths, list) else [paths]) if os.path.exists(p)]
        if not valid:
            return
        self._self_drag_active = True
        self._dropped_on_self = False
        try:
            drag = QDrag(self.island)
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(p) for p in valid])
            drag.setMimeData(mime)
            preview = self._get_preview_pixmap(valid[0], 42)
            if preview is not None:
                drag.setPixmap(preview)
                drag.setHotSpot(QPoint(preview.width() // 2, preview.height() // 2))
            action = drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.MoveAction)
            if action == Qt.DropAction.MoveAction and not self._dropped_on_self:
                valid_keys = {os.path.normcase(os.path.abspath(p)) for p in valid}
                self.items = [
                    p for p in self.items if os.path.normcase(os.path.abspath(p)) not in valid_keys
                ]
                self._save_items()
            self.prune_missing()
        finally:
            self._self_drag_active = False
            self._dropped_on_self = False
            self._drag_started = False
            self.drag_hovering = False
            if hasattr(self.island, "update"):
                self.island.update()

    def share_all_items(self):
        valid = [p for p in self.items if os.path.exists(p)]
        if not valid:
            return
        from core.win_share import share_files_via_windows
        ok, msg = share_files_via_windows(valid, anchor_widget=self.island)
        if not ok:
            LOGGER.info("Windows Share fallback to clipboard (%s)", msg)
            self.copy_paths_to_clipboard()

    # ── Interaction ──────────────────────────────────────────────────
    def on_mouse_press(self, x: int, y: int, state: str):
        if state != "mini_player":
            return
        pt = QPoint(int(x), int(y))
        if self._share_rect.contains(x, y) and self.items:
            self._pressed_share = True
            self._press_pos = pt
            self._drag_started = False
            return
        if self._clear_rect.contains(x, y) and self.items:
            self.clear_items()
            return
        for r, path in self._item_rects:
            if r.contains(x, y):
                self._pressed_path = path
                self._press_pos = pt
                self._drag_started = False
                return

    def on_mouse_move(self, x: int, y: int, state: str):
        self._hover_pos = QPointF(float(x), float(y))
        if state == "mini_player" and not self._drag_started and (self._pressed_path or self._pressed_share):
            dx = x - self._press_pos.x()
            dy = y - self._press_pos.y()
            if (dx * dx + dy * dy) >= 36:
                self._drag_started = True
                if self._pressed_share:
                    self._pressed_share = False
                    self._start_system_drag(list(self.items))
                elif self._pressed_path:
                    target = self._pressed_path
                    self._pressed_path = None
                    self._start_system_drag(target)

    def on_mouse_release(self, x: int, y: int, state: str):
        if state == "mini_player" and self._pressed_share and not self._drag_started:
            self._pressed_share = False
            self.share_all_items()
            self._drag_started = False
            return
        if state == "mini_player" and self._pressed_path and not self._drag_started:
            target = self._pressed_path
            self._pressed_path = None
            try:
                if os.path.exists(target):
                    os.startfile(target)
                else:
                    self.remove_item(target)
            except Exception as exc:
                LOGGER.debug("Failed opening shelf item %s: %s", target, exc)
        self._pressed_share = False
        self._pressed_path = None
        self._drag_started = False

    # ── Vector Tray Icon ─────────────────────────────────────────────
    @staticmethod
    def _draw_tray_glyph(painter: QPainter, cx: float, cy: float, size: float, col: QColor, active: bool = False):
        s = size * 0.44
        pw = max(1.6, size * 0.085)
        pen = QPen(col, pw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Clean Apple-style open inbox/tray U-cup
        cup = QPainterPath()
        cup.moveTo(cx - s, cy + s * 0.08)
        cup.lineTo(cx - s, cy + s * 0.62)
        cup.quadTo(cx - s, cy + s * 0.92, cx - s * 0.62, cy + s * 0.92)
        cup.lineTo(cx + s * 0.62, cy + s * 0.92)
        cup.quadTo(cx + s, cy + s * 0.92, cx + s, cy + s * 0.62)
        cup.lineTo(cx + s, cy + s * 0.08)
        painter.drawPath(cup)

        # Downward arrow floating into the tray
        arr_y = cy + (0.12 * s if active else -0.05 * s)
        painter.drawLine(QPointF(cx, arr_y - s * 0.88), QPointF(cx, arr_y + s * 0.35))
        painter.drawLine(QPointF(cx - s * 0.38, arr_y - s * 0.02), QPointF(cx, arr_y + s * 0.38))
        painter.drawLine(QPointF(cx + s * 0.38, arr_y - s * 0.02), QPointF(cx, arr_y + s * 0.38))

    # ── Rendering ────────────────────────────────────────────────────
    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        self.prune_missing()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        count = len(self.items)
        cy = rect.height() / 2.0

        if not count:
            self._draw_tray_glyph(painter, rect.width() / 2.0, cy, 22.0, QColor(225, 232, 244, 215))
            painter.restore()
            return

        # Left mini file icon preview + right subtle count pill (mirrors Media idle symmetry)
        pix = self._get_preview_pixmap(self.items[0], 22)
        if pix is not None:
            painter.drawPixmap(9, int(round((rect.height() - 22) / 2.0)), pix)
        else:
            self._draw_tray_glyph(painter, 20.0, cy, 20.0, QColor(225, 232, 244))

        badge_r = QRectF(rect.width() - 34, (rect.height() - 18) / 2.0, 24, 18)
        painter.setBrush(QColor(255, 255, 255, 28))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(badge_r, 9.0, 9.0)
        painter.setPen(QColor(235, 242, 255))
        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.DemiBold))
        painter.drawText(badge_r, Qt.AlignmentFlag.AlignCenter, str(count))
        painter.restore()

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        self.prune_missing()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = rect.width(), rect.height()

        if self.drag_hovering or not self.items:
            # Sleek glowing center drop invitation
            cx, cy = w / 2.0, h * 0.36
            glow_r = 46.0 if self.drag_hovering else 38.0
            grad = QRadialGradient(QPointF(cx, cy), glow_r)
            if self.drag_hovering:
                grad.setColorAt(0.0, QColor(56, 189, 248, 90))
                grad.setColorAt(1.0, QColor(56, 189, 248, 0))
            else:
                grad.setColorAt(0.0, QColor(255, 255, 255, 34))
                grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setBrush(QBrush(grad))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

            icon_col = QColor(125, 224, 255) if self.drag_hovering else QColor(235, 242, 255, 225)
            self._draw_tray_glyph(painter, cx, cy, 42.0, icon_col, active=self.drag_hovering)

            painter.setFont(QFont("Segoe UI", 12, QFont.Weight.DemiBold))
            painter.setPen(QColor(255, 255, 255) if self.drag_hovering else QColor(225, 232, 245))
            main_txt = "Release to Drop" if self.drag_hovering else "Drop Files Here"
            painter.drawText(QRectF(20, h - 44, w - 40, 26), Qt.AlignmentFlag.AlignCenter, main_txt)

            self._item_rects = []
            self._share_rect = QRectF()
            self._clear_rect = QRectF()
            painter.restore()
            return

        # Populated IsleDrop header
        painter.setPen(QColor(245, 248, 255))
        painter.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        hdr_txt = f"IsleDrop • {len(self.items)}"
        painter.drawText(QRect(18, 10, 220, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, hdr_txt)

        self._share_rect = QRectF(w - 126, 11, 58, 20)
        self._clear_rect = QRectF(w - 62, 11, 46, 20)

        for r_btn, txt, base_a, border_a in (
            (self._share_rect, "Share", 36, 65),
            (self._clear_rect, "Clear", 18, 26),
        ):
            hov = r_btn.contains(self._hover_pos)
            painter.setBrush(QColor(255, 255, 255, base_a + (22 if hov else 0)))
            painter.setPen(QPen(QColor(255, 255, 255, border_a + (30 if hov else 0)), 1.0))
            painter.drawRoundedRect(r_btn, 10.0, 10.0)
            painter.setPen(QColor(245, 248, 255))
            painter.setFont(QFont("Segoe UI", 8, QFont.Weight.DemiBold))
            painter.drawText(r_btn, Qt.AlignmentFlag.AlignCenter, txt)

        # Clean up to 4 Apple-style native-icon file tiles
        self._item_rects = []
        shown = self.items[:4]
        zone_x, zone_y = 16.0, 38.0
        zone_w, zone_h = w - 32.0, h - 50.0
        gap = 8.0
        card_w = min(92.0, (zone_w - gap * (len(shown) - 1)) / len(shown))
        total_row_w = card_w * len(shown) + gap * (len(shown) - 1)
        start_x = (w - total_row_w) / 2.0

        for idx, path in enumerate(shown):
            cx = start_x + idx * (card_w + gap)
            cr = QRectF(cx, zone_y, card_w, zone_h)
            self._item_rects.append((cr, path))
            hov = cr.contains(self._hover_pos)

            painter.setBrush(QColor(255, 255, 255, 32 if hov else 16))
            painter.setPen(QPen(QColor(255, 255, 255, 78 if hov else 26), 1.0))
            painter.drawRoundedRect(cr, 14.0, 14.0)

            # Native Windows file icon or crisp rounded image preview
            icon_sz = 38
            pix = self._get_preview_pixmap(path, icon_sz)
            ix = int(round(cr.center().x() - icon_sz / 2.0))
            iy = int(round(cr.top() + 10.0))
            if pix is not None:
                painter.drawPixmap(ix, iy, pix)
            else:
                self._draw_tray_glyph(painter, cr.center().x(), iy + icon_sz / 2.0, 28.0, QColor(210, 220, 238))

            name = os.path.basename(path) or path
            f_name = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
            painter.setFont(f_name)
            painter.setPen(QColor(250, 252, 255))
            elided = QFontMetrics(f_name).elidedText(name, Qt.TextElideMode.ElideMiddle, int(cr.width() - 12))
            painter.drawText(
                QRectF(cr.left() + 6, cr.top() + 52, cr.width() - 12, 18),
                Qt.AlignmentFlag.AlignCenter,
                elided,
            )

            sub = "Folder" if os.path.isdir(path) else _fmt_size(os.path.getsize(path) if os.path.exists(path) else 0)
            painter.setFont(QFont("Segoe UI", 7))
            painter.setPen(QColor(150, 160, 178))
            painter.drawText(
                QRectF(cr.left() + 6, cr.top() + 70, cr.width() - 12, 14),
                Qt.AlignmentFlag.AlignCenter,
                sub,
            )

        painter.restore()
