import asyncio
import threading
# pyrefly: ignore [missing-import]
from PySide6.QtGui import QPainter, QColor, QFont, QPen, QLinearGradient, QBrush
# pyrefly: ignore [missing-import]
from PySide6.QtCore import QRect, QRectF, Qt, QPointF
from core.module import BaseModule

class BluetoothModule(BaseModule):
    def __init__(self, island):
        super().__init__(island)
        self.is_cycleable = True
        self.device_name = "Not Connected"
        self.connected = False
        self.is_on = True
        self.last_toggle_time = 0
        self._running = False
        self.glow_intensity = 0.5
        self.glow_progress = 1.0
        self.last_time = 0
        
    @property
    def priority(self) -> int:
        return 1

    def is_active(self) -> bool:
        return True

    def get_idle_size(self):
        return (124, 36)

    def get_expanded_size(self):
        return (412, 142)

    def get_accent_color(self) -> QColor:
        return QColor(0, 120, 215) if self.is_on else QColor(100, 100, 100)

    def on_start(self):
        self._running = True
        self.poll_thread = threading.Thread(target=self.start_poller, daemon=True)
        self.poll_thread.start()

    def on_stop(self):
        self._running = False

    def on_tick(self, anim_step):
        import time
        now = time.time()
        if getattr(self, 'last_time', 0) == 0:
            self.last_time = now
            return
        dt = now - self.last_time
        self.last_time = now
        
        if not hasattr(self, 'glow_progress'):
            self.glow_progress = 1.0 if self.is_on else 0.0

        target_progress = 1.0 if self.is_on else 0.0
        speed = 1.0 / 0.25 # 250ms transition
        
        if self.glow_progress < target_progress:
            self.glow_progress = min(1.0, self.glow_progress + dt * speed)
        elif self.glow_progress > target_progress:
            self.glow_progress = max(0.0, self.glow_progress - dt * speed)
            
        # OutCubic easing: 1 - (1-t)^3
        t = self.glow_progress
        ease_t = 1.0 - pow(1.0 - t, 3)
        
        self.glow_intensity = ease_t * 0.5

    def start_poller(self):
        asyncio.run(self.poll_bluetooth())
        
    async def poll_bluetooth(self):
        try:
            import ctypes
            try:
                ctypes.windll.combase.RoInitialize(1)
            except Exception:
                pass
            # pyrefly: ignore [missing-import]
            from winsdk.windows.devices.radios import Radio, RadioKind, RadioState
            # pyrefly: ignore [missing-import]
            from winsdk.windows.devices.enumeration import DeviceInformation
            # pyrefly: ignore [missing-import]
            from winsdk.windows.devices.bluetooth import BluetoothDevice, BluetoothLEDevice, BluetoothConnectionStatus
        except ImportError:
            return
            
        aqs_classic = (
            'System.Devices.DevObjectType:=5 '
            'AND System.Devices.Aep.ProtocolId:="{E0CBF06C-CD8B-4647-BB8A-263B43F0F974}" '
            'AND System.Devices.Aep.IsConnected:=System.StructuredQueryType.Boolean#True'
        )
        aqs_ble = (
            'System.Devices.DevObjectType:=5 '
            'AND System.Devices.Aep.ProtocolId:="{BB7BB05E-5972-42B5-94FC-76EAA7084D49}" '
            'AND System.Devices.Aep.IsConnected:=System.StructuredQueryType.Boolean#True'
        )

        import time
        while self._running:
            try:
                radios = await Radio.get_radios_async()
                bt_radio = next((r for r in radios if r.kind == RadioKind.BLUETOOTH), None)
                if bt_radio:
                    real_on = (bt_radio.state == RadioState.ON)
                    if time.time() - getattr(self, 'last_toggle_time', 0) > 2.0:
                        self.is_on = real_on

                if not self.is_on:
                    self.connected = False
                    self.device_name = "Off"
                else:
                    connected_names = []
                    seen = set()
                    for sel, cls in ((aqs_classic, BluetoothDevice), (aqs_ble, BluetoothLEDevice)):
                        try:
                            devs = await DeviceInformation.find_all_async(sel, [])
                            for d in devs:
                                name = (d.name or "").strip()
                                if not name or name in seen:
                                    continue
                                try:
                                    bt_obj = await cls.from_id_async(d.id)
                                    if bt_obj and bt_obj.connection_status == BluetoothConnectionStatus.CONNECTED:
                                        seen.add(name)
                                        connected_names.append(name)
                                except Exception:
                                    pass
                        except Exception:
                            pass

                    if connected_names:
                        self.connected = True
                        if len(connected_names) == 1:
                            self.device_name = connected_names[0]
                        else:
                            self.device_name = f"{connected_names[0]} (+{len(connected_names) - 1})"
                    else:
                        self.connected = False
                        self.device_name = "Not Connected"
            except Exception:
                pass
            await asyncio.sleep(2)
            
    def on_mouse_press(self, x, y, state):
        if state == "mini_player":
            ear_off = int(round(14.0 * max(0.0, float(getattr(self.island, '_notch_t', 0.0)))))
            w = max(120, (self.island.width() - ear_off * 2) if hasattr(self.island, 'width') else 412)
            h = self.island.height() if hasattr(self.island, 'height') else 142
            icon_cy = h * (0.38 if self.is_on else 0.50)
            button_rect = QRect((w - 80) // 2, max(6, int(icon_cy) - 40), 80, 80)
            if button_rect.contains(int(x), int(y)):
                import time
                self.is_on = not self.is_on
                self.last_toggle_time = time.time()
                threading.Thread(target=self.toggle_bluetooth_sync, daemon=True).start()
        
    def toggle_bluetooth_sync(self):
        asyncio.run(self.toggle_bluetooth_async())
        
    async def toggle_bluetooth_async(self):
        try:
            import ctypes
            try:
                ctypes.windll.combase.RoInitialize(1)
            except Exception:
                pass
            # pyrefly: ignore [missing-import]
            from winsdk.windows.devices.radios import Radio, RadioKind, RadioState
            radios = await Radio.get_radios_async()
            for r in radios:
                if r.kind == RadioKind.BLUETOOTH:
                    state = RadioState.OFF if r.state == RadioState.ON else RadioState.ON
                    await r.set_state_async(state)
        except Exception:
            pass

    def draw_thick_bluetooth(self, painter: QPainter, center_x: float, center_y: float, size: float, glow_intensity: float):
        # pyrefly: ignore [missing-import]
        from PySide6.QtGui import QPainterPath
        pw = size * 0.10
        
        # Windows 11 Bluetooth rune geometry
        # The glyph is: UL → LR → B → T → UR → LL (continuous stroke)
        #
        #        T (stem top)
        #       /|
        #      / |   ← upper arrow (UR tip)
        #  UL/  |
        #     \ |
        #      \|   ← lower arrow (LR tip)
        #       \
        #        B (stem bottom)
        #
        half_h  = size * 0.44   # Half stem height (~8% shorter)
        notch_y = half_h * 0.52 # Arrow tips closer to center (~10% shorter triangles)
        tip_x   = notch_y * 1.12 # Slightly wider than tall (steeper, more compact angles)
        cross_x = tip_x         # Left cross lines mirror the right tips
        cy = center_y + size * 0.01  # Nudge visual center down slightly
        
        # 6 key points of the Bluetooth rune
        ul = (center_x - cross_x, cy - notch_y)  # Upper-left cross end
        lr = (center_x + tip_x,   cy + notch_y)  # Lower-right arrow tip
        b  = (center_x,           cy + half_h)    # Stem bottom
        t  = (center_x,           cy - half_h)    # Stem top
        ur = (center_x + tip_x,   cy - notch_y)  # Upper-right arrow tip
        ll = (center_x - cross_x, cy + notch_y)  # Lower-left cross end
        
        path = QPainterPath()
        path.moveTo(*ul)
        path.lineTo(*lr)
        path.lineTo(*b)
        path.lineTo(*t)
        path.lineTo(*ur)
        path.lineTo(*ll)

        top_y = t[1]
        bottom_y = b[1]

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        ratio = max(0.0, min(1.0, glow_intensity / 0.5))
        dim = 0.22 + 0.78 * ratio

        # Soft Bluetooth blue halo when On
        if ratio > 0.05:
            halo_alpha = int(70 * ratio)
            painter.setPen(QPen(QColor(59, 130, 246, halo_alpha), pw * 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        # 1. Semi-transparent glass base (dim when Off, bright when On)
        painter.setPen(QPen(QColor(255, 255, 255, int(115 * dim)), pw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        
        # Soft inner shadow (simulated with a slight dark offset)
        painter.setPen(QPen(QColor(0, 0, 0, 30), pw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.translate(0, 1)
        painter.drawPath(path)
        painter.translate(0, -1)

        # 2. INTERNAL GLOW (Additive bright white + subtle cool tint when On)
        if glow_intensity > 0.001:
            glow_alpha = int(135 * ratio)
            
            painter.save()
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            
            painter.setPen(QPen(QColor(235, 245, 255, glow_alpha), pw * 0.85, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(path)
            
            painter.restore()

        # 3. Reflections (Very subtle white highlight gradient)
        refl_grad = QLinearGradient(center_x, top_y, center_x, bottom_y)
        refl_grad.setColorAt(0, QColor(255, 255, 255, int(125 * dim)))
        refl_grad.setColorAt(1, QColor(255, 255, 255, 0))
        painter.setPen(QPen(QBrush(refl_grad), pw, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPath(path)

        # 4. Thin edge highlight
        painter.setPen(QPen(QColor(255, 255, 255, int(210 * dim)), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.translate(0, -1)
        painter.drawPath(path)
        painter.translate(0, 1)

    def paint_idle(self, painter: QPainter, rect: QRect, anim_step: int):
        self.draw_thick_bluetooth(painter, rect.width() / 2, rect.height() / 2, 19, self.glow_intensity)

    def paint_expanded(self, painter: QPainter, rect: QRect, anim_step: int):
        ratio = max(0.0, min(1.0, self.glow_intensity / 0.5))
        # Center vertically when Off; lift slightly when On to show connected device below
        cy_frac = 0.50 - 0.12 * ratio
        icon_cy = rect.height() * cy_frac
        icon_sz = min(52.0, rect.height() * 0.365)
        self.draw_thick_bluetooth(painter, rect.width() / 2, icon_cy, icon_sz, self.glow_intensity)
        
        if not self.is_on:
            return

        # Draw connected device / status text below the button when On
        font = QFont("Segoe UI", 12, QFont.Weight.DemiBold)
        painter.setFont(font)
        if self.connected and self.device_name and self.device_name not in ("Bluetooth", "Off", "Not Connected"):
            painter.setPen(QColor(255, 255, 255))
            status = self.device_name
        else:
            painter.setPen(QColor(210, 218, 232))
            status = "Not Connected"
        text_rect = QRect(20, rect.height() - 42, rect.width() - 40, 28)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, status)
