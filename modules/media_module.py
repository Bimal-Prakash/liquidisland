import time
import math
import threading
import asyncio
import ctypes
# pyrefly: ignore [missing-import]
from PyQt6.QtGui import QPainter, QColor, QFont, QBrush, QTransform, QImage, QPixmap, QPolygon, QPen, QFontMetrics
# pyrefly: ignore [missing-import]
from PyQt6.QtCore import QRect, QRectF, Qt, QPoint, QSettings
from core.module import BaseModule
from core.lyrics import LyricsManager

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
        
        self.accent_color = None
        self.dragging_progress = False
        self.drag_pct = 0.0
        
        self.poll_thread = None
        self._running = False

        # Live synced lyrics state (LRCLIB)
        self.live_lyrics_enabled = bool(
            QSettings("LiquidIsland", "Settings").value("live_lyrics_enabled", True, type=bool)
        )
        self.lyrics_stage = False
        self._lyrics = LyricsManager(on_update=self._on_lyrics_update)
        self._lyric_anim_key = (-1, "")
        self._lyric_anim_start_t = 0.0
        self._lyric_anim_duration_s = 0.22
        self._lyrics_btn_rect = QRect()
        self._last_expanded_size = (376, 160)
        self._lyrics_dirty = False
        
    @property
    def priority(self) -> int:
        return 10

    def is_active(self) -> bool:
        return (self.media_end > 0 or self.media_app_name != "")

    def get_idle_size(self):
        return (160, 48)

    def _on_lyrics_update(self):
        self._lyrics_dirty = True

    def set_live_lyrics_enabled(self, enabled: bool):
        self.live_lyrics_enabled = bool(enabled)
        QSettings("LiquidIsland", "Settings").setValue("live_lyrics_enabled", self.live_lyrics_enabled)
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
            if len(cur) > 84 or max_len > 90:
                return (488, 236)
            return (456, 212)
        if self.live_lyrics_enabled:
            lyr = self._get_lyrics_snapshot(trigger_fetch=False)
            if str(lyr.get("current") or "").strip():
                return (384, 174)
        return (376, 160)

    def get_accent_color(self) -> QColor:
        return self.accent_color

    def on_start(self):
        if WINSDK_AVAILABLE:
            self._running = True
            self.poll_thread = threading.Thread(target=self.start_media_poller, daemon=True)
            self.poll_thread.start()

    def on_stop(self):
        self._running = False

    def on_tick(self, anim_step):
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
                        # In PyQt, modifying primitive attributes from threads is usually safe.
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
            
        if pos == -1.0 or end == -1.0:
            return
            
        is_new_track = (not hasattr(self, '_last_title') or self._last_title != title)
        self._last_title = title
        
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
                    
        self.is_playing = playing
        self.media_end = end
        
        if thumb_bytes and thumb_bytes != self.media_thumb_bytes:
            self.media_thumb_bytes = thumb_bytes
            img = QImage.fromData(thumb_bytes)
            self.media_thumb_pixmap = QPixmap.fromImage(img)
            self.accent_color = self.extract_album_accent_color(img)
        elif not thumb_bytes and self.media_thumb_bytes:
            self.media_thumb_bytes = b""
            self.media_thumb_pixmap = None
            self.accent_color = QColor(255, 255, 255)

        if is_new_track and self.live_lyrics_enabled and title:
            self._lyrics.get_snapshot(
                title,
                artist,
                self.media_pos,
                album=self.media_album,
                duration_s=end,
                trigger_fetch=True,
            )

    def extract_album_accent_color(self, img: QImage) -> QColor:
        if img.isNull():
            return QColor(255, 255, 255)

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
        if v < 150:
            best_color.setHsv(h, max(s, 140), 180, a)

        return best_color

    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        art_size = 32
        art_x, art_y = 10, (48 - art_size) // 2
        if self.media_thumb_pixmap:
            scaled_pix = self.media_thumb_pixmap.scaled(art_size, art_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            crop_rect = QRect((scaled_pix.width() - art_size) // 2, (scaled_pix.height() - art_size) // 2, art_size, art_size)
            brush = QBrush(scaled_pix.copy(crop_rect))
            brush.setTransform(QTransform().translate(art_x, art_y))
            painter.setBrush(brush)
        else:
            painter.setBrush(QColor(200, 200, 200, 200))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(art_x, art_y, art_size, art_size, int(art_size/2), int(art_size/2))
        
        if self.is_playing and not (hasattr(self.island, 'is_camera_active') and self.island.is_camera_active()):
            painter.setBrush(self.accent_color if self.accent_color else QColor(255, 255, 255))
            vis_x = rect.width() - 36
            for i in range(4):
                h = 4 + 6 * abs(math.cos((anim_step * 0.15) + (i * 0.8)))
                y = (rect.height() - h) / 2
                painter.drawRoundedRect(int(vis_x + (i*5)), int(y), 2, int(h), 1, 1)

    def _get_expanded_layout(self, width: int, height: int, has_inline_lyric: bool):
        is_stage = self.lyrics_stage
        bar_y = height - (56 if is_stage else (56 if has_inline_lyric else 62))
        button_y = height - (26 if (is_stage or has_inline_lyric) else 28)
        line_x = 52 if is_stage else 54
        line_w = max(80, width - (line_x * 2))
        btn_w, btn_h = (26, 20) if is_stage else (24, 19)
        vis_x = width - (36 if is_stage else 38)
        ly_x = vis_x - btn_w - 10
        if is_stage:
            art_x, art_y, art_size = 16, 12, 26
            ly_y = art_y + (art_size - btn_h) // 2
        else:
            art_x, art_y, art_size = 18, 16, 48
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

    def _draw_lyrics_badge(self, painter: QPainter, btn_rect: QRect, has_lyrics: bool, active_stage: bool):
        painter.save()
        radius = btn_rect.height() / 2.0
        if active_stage:
            painter.setBrush(QColor(56, 189, 248, 230))
            painter.setPen(Qt.PenStyle.NoPen)
            icon_col = QColor(10, 14, 22, 255)
        else:
            bg_a = 38 if has_lyrics else 22
            border_a = 80 if has_lyrics else 40
            painter.setBrush(QColor(255, 255, 255, bg_a))
            painter.setPen(QPen(QColor(255, 255, 255, border_a), 1.0))
            icon_col = QColor(120, 220, 255, 255) if has_lyrics else QColor(185, 195, 212, 210)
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
    ):
        lyr_status = str(lyr.get("status") or "none")
        lyr_cur = str(lyr.get("current") or "").strip()
        lyr_prev = str(lyr.get("prev") or "").strip()
        lyr_next = str(lyr.get("next") or "").strip()
        max_w = max(120, rect.width() - 48)
        cx = rect.width() // 2

        painter.save()
        if not is_stage:
            if not lyr_cur:
                painter.restore()
                return
            f_inl = QFont('Segoe UI', 10, QFont.Weight.DemiBold)
            painter.setFont(f_inl)
            fm = QFontMetrics(f_inl)
            lines = self._wrap_lines(fm, lyr_cur, max_w, 2)
            lh = fm.height() + 1
            total_h = len(lines) * lh
            mid_y = (zone_top + zone_bot) / 2.0 + (slide_dy * 0.7)
            y0 = mid_y - total_h / 2.0
            alpha = int(90 + 165 * ease_b)
            painter.setPen(QColor(224, 240, 255, alpha))
            for i, ln in enumerate(lines):
                painter.drawText(QRect(24, int(round(y0 + i * lh)), rect.width() - 48, lh), Qt.AlignmentFlag.AlignCenter, ln)
            painter.restore()
            return

        if not lyr_cur:
            msg = "Fetching synced lyrics…" if lyr_status == "loading" else "No synced lyrics for this track"
            f_fb = QFont('Segoe UI', 11, QFont.Weight.DemiBold)
            painter.setFont(f_fb)
            painter.setPen(QColor(180, 190, 210, 235))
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
            painter.setPen(QColor(135, 146, 168, int(215 * (0.55 + 0.45 * ease_b))))
            dy_p = slide_dy * 0.6
            for ln in prev_lines:
                painter.drawText(QRect(24, int(round(cur_y + dy_p)), rect.width() - 48, lh_side), Qt.AlignmentFlag.AlignCenter, ln)
                cur_y += lh_side
            cur_y += gap_blk

        painter.setFont(f_cur)
        painter.setPen(QColor(255, 255, 255, int(95 + 160 * ease_b)))
        for ln in cur_lines:
            painter.drawText(QRect(24, int(round(cur_y + slide_dy)), rect.width() - 48, lh_cur), Qt.AlignmentFlag.AlignCenter, ln)
            cur_y += lh_cur

        if next_lines:
            cur_y += gap_blk
            painter.setFont(f_next)
            painter.setPen(QColor(186, 196, 214, int(80 + 160 * ease_b)))
            dy_n = slide_dy * 0.8
            for ln in next_lines:
                painter.drawText(QRect(24, int(round(cur_y + dy_n)), rect.width() - 48, lh_side), Qt.AlignmentFlag.AlignCenter, ln)
                cur_y += lh_side

        painter.restore()

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        lyr = self._get_lyrics_snapshot(trigger_fetch=self.live_lyrics_enabled)
        lyr_cur = str(lyr.get("current") or "").strip()
        is_stage = self.lyrics_stage
        has_inline_lyric = bool(not is_stage and self.live_lyrics_enabled and lyr_cur and rect.height() >= 165)
        layout = self._get_expanded_layout(rect.width(), rect.height(), has_inline_lyric)
        self._lyrics_btn_rect = layout["btn_rect"]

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
            scaled_pix = self.media_thumb_pixmap.scaled(art_size, art_size, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
            crop_rect = QRect((scaled_pix.width() - art_size) // 2, (scaled_pix.height() - art_size) // 2, art_size, art_size)
            brush = QBrush(scaled_pix.copy(crop_rect))
            brush.setTransform(QTransform().translate(art_x, art_y))
            painter.setBrush(brush)
        else:
            painter.setBrush(QColor(200, 200, 200, 200))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(art_x, art_y, art_size, art_size, 7 if is_stage else 11, 7 if is_stage else 11)
        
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
            painter.setPen(QColor(220, 226, 238))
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
                painter.setPen(QColor(185, 192, 206))
                f_art = QFont('Segoe UI', 9)
                painter.setFont(f_art)
                elided_a = QFontMetrics(f_art).elidedText(raw_artist, Qt.TextElideMode.ElideRight, max_text_w)
                painter.drawText(QRect(text_x, art_y + 24, max_text_w, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, elided_a)

        # Lyrics toggle badge button
        self._draw_lyrics_badge(painter, layout["btn_rect"], bool(lyr_cur), is_stage)
        
        if self.is_playing and not (hasattr(self.island, 'is_camera_active') and self.island.is_camera_active()):
            painter.setBrush(self.accent_color if self.accent_color else QColor(255, 255, 255))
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
            self._draw_lyrics_zone(painter, rect, art_y + art_size + 6, bar_y - 12, True, lyr, ease_b, slide_dy)
        elif has_inline_lyric:
            self._draw_lyrics_zone(painter, rect, art_y + art_size + 4, bar_y - 8, False, lyr, ease_b, slide_dy)

        line_x = layout["line_x"]
        line_w = layout["line_w"]
        
        def fmt(s): return f"{int(s//60)}:{int(s%60):02d}"
        t_curr = fmt(self.media_pos)
        rem = max(0, self.media_end - self.media_pos)
        t_rem = f"-{fmt(rem)}" if rem > 0 else "0:00"
        
        painter.setFont(QFont('Segoe UI', 8))
        painter.setPen(QColor(175, 182, 198))
        painter.drawText(QRect(line_x - 38, bar_y - 9, 32, 18), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, t_curr)
        painter.drawText(QRect(line_x + line_w + 6, bar_y - 9, 36, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, t_rem)
        
        bar_h = 5
        bar_top = bar_y - bar_h / 2.0
        painter.setBrush(QColor(255, 255, 255, 58))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(line_x, bar_top, line_w, bar_h), bar_h / 2.0, bar_h / 2.0)
        
        if self.media_end > 0:
            if self.dragging_progress:
                pct = self.drag_pct
            else:
                pct = min(1.0, max(0.0, self.media_pos / self.media_end))
            fill_w = max(0.0, line_w * pct)
            painter.setBrush(QColor(255, 255, 255, 245))
            if fill_w > 0:
                painter.drawRoundedRect(QRectF(line_x, bar_top, max(float(bar_h), fill_w), bar_h), bar_h / 2.0, bar_h / 2.0)
            knob_r = 4.5 if self.dragging_progress else 3.5
            knob_x = max(line_x + knob_r, min(line_x + line_w - knob_r, line_x + fill_w))
            painter.drawEllipse(QRectF(knob_x - knob_r, bar_y - knob_r, knob_r * 2.0, knob_r * 2.0))

        button_y = layout["button_y"]
        center_x = rect.width() // 2
        pen = QPen(QColor(255, 255, 255))
        pen.setWidth(2)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QColor(255, 255, 255))
        
        bh = 16 if is_stage else 18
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
            w, h = self.island.width(), self.island.height()
            has_inline = bool(
                not self.lyrics_stage
                and self.live_lyrics_enabled
                and h >= 165
            )
            layout = self._get_expanded_layout(w, h, has_inline)
            center_x = w // 2

            # Lyrics toggle badge
            if self._lyrics_btn_rect.adjusted(-4, -4, 4, 4).contains(int(x), int(y)):
                if not self.live_lyrics_enabled:
                    self.live_lyrics_enabled = True
                    QSettings("LiquidIsland", "Settings").setValue("live_lyrics_enabled", True)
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
                                
                                # If it's a web browser and the currently active tab title is not the media tab, use Tab Search (Ctrl+Shift+A)
                                is_browser = any(b in app_name or b in target_win.title.lower() for b in ['chrome', 'edge', 'firefox', 'brave', 'opera'])
                                if is_browser and clean_words and not any(w in target_win.title.lower() for w in clean_words):
                                    time.sleep(0.15)
                                    # Send Ctrl+Shift+A (Chrome/Edge Tab Search)
                                    ctypes.windll.user32.keybd_event(0x11, 0, 0, 0) # Ctrl
                                    ctypes.windll.user32.keybd_event(0x10, 0, 0, 0) # Shift
                                    ctypes.windll.user32.keybd_event(0x41, 0, 0, 0) # A
                                    time.sleep(0.05)
                                    ctypes.windll.user32.keybd_event(0x41, 0, 2, 0)
                                    ctypes.windll.user32.keybd_event(0x10, 0, 2, 0)
                                    ctypes.windll.user32.keybd_event(0x11, 0, 2, 0)
                                    time.sleep(0.15)
                                    
                                    # Type the track keyword into tab search
                                    search_query = clean_words[0]
                                    for char in search_query:
                                        vk = ctypes.windll.user32.VkKeyScanW(ord(char)) & 0xFF
                                        if vk > 0:
                                            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
                                            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)
                                    time.sleep(0.1)
                                    # Press Enter to select the matching tab!
                                    ctypes.windll.user32.keybd_event(0x0D, 0, 0, 0) # Enter
                                    ctypes.windll.user32.keybd_event(0x0D, 0, 2, 0)
                            except Exception:
                                pass
                    except Exception:
                        pass
                threading.Thread(target=focus_app, daemon=True).start()
                return

    def on_mouse_move(self, x: int, y: int, state: str):
        if self.dragging_progress and state == "mini_player" and self.media_end > 0:
            line_x = 52 if self.lyrics_stage else 54
            line_w = max(80, self.island.width() - (line_x * 2))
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
