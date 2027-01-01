import time
import math
import threading
import asyncio
import ctypes
import logging
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QPainter, QColor, QFont, QBrush, QTransform, QImage, QPixmap, QPolygon, QPen, QFontMetrics, QLinearGradient, QRadialGradient
# pyrefly: ignore [missing-import]
from PySide6.QtCore import QRect, QRectF, Qt, QPoint, QPointF, QSettings
from core.module import BaseModule
from core.lyrics import LyricsManager

LOGGER = logging.getLogger("isleglass.media")

try:
    # pyrefly: ignore [missing-import]
    from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as MediaManager
    WINSDK_AVAILABLE = True
except ImportError:
    WINSDK_AVAILABLE = False

class MediaModule(BaseModule):
    """
    Handles media polling, playback controls, and visualizing track info.
    """
    
    def __init__(self, island):
        super().__init__(island)
        self.media_app_name = ""
        self.media_title = ""
        self.media_artist = ""
        self.media_album = ""
        self.media_pos = 0.0
        self.media_end = 0.0
        self.is_playing = False
        self.media_thumb_bytes = b""
        self.media_thumb_pixmap = None
        self._thumb_cache: dict[tuple[int, int], QPixmap] = {}
        self._pending_thumb_image: QImage | None = None
        self._clear_thumb_pixmap = False
        
        self.accent_color = QColor(232, 236, 244)
        self.dragging_progress = False
        self.drag_pct = 0.0
        self._hover_pos = QPointF(-1.0, -1.0)
        
        self.poll_thread = None
        self._running = False

        # Live synced lyrics state (LRCLIB + optional local .lrc folder)
        settings = QSettings("IsleGlass", "Settings")
        raw_lyrics_val = settings.value("live_lyrics_enabled", True)
        self.live_lyrics_enabled = (
            raw_lyrics_val if isinstance(raw_lyrics_val, bool)
            else str(raw_lyrics_val).strip().lower() in ("1", "true", "yes", "on")
        )
        self.lyrics_source_mode = str(settings.value("lyrics_source_mode", "hybrid")).lower()
        if self.lyrics_source_mode not in ("hybrid", "local"):
            self.lyrics_source_mode = "hybrid"
        self.lyrics_local_dir = str(settings.value("lyrics_local_dir", "") or "")
        self.lyrics_stage = False
        self._lyrics = LyricsManager(
            on_update=self._on_lyrics_update,
            source_mode=self.lyrics_source_mode,
            local_dir=self.lyrics_local_dir,
        )
        self._lyric_anim_key = (-1, "")
        self._lyric_anim_start_t = 0.0
        self._lyric_anim_duration_s = 0.22
        self._lyrics_btn_rect = QRect()
        self._last_expanded_size = (412, 142)
        self._lyrics_dirty = False
        
    @property
    def priority(self) -> int:
        return 10

    def is_active(self) -> bool:
        return (self.media_end > 0 or self.media_app_name != "")

    def get_idle_size(self):
        return (138, 36)

    def _on_lyrics_update(self):
        self._lyrics_dirty = True

    def set_lyrics_source_config(self, source_mode: str, local_dir: str = ""):
        mode = source_mode if source_mode in ("hybrid", "local") else "hybrid"
        ldir = (local_dir or "").strip()
        settings = QSettings("IsleGlass", "Settings")
        settings.setValue("lyrics_source_mode", mode)
        settings.setValue("lyrics_local_dir", ldir)
        self.lyrics_source_mode = mode
        self.lyrics_local_dir = ldir
        self._lyrics.set_source_config(mode, ldir)
        if self.media_title and self.live_lyrics_enabled:
            self._get_lyrics_snapshot(trigger_fetch=True)
        self._sync_expanded_geometry()

    def set_live_lyrics_enabled(self, enabled: bool):
        self.live_lyrics_enabled = bool(enabled)
        QSettings("IsleGlass", "Settings").setValue("live_lyrics_enabled", self.live_lyrics_enabled)
        if not self.live_lyrics_enabled:
            self.lyrics_stage = False
        elif self.media_title:
            self._get_lyrics_snapshot(trigger_fetch=True)
        self._sync_expanded_geometry()

    def _sync_expanded_geometry(self):
        if (
            self.island.active_module is self
            and self.island.current_state == "mini_player"
        ):
            new_size = self.get_expanded_size()
            if new_size != self._last_expanded_size:
                self._last_expanded_size = new_size
                self.island.state_changed_signal.emit("mini_player")
            else:
                self.island.update()

    def _get_lyrics_snapshot(self, trigger_fetch: bool = True) -> dict:
        if not self.media_title:
            return {
                "status": "none",
                "current": "",
                "prev": "",
                "next": "",
                "line_progress": 0.0,
                "index": -1,
            }
        return self._lyrics.get_snapshot(
            self.media_title,
            self.media_artist,
            self.media_pos,
            album=self.media_album,
            duration_s=self.media_end,
            trigger_fetch=trigger_fetch and self.live_lyrics_enabled,
        )

    def get_expanded_size(self):
        if self.lyrics_stage:
            lyr = self._get_lyrics_snapshot(trigger_fetch=False)
            cur = str(lyr.get("current") or "").strip()
            prv = str(lyr.get("prev") or "").strip()
            nxt = str(lyr.get("next") or "").strip()
            max_len = max(len(cur), len(prv), len(nxt))
            if len(cur) > 96 or max_len > 105:
                return (496, 198)
            return (468, 182)
        return (412, 142)

    def get_accent_color(self) -> QColor:
        return self._resolved_accent_color()

    def _resolved_accent_color(self) -> QColor:
        if isinstance(self.accent_color, QColor) and self.accent_color.isValid():
            return self.accent_color
        return QColor(232, 236, 244)

    @staticmethod
    def _blend_colors(c1: QColor, c2: QColor, t: float, alpha: int | None = None) -> QColor:
        u = max(0.0, min(1.0, float(t)))
        r = int(round(c1.red() * (1.0 - u) + c2.red() * u))
        g = int(round(c1.green() * (1.0 - u) + c2.green() * u))
        b = int(round(c1.blue() * (1.0 - u) + c2.blue() * u))
        a = int(alpha) if alpha is not None else int(round(c1.alpha() * (1.0 - u) + c2.alpha() * u))
        return QColor(r, g, b, max(0, min(255, a)))

    def on_start(self):
        if WINSDK_AVAILABLE:
            self._running = True
            self.poll_thread = threading.Thread(target=self.start_media_poller, daemon=True)
            self.poll_thread.start()

    def on_stop(self):
        self._running = False

    def _flush_pending_thumb(self):
        if self._clear_thumb_pixmap:
            self._clear_thumb_pixmap = False
            self._pending_thumb_image = None
            self.media_thumb_pixmap = None
            return
        img = self._pending_thumb_image
        if img is not None:
            self._pending_thumb_image = None
            self.media_thumb_pixmap = QPixmap.fromImage(img) if not img.isNull() else None

    def on_tick(self, anim_step):
        self._flush_pending_thumb()
        now = time.time()
        if not self.dragging_progress and self.media_end > 0:
            if hasattr(self, 'last_anim_time'):
                dt = now - self.last_anim_time
                if self.is_playing:
                    self.media_pos = min(self.media_end, self.media_pos + dt)
        self.last_anim_time = now
        if self._lyrics_dirty:
            self._lyrics_dirty = False
            self._sync_expanded_geometry()

    def start_media_poller(self):
        asyncio.run(self.poll_media())
        
    async def poll_media(self):
        current_title_for_thumb = ""
        current_thumbnail_bytes = b""
        try:
            try:
                ctypes.windll.combase.RoInitialize(1)
            except Exception:
                try:
                    ctypes.windll.ole32.CoInitialize(None)
                except Exception:
                    pass
                    
            manager = await MediaManager.request_async()
            while self._running:
                try:
                    session = manager.get_current_session()
                    if not session:
                        sessions = manager.get_sessions()
                        if sessions and len(sessions) > 0:
                            session = sessions[0]
                            
                    if session:
                        info = await session.try_get_media_properties_async()
                        app_id = session.source_app_user_model_id
                        app_name = app_id.split("!")[-1].split(".exe")[0].capitalize()
                        
                        playback_info = session.get_playback_info()
                        playing = (playback_info.playback_status == 4) if playback_info else False
                        
                        timeline = session.get_timeline_properties()
                        pos = timeline.position.total_seconds() if timeline else -1.0
                        end = timeline.end_time.total_seconds() if timeline else -1.0
                        
                        try:
                            if info.title != current_title_for_thumb:
                                current_title_for_thumb = info.title
                                if info.thumbnail:
                                    # pyrefly: ignore [missing-import]
                                    from winsdk.windows.storage.streams import DataReader, Buffer
                                    stream = await info.thumbnail.open_read_async()
                                    buffer = Buffer(stream.size)
                                    await stream.read_async(buffer, stream.size, 0)
                                    reader = DataReader.from_buffer(buffer)
                                    current_thumbnail_bytes = bytes(reader.read_buffer(buffer.length))
                                else:
                                    current_thumbnail_bytes = b""
                        except Exception:
                            current_thumbnail_bytes = b""
                            
                        album_title = getattr(info, "album_title", "") or ""
                        # Update data in thread-safe way by relying on Qt event loop or just direct assignment
                        # Modifying primitive attributes from threads is safe.
                        # Wait, we need to handle debounce and extraction like main.py
                        self.update_media(app_name, info.title, info.artist, playing, pos, end, current_thumbnail_bytes, album_title)
                    else:
                        self.update_media("", "", "", False, 0.0, 0.0, b"", "")
                        
                except Exception:
                    pass
                await asyncio.sleep(0.5)
        except Exception:
            pass

    def update_media(self, app, title, artist, playing, pos, end, thumb_bytes, album=""):
        self.media_app_name = app
        self.media_title = title
        self.media_artist = artist
        self.media_album = album or ""
        
        if hasattr(self, 'last_toggle_time') and time.time() - self.last_toggle_time < 1.5:
            playing = self.is_playing
            
        track_sig = (title, artist)
        is_new_track = (not hasattr(self, '_last_track_sig') or self._last_track_sig != track_sig)
        self._last_track_sig = track_sig

        has_timeline = (pos >= 0.0 and end >= 0.0)
        if has_timeline:
            if not hasattr(self, 'last_raw_pos'):
                self.last_raw_pos = -1.0
            is_fresh_update = (pos != self.last_raw_pos) or is_new_track
            self.last_raw_pos = pos
            
            if is_new_track and hasattr(self, 'last_seek_time'):
                self.last_seek_time = 0
                
            if hasattr(self, 'last_seek_time') and time.time() - self.last_seek_time < 1.5:
                pos = getattr(self, 'seek_target_pos', self.media_pos)
            else:
                if not hasattr(self, 'media_pos') or is_new_track:
                    self.media_pos = pos
                elif is_fresh_update:
                    if abs(self.media_pos - pos) > 0.5:
                        self.media_pos = pos
            self.media_end = end
        elif is_new_track:
            self.media_pos = 0.0
            self.media_end = 0.0
                    
        self.is_playing = playing
        
        if thumb_bytes and thumb_bytes != self.media_thumb_bytes:
            self.media_thumb_bytes = thumb_bytes
            img = QImage.fromData(thumb_bytes)
            if not img.isNull():
                self.accent_color = self.extract_album_accent_color(img)
                self._pending_thumb_image = img
                self._clear_thumb_pixmap = False
            else:
                self.accent_color = QColor(232, 236, 244)
                self._pending_thumb_image = None
                self._clear_thumb_pixmap = True
        elif not thumb_bytes and self.media_thumb_bytes:
            self.media_thumb_bytes = b""
            self._pending_thumb_image = None
            self._clear_thumb_pixmap = True
            self.accent_color = QColor(232, 236, 244)

        if is_new_track and self.live_lyrics_enabled and title:
            self._lyrics.get_snapshot(
                title,
                artist,
                self.media_pos,
                album=self.media_album,
                duration_s=self.media_end,
                trigger_fetch=True,
            )

    def extract_album_accent_color(self, img: QImage) -> QColor:
        if img.isNull():
            return QColor(232, 236, 244)

        scaled = img.scaled(16, 16, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        
        best_color = None
        max_score = -1.0
        
        total_r, total_g, total_b = 0, 0, 0
        pixel_count = 16 * 16

        for x in range(16):
            for y in range(16):
                c = scaled.pixelColor(x, y)
                r, g, b = c.red(), c.green(), c.blue()
                total_r += r
                total_g += g
                total_b += b

                sat = c.hsvSaturationF()
                val = c.valueF()

                # Score vibrant colors that aren't pitch black or stark white
                if 0.15 <= val <= 0.95 and sat >= 0.10:
                    score = sat * 2.5 + val
                    if score > max_score:
                        max_score = score
                        best_color = c

        if not best_color:
            avg_r = total_r // pixel_count
            avg_g = total_g // pixel_count
            avg_b = total_b // pixel_count
            best_color = QColor(avg_r, avg_g, avg_b)

        h, s, v, a = best_color.getHsv()
        if h < 0 or s < 24:
            return QColor(232, 236, 244)
        if v < 170:
            best_color.setHsv(h, max(s, 145), 192, a)

        return best_color

    def _scaled_thumb(self, size: int) -> QPixmap:
        """Smooth-scaled artwork, cached because it is drawn on every animation frame."""
        key = (self.media_thumb_pixmap.cacheKey(), size)
        if key not in self._thumb_cache:
            self._thumb_cache = {k: v for k, v in self._thumb_cache.items() if k[0] == key[0]}
            self._thumb_cache[key] = self.media_thumb_pixmap.scaled(
                size, size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
            )
        return self._thumb_cache[key]

    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        self._flush_pending_thumb()
        art_size = 24
        art_x, art_y = 7, (rect.height() - art_size) // 2
        if self.media_thumb_pixmap:
            scaled_pix = self._scaled_thumb(art_size)
            crop_rect = QRect((scaled_pix.width() - art_size) // 2, (scaled_pix.height() - art_size) // 2, art_size, art_size)
            brush = QBrush(scaled_pix.copy(crop_rect))
            brush.setTransform(QTransform().translate(art_x, art_y))
            painter.setBrush(brush)
        else:
            painter.setBrush(QColor(200, 200, 200, 200))
        painter.setPen(QPen(QColor(255, 255, 255, 34), 0.8))
        painter.drawRoundedRect(art_x, art_y, art_size, art_size, int(art_size/2), int(art_size/2))
        
        vis_x = rect.width() - 28
        painter.setPen(Qt.PenStyle.NoPen)
        if self.is_playing:
            painter.setBrush(self._resolved_accent_color())
            for i in range(4):
                h = 3 + 7 * abs(math.cos((anim_step * 0.15) + (i * 0.8)))
                y = (rect.height() - h) / 2
                painter.drawRoundedRect(int(vis_x + (i*4)), int(y), 2, int(h), 1, 1)
        else:
            painter.setBrush(QColor(180, 188, 204, 155))
            for i in range(4):
                h = 3
                y = (rect.height() - h) / 2
                painter.drawRoundedRect(int(vis_x + (i*4)), int(y), 2, int(h), 1, 1)

    def _get_expanded_layout(self, width: int, height: int, has_inline_lyric: bool):
        is_stage = self.lyrics_stage
        bar_y = height - (48 if is_stage else (48 if has_inline_lyric else 52))
        button_y = height - (22 if (is_stage or has_inline_lyric) else 24)
        line_x = 54 if is_stage else 56
        line_w = max(80, width - (line_x * 2))
        btn_w, btn_h = (26, 20) if is_stage else (24, 19)
        vis_x = width - (36 if is_stage else 38)
        ly_x = vis_x - btn_w - 10
        if is_stage:
            art_x, art_y, art_size = 18, 10, 26
            ly_y = art_y + (art_size - btn_h) // 2
        else:
            art_x, art_y, art_size = 18, 12, 44
            ly_y = art_y + (art_size - btn_h) // 2
        return {
            "is_stage": is_stage,
            "art_x": art_x,
            "art_y": art_y,
            "art_size": art_size,
            "vis_x": vis_x,
            "btn_rect": QRect(ly_x, ly_y, btn_w, btn_h),
            "bar_y": bar_y,
            "line_x": line_x,
            "line_w": line_w,
            "button_y": button_y,
        }

    def _draw_lyrics_badge(self, painter: QPainter, btn_rect: QRect, has_lyrics: bool, active_stage: bool, accent: QColor, hovered: bool = False):
        painter.save()
        radius = btn_rect.height() / 2.0
        lum = 0.299 * accent.red() + 0.587 * accent.green() + 0.114 * accent.blue()
        hi_col = self._blend_colors(accent, QColor(255, 255, 255), 0.30)

        if active_stage:
            fill_col = self._blend_colors(accent, QColor(255, 255, 255), 0.10 if hovered else 0.0, alpha=245 if hovered else 228)
            painter.setBrush(fill_col)
            painter.setPen(Qt.PenStyle.NoPen)
            icon_col = QColor(14, 14, 18, 250) if lum >= 148.0 else QColor(255, 255, 255, 250)
        else:
            if has_lyrics:
                bg_col = QColor(accent.red(), accent.green(), accent.blue(), 52 if hovered else 32)
                border_col = QColor(accent.red(), accent.green(), accent.blue(), 150 if hovered else 96)
                icon_col = QColor(hi_col.red(), hi_col.green(), hi_col.blue(), 248)
            else:
                bg_col = QColor(255, 255, 255, 36 if hovered else 20)
                border_col = QColor(255, 255, 255, 78 if hovered else 40)
                icon_col = QColor(195, 200, 212, 225 if hovered else 195)
            painter.setBrush(bg_col)
            painter.setPen(QPen(border_col, 1.0))
        painter.drawRoundedRect(QRectF(btn_rect), radius, radius)

        cx = btn_rect.center().x()
        cy = btn_rect.center().y()
        bw, bh = 7.0, 5.2
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(icon_col, 1.3))
        painter.drawRoundedRect(QRectF(cx - bw, cy - bh, bw * 2.0, bh * 2.0), 2.4, 2.4)
        lw = bw * 0.56
        step = bh * 0.42
        painter.drawLine(QPoint(int(round(cx - lw)), int(round(cy - step))), QPoint(int(round(cx + lw)), int(round(cy - step))))
        painter.drawLine(QPoint(int(round(cx - lw)), int(round(cy))), QPoint(int(round(cx + lw * 0.72)), int(round(cy))))
        painter.drawLine(QPoint(int(round(cx - lw)), int(round(cy + step))), QPoint(int(round(cx + lw * 0.42)), int(round(cy + step))))
        painter.restore()

    def _wrap_lines(self, metrics: QFontMetrics, text: str, max_w: int, max_lines: int) -> list[str]:
        words = (text or "").split()
        if not words or max_lines <= 0:
            return []
        lines = []
        current = ""
        for idx, word in enumerate(words):
            trial = f"{current} {word}".strip() if current else word
            if metrics.horizontalAdvance(trial) <= max_w:
                current = trial
                continue
            if current:
                lines.append(current)
                current = word
            else:
                lines.append(metrics.elidedText(word, Qt.TextElideMode.ElideRight, max_w))
                current = ""
            if len(lines) == max_lines - 1 and current:
                rest = " ".join([current] + words[idx + 1:])
                lines.append(metrics.elidedText(rest, Qt.TextElideMode.ElideRight, max_w))
                return lines
            if len(lines) >= max_lines:
                return lines[:max_lines]
        if current and len(lines) < max_lines:
            lines.append(metrics.elidedText(current, Qt.TextElideMode.ElideRight, max_w))
        return lines[:max_lines]

    def _draw_lyrics_zone(
        self,
        painter: QPainter,
        rect: QRect,
        zone_top: int,
        zone_bot: int,
        is_stage: bool,
        lyr: dict,
        ease_b: float,
        slide_dy: float,
        accent: QColor,
    ):
        lyr_status = str(lyr.get("status") or "none")
        lyr_cur = str(lyr.get("current") or "").strip()
        lyr_prev = str(lyr.get("prev") or "").strip()
        lyr_next = str(lyr.get("next") or "").strip()
        max_w = max(120, rect.width() - 48)

        painter.save()
        if not is_stage:
            if not lyr_cur:
                painter.restore()
                return
            f_inl = QFont('Segoe UI', 10, QFont.Weight.DemiBold)
            painter.setFont(f_inl)
            fm = QFontMetrics(f_inl)
            avail_inl = max(16, zone_bot - zone_top)
            max_inl_lines = 2 if avail_inl >= 34 else 1
            lines = self._wrap_lines(fm, lyr_cur, max_w, max_inl_lines)
            lh = fm.height() + 1
            total_h = len(lines) * lh
            mid_y = (zone_top + zone_bot) / 2.0 + (slide_dy * 0.7)
            y0 = mid_y - total_h / 2.0
            alpha = int(90 + 165 * ease_b)
            inl_col = self._blend_colors(QColor(255, 255, 255), accent, 0.22, alpha=alpha)
            painter.setPen(inl_col)
            for i, ln in enumerate(lines):
                painter.drawText(QRect(24, int(round(y0 + i * lh)), rect.width() - 48, lh), Qt.AlignmentFlag.AlignCenter, ln)
            painter.restore()
            return

        if not lyr_cur:
            msg = "Fetching synced lyrics…" if lyr_status == "loading" else "No synced lyrics for this track"
            f_fb = QFont('Segoe UI', 11, QFont.Weight.DemiBold)
            painter.setFont(f_fb)
            painter.setPen(QColor(186, 190, 200, 235))
            painter.drawText(QRect(24, zone_top, rect.width() - 48, max(24, zone_bot - zone_top)), Qt.AlignmentFlag.AlignCenter, msg)
            painter.restore()
            return

        avail_h = max(44, zone_bot - zone_top)
        f_prev = QFont('Segoe UI', 10)
        f_cur = QFont('Segoe UI', 12, QFont.Weight.Bold)
        f_next = QFont('Segoe UI', 10, QFont.Weight.DemiBold)
        fm_prev, fm_cur, fm_next = QFontMetrics(f_prev), QFontMetrics(f_cur), QFontMetrics(f_next)

        cur_lines = self._wrap_lines(fm_cur, lyr_cur, max_w, 3)
        if len(cur_lines) >= 3 and fm_cur.horizontalAdvance(lyr_cur) > max_w * 2.1:
            f_cur = QFont('Segoe UI', 11, QFont.Weight.Bold)
            fm_cur = QFontMetrics(f_cur)
            cur_lines = self._wrap_lines(fm_cur, lyr_cur, max_w, 3)

        prev_lines = self._wrap_lines(fm_prev, lyr_prev, max_w, 2) if lyr_prev else []
        next_lines = self._wrap_lines(fm_next, lyr_next, max_w, 2) if lyr_next else []

        lh_side = fm_prev.height() + 1
        lh_cur = fm_cur.height() + 2
        gap_blk = 6

        def measure_h(p_ls, c_ls, n_ls):
            h = len(c_ls) * lh_cur
            if p_ls:
                h += len(p_ls) * lh_side + gap_blk
            if n_ls:
                h += len(n_ls) * lh_side + gap_blk
            return h

        if measure_h(prev_lines, cur_lines, next_lines) > avail_h and len(prev_lines) > 1:
            prev_lines = self._wrap_lines(fm_prev, lyr_prev, max_w, 1)
        if measure_h(prev_lines, cur_lines, next_lines) > avail_h and len(next_lines) > 1:
            next_lines = self._wrap_lines(fm_next, lyr_next, max_w, 1)
        if measure_h(prev_lines, cur_lines, next_lines) > avail_h and prev_lines:
            prev_lines = []

        total_h = measure_h(prev_lines, cur_lines, next_lines)
        cur_y = (zone_top + zone_bot) / 2.0 - total_h / 2.0

        if prev_lines:
            painter.setFont(f_prev)
            painter.setPen(self._blend_colors(QColor(145, 148, 158), accent, 0.10, alpha=int(215 * (0.55 + 0.45 * ease_b))))
            dy_p = slide_dy * 0.6
            for ln in prev_lines:
                painter.drawText(QRect(24, int(round(cur_y + dy_p)), rect.width() - 48, lh_side), Qt.AlignmentFlag.AlignCenter, ln)
                cur_y += lh_side
            cur_y += gap_blk

        painter.setFont(f_cur)
        cur_col = self._blend_colors(QColor(255, 255, 255), accent, 0.12, alpha=int(95 + 160 * ease_b))
        painter.setPen(cur_col)
        for ln in cur_lines:
            painter.drawText(QRect(24, int(round(cur_y + slide_dy)), rect.width() - 48, lh_cur), Qt.AlignmentFlag.AlignCenter, ln)
            cur_y += lh_cur

        if next_lines:
            cur_y += gap_blk
            painter.setFont(f_next)
            painter.setPen(self._blend_colors(QColor(190, 194, 204), accent, 0.10, alpha=int(80 + 160 * ease_b)))
            dy_n = slide_dy * 0.8
            for ln in next_lines:
                painter.drawText(QRect(24, int(round(cur_y + dy_n)), rect.width() - 48, lh_side), Qt.AlignmentFlag.AlignCenter, ln)
                cur_y += lh_side

        painter.restore()

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        self._flush_pending_thumb()
        lyr = self._get_lyrics_snapshot(trigger_fetch=self.live_lyrics_enabled)
        lyr_cur = str(lyr.get("current") or "").strip()
        is_stage = self.lyrics_stage
        has_inline_lyric = bool(not is_stage and self.live_lyrics_enabled and lyr_cur and rect.height() >= 135)
        layout = self._get_expanded_layout(rect.width(), rect.height(), has_inline_lyric)
        self._lyrics_btn_rect = layout["btn_rect"]
        accent = self._resolved_accent_color()

        # Soft ambient album-art wash emanating from artwork
        painter.save()
        glow_cx = layout["art_x"] + layout["art_size"] * 0.5
        glow_cy = layout["art_y"] + layout["art_size"] * 0.5
        glow_r = max(145.0, rect.width() * 0.40)
        aura = QRadialGradient(QPointF(glow_cx, glow_cy), glow_r)
        aura.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 36 if is_stage else 40))
        aura.setColorAt(0.46, QColor(accent.red(), accent.green(), accent.blue(), 13))
        aura.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(aura))
        painter.drawRect(rect.adjusted(-24, 0, 24, 0))
        painter.restore()

        # Smooth slide + fade transition whenever the active lyric changes
        now_m = time.monotonic()
        lyr_key = (lyr.get("index"), lyr_cur)
        if lyr_key != self._lyric_anim_key:
            self._lyric_anim_key = lyr_key
            self._lyric_anim_start_t = now_m if lyr_cur else 0.0
        if self._lyric_anim_start_t > 0.0 and (now_m - self._lyric_anim_start_t) < self._lyric_anim_duration_s:
            blend_t = (now_m - self._lyric_anim_start_t) / self._lyric_anim_duration_s
        else:
            blend_t = 1.0
        ease_b = 1.0 - (1.0 - max(0.0, min(1.0, blend_t))) ** 3
        slide_dy = (1.0 - ease_b) * 10.0

        painter.setPen(QColor(255, 255, 255))
        
        art_x, art_y, art_size = layout["art_x"], layout["art_y"], layout["art_size"]
        if self.media_thumb_pixmap:
            scaled_pix = self._scaled_thumb(art_size)
            crop_rect = QRect((scaled_pix.width() - art_size) // 2, (scaled_pix.height() - art_size) // 2, art_size, art_size)
            brush = QBrush(scaled_pix.copy(crop_rect))
            brush.setTransform(QTransform().translate(art_x, art_y))
            painter.setBrush(brush)
        else:
            painter.setBrush(QColor(200, 200, 200, 200))
        painter.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
        art_rad = 7 if is_stage else 11
        painter.drawRoundedRect(art_x, art_y, art_size, art_size, art_rad, art_rad)
        
        raw_title = self.media_title.strip() if self.media_title else ""
        title = raw_title if raw_title and raw_title != "Live Activity" else self.media_app_name
        if not title:
            title = "Media Player"
        raw_artist = self.media_artist.strip() if self.media_artist else ""
        if raw_artist.lower() == "unknown artist":
            raw_artist = ""

        text_x = art_x + art_size + (9 if is_stage else 12)
        max_text_w = max(80, layout["btn_rect"].left() - text_x - 8)
        if is_stage:
            hdr_txt = f"{title} — {raw_artist}" if raw_artist else title
            f_hdr = QFont('Segoe UI', 10, QFont.Weight.DemiBold)
            painter.setFont(f_hdr)
            painter.setPen(self._blend_colors(QColor(238, 240, 245), accent, 0.14))
            elided = QFontMetrics(f_hdr).elidedText(hdr_txt, Qt.TextElideMode.ElideRight, max_text_w)
            painter.drawText(QRect(text_x, art_y, max_text_w, art_size), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided)
        else:
            painter.setPen(QColor(255, 255, 255))
            f_title = QFont('Segoe UI', 11, QFont.Weight.Bold)
            painter.setFont(f_title)
            elided_t = QFontMetrics(f_title).elidedText(title, Qt.TextElideMode.ElideRight, max_text_w)
            if not raw_artist:
                painter.drawText(QRect(text_x, art_y, max_text_w, art_size), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_t)
            else:
                painter.drawText(QRect(text_x, art_y + 4, max_text_w, 22), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_t)
                painter.setPen(self._blend_colors(QColor(188, 192, 202), accent, 0.18))
                f_art = QFont('Segoe UI', 9)
                painter.setFont(f_art)
                elided_a = QFontMetrics(f_art).elidedText(raw_artist, Qt.TextElideMode.ElideRight, max_text_w)
                painter.drawText(QRect(text_x, art_y + 24, max_text_w, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_a)

        # Lyrics toggle badge button (album-colored, zero hardcoded blue)
        mouse_in = bool(self.island.underMouse()) if hasattr(self.island, 'underMouse') else True
        hx, hy = (self._hover_pos.x(), self._hover_pos.y()) if mouse_in else (-1.0, -1.0)
        btn_hov = layout["btn_rect"].adjusted(-4, -4, 4, 4).contains(int(hx), int(hy))
        self._draw_lyrics_badge(painter, layout["btn_rect"], bool(lyr_cur), is_stage, accent, hovered=btn_hov)
        
        if self.is_playing:
            painter.setBrush(accent)
            painter.setPen(Qt.PenStyle.NoPen)
            vis_x = layout["vis_x"]
            vis_cy = art_y + art_size / 2.0
            for i in range(4):
                h = 4 + 8 * abs(math.cos((anim_step * 0.15) + (i * 0.8)))
                y = vis_cy - (h / 2)
                painter.drawRoundedRect(int(vis_x + (i*5)), int(y), 2, int(h), 1, 1)

        # Lyrics rendering zone (stage view or single inline line)
        bar_y = layout["bar_y"]
        if is_stage:
            self._draw_lyrics_zone(painter, rect, art_y + art_size + 6, bar_y - 10, True, lyr, ease_b, slide_dy, accent)
        elif has_inline_lyric:
            self._draw_lyrics_zone(painter, rect, art_y + art_size + 3, bar_y - 6, False, lyr, ease_b, slide_dy, accent)

        line_x = layout["line_x"]
        line_w = layout["line_w"]
        
        def fmt(s): return f"{int(s//60)}:{int(s%60):02d}"
        t_curr = fmt(self.media_pos)
        rem = max(0, self.media_end - self.media_pos)
        t_rem = f"-{fmt(rem)}" if rem > 0 else "0:00"
        
        painter.setFont(QFont('Segoe UI', 8))
        painter.setPen(QColor(178, 182, 194))
        painter.drawText(QRect(line_x - 38, bar_y - 9, 32, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, t_curr)
        painter.drawText(QRect(line_x + line_w + 6, bar_y - 9, 36, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t_rem)
        
        bar_h = 5
        bar_top = bar_y - bar_h / 2.0
        painter.setBrush(QColor(255, 255, 255, 48))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(line_x, bar_top, line_w, bar_h), bar_h / 2.0, bar_h / 2.0)
        
        if self.media_end > 0:
            if self.dragging_progress:
                pct = self.drag_pct
            else:
                pct = min(1.0, max(0.0, self.media_pos / self.media_end))
            fill_w = max(0.0, line_w * pct)
            bar_tip = self._blend_colors(accent, QColor(255, 255, 255), 0.22, alpha=245)
            bar_start = QColor(accent.red(), accent.green(), accent.blue(), 235)
            if fill_w > 0:
                eff_fw = max(float(bar_h), fill_w)
                bar_grad = QLinearGradient(line_x, bar_y, line_x + eff_fw, bar_y)
                bar_grad.setColorAt(0.0, bar_start)
                bar_grad.setColorAt(1.0, bar_tip)
                painter.setBrush(QBrush(bar_grad))
                painter.drawRoundedRect(QRectF(line_x, bar_top, eff_fw, bar_h), bar_h / 2.0, bar_h / 2.0)
            knob_r = 4.5 if self.dragging_progress else 3.5
            knob_x = max(line_x + knob_r, min(line_x + line_w - knob_r, line_x + fill_w))
            if self.dragging_progress:
                painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 75))
                painter.drawEllipse(QRectF(knob_x - knob_r - 3.0, bar_y - knob_r - 3.0, (knob_r + 3.0) * 2.0, (knob_r + 3.0) * 2.0))
            painter.setBrush(self._blend_colors(accent, QColor(255, 255, 255), 0.78, alpha=255))
            painter.drawEllipse(QRectF(knob_x - knob_r, bar_y - knob_r, knob_r * 2.0, knob_r * 2.0))

        button_y = layout["button_y"]
        center_x = rect.width() // 2
        bh = 15 if is_stage else 16
        bhalf = bh // 2
        span = 50 if is_stage else 54

        # Subtle album-tinted hover halo on hovered transport buttons
        for cx_btn in (center_x - span, center_x, center_x + span):
            if abs(hx - cx_btn) <= 18.0 and abs(hy - button_y) <= 16.0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 36))
                painter.drawEllipse(QRectF(cx_btn - 15.0, button_y - 13.0, 30.0, 26.0))
                break

        pen = QPen(QColor(255, 255, 255))
        pen.setWidth(2)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QColor(255, 255, 255))
        
        bh = 15 if is_stage else 16
        bhalf = bh // 2
        span = 50 if is_stage else 54
        px = center_x - span
        py = button_y - bhalf
        painter.drawPolygon(QPolygon([QPoint(px - int(bhalf * 1.05), py + bhalf), QPoint(px, py), QPoint(px, py + bh)]))
        painter.drawPolygon(QPolygon([QPoint(px + 2, py + bhalf), QPoint(px + int(bhalf * 1.15), py), QPoint(px + int(bhalf * 1.15), py + bh)]))
        
        px = center_x
        py = button_y - bhalf
        if self.is_playing:
            pw = 5
            painter.drawRoundedRect(px - pw - 2, py, pw, bh, 1, 1)
            painter.drawRoundedRect(px + 2, py, pw, bh, 1, 1)
        else:
            painter.drawPolygon(QPolygon([QPoint(px - int(bhalf * 0.75), py), QPoint(px + int(bhalf * 1.1), py + bhalf), QPoint(px - int(bhalf * 0.75), py + bh)]))
            
        px = center_x + span
        py = button_y - bhalf
        painter.drawPolygon(QPolygon([QPoint(px - int(bhalf * 1.15), py), QPoint(px - 2, py + bhalf), QPoint(px - int(bhalf * 1.15), py + bh)]))
        painter.drawPolygon(QPolygon([QPoint(px, py), QPoint(px + int(bhalf * 1.05), py + bhalf), QPoint(px, py + bh)]))

    def on_mouse_press(self, x: int, y: int, state: str):
        if state == "mini_player":
            w = max(120, self.island.content_width())
            h = self.island.content_height()
            has_inline = bool(
                not self.lyrics_stage
                and self.live_lyrics_enabled
                and h >= 135
            )
            layout = self._get_expanded_layout(w, h, has_inline)
            center_x = w // 2

            # Lyrics toggle badge
            if self._lyrics_btn_rect.adjusted(-4, -4, 4, 4).contains(int(x), int(y)):
                if not self.live_lyrics_enabled:
                    self.live_lyrics_enabled = True
                    QSettings("IsleGlass", "Settings").setValue("live_lyrics_enabled", True)
                    self.lyrics_stage = True
                else:
                    self.lyrics_stage = not self.lyrics_stage
                if self.media_title:
                    self._get_lyrics_snapshot(trigger_fetch=True)
                self._last_expanded_size = self.get_expanded_size()
                self.island.state_changed_signal.emit("mini_player")
                return
            
            bar_y = layout["bar_y"]
            line_x = layout["line_x"]
            line_w = layout["line_w"]
            button_y = layout["button_y"]
            is_stage = layout["is_stage"]
            span = 50 if is_stage else 54
            n_span = span

            PROG_Y_MIN, PROG_Y_MAX = bar_y - 12, bar_y + 12
            BTN_Y_MIN, BTN_Y_MAX = button_y - 18, button_y + 18
            PREV_X_MIN, PREV_X_MAX = center_x - span - 20, center_x - span + 20
            PLAY_X_MIN, PLAY_X_MAX = center_x - 18, center_x + 18
            NEXT_X_MIN, NEXT_X_MAX = center_x + n_span - 20, center_x + n_span + 20
            FOCUS_Y_MIN = layout["art_y"]
            FOCUS_Y_MAX = layout["art_y"] + layout["art_size"] + 6
            FOCUS_X_MIN = layout["art_x"] - 10
            FOCUS_X_MAX = max(FOCUS_X_MIN + 60, layout["btn_rect"].left() - 6)
            
            if PROG_Y_MIN <= y <= PROG_Y_MAX and line_x <= x <= (line_x + line_w) and self.media_end > 0:
                click_x = x - line_x
                self.drag_pct = max(0.0, min(1.0, click_x / line_w))
                self.dragging_progress = True
                return
                
            if BTN_Y_MIN <= y <= BTN_Y_MAX:
                if PREV_X_MIN <= x <= PREV_X_MAX:
                    if self.media_pos > 3.0:
                        self.last_seek_time = time.time()
                        self.seek_target_pos = 0.0
                        self.media_pos = 0.0
                        self.seek_media(0.0)
                    else:
                        self.last_seek_time = 0
                        self.media_pos = 0.0
                        ctypes.windll.user32.keybd_event(0xB1, 0, 0, 0)
                        ctypes.windll.user32.keybd_event(0xB1, 0, 2, 0)
                    return
                elif PLAY_X_MIN <= x <= PLAY_X_MAX:
                    self.last_toggle_time = time.time()
                    ctypes.windll.user32.keybd_event(0xB3, 0, 0, 0)
                    ctypes.windll.user32.keybd_event(0xB3, 0, 2, 0)
                    self.is_playing = not self.is_playing
                    self.island.update()
                    return
                elif NEXT_X_MIN <= x <= NEXT_X_MAX:
                    self.last_seek_time = 0
                    self.media_pos = 0.0
                    ctypes.windll.user32.keybd_event(0xB0, 0, 0, 0)
                    ctypes.windll.user32.keybd_event(0xB0, 0, 2, 0)
                    return
                    
            if FOCUS_Y_MIN <= y <= FOCUS_Y_MAX and FOCUS_X_MIN <= x <= FOCUS_X_MAX and self.media_app_name:
                def focus_app():
                    try:
                        import re
                        # pyrefly: ignore [missing-import]
                        import pygetwindow as gw
                        app_name = self.media_app_name.lower()
                        track_title = self.media_title.lower().strip() if self.media_title else ""
                        clean_words = [w for w in re.sub(r'[^a-zA-Z0-9\s]', '', track_title).split() if len(w) > 2]
                        
                        target_win = None
                        
                        # 1. Try finding a window whose title matches the specific track/media title
                        if clean_words:
                            for win in gw.getAllWindows():
                                if win.title and win.title != "Program Manager":
                                    w_title = win.title.lower()
                                    if any(word in w_title for word in clean_words):
                                        target_win = win
                                        break
                                        
                        # 2. Fallback: find window matching app_name (e.g. "chrome", "spotify", "vlc")
                        if not target_win:
                            for win in gw.getAllWindows():
                                if win.title and win.title != "Program Manager":
                                    w_title = win.title.lower()
                                    if app_name and app_name in w_title:
                                        target_win = win
                                        break
                                    if "chrome" in app_name and "chrome" in w_title:
                                        target_win = win
                                        break
                                    if ("edge" in app_name or "msedge" in app_name) and "edge" in w_title:
                                        target_win = win
                                        break
                                    if "firefox" in app_name and "firefox" in w_title:
                                        target_win = win
                                        break

                        if target_win:
                            try:
                                ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
                                ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
                                if target_win.isMinimized:
                                    target_win.restore()
                                ctypes.windll.user32.ShowWindow(target_win._hWnd, 9)
                                ctypes.windll.user32.SetForegroundWindow(target_win._hWnd)
                            except Exception as exc:
                                LOGGER.debug("Failed focusing media window: %s", exc)
                    except Exception as exc:
                        LOGGER.debug("Window lookup failed: %s", exc)
                threading.Thread(target=focus_app, daemon=True).start()
                return

    def on_mouse_move(self, x: int, y: int, state: str):
        self._hover_pos = QPointF(float(x), float(y))
        if self.dragging_progress and state == "mini_player" and self.media_end > 0:
            line_x = 54 if self.lyrics_stage else 56
            content_w = max(120, self.island.content_width())
            line_w = max(80, content_w - (line_x * 2))
            click_x = x - line_x
            self.drag_pct = max(0.0, min(1.0, click_x / line_w))
            self.island.update()

    def on_mouse_release(self, x: int, y: int, state: str):
        if self.dragging_progress:
            self.last_seek_time = time.time()
            self.seek_target_pos = self.drag_pct * self.media_end
            self.media_pos = self.seek_target_pos
            self.seek_media(self.drag_pct)
            self.dragging_progress = False

    def seek_media(self, pct):
        def _seek():
            try:
                async def _do_seek():
                    manager = await MediaManager.request_async()
                    session = manager.get_current_session()
                    if session:
                        target = int(pct * self.media_end * 10_000_000)
                        await session.try_change_playback_position_async(target)
                asyncio.run(_do_seek())
            except Exception:
                pass
        threading.Thread(target=_seek, daemon=True).start()
