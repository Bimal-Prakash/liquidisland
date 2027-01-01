"""Preferences dialog for IsleGlass."""

from __future__ import annotations

import os
# pyrefly: ignore [missing-import]
from PyQt6.QtCore import Qt, QSettings
# pyrefly: ignore [missing-import]
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
)

from core.logging_setup import get_log_dir


class IsleGlassSettingsDialog(QDialog):
    """Dark-glass settings window wired directly to IsleGlass state & QSettings."""

    def __init__(self, island, parent=None):
        super().__init__(parent)
        self.island = island
        self.setWindowTitle("IsleGlass Settings")
        icon = QApplication.windowIcon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.setMinimumWidth(420)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        self.setStyleSheet("""
            QDialog {
                background-color: #111318;
                color: #F3F4F6;
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
            }
            QLabel {
                color: #E5E7EB;
            }
            QLabel#sectionTitle {
                color: #38BDF8;
                font-size: 12px;
                font-weight: 600;
                padding-top: 8px;
            }
            QComboBox, QLineEdit {
                background-color: #1B1F27;
                color: #F9FAFB;
                border: 1px solid #2D3340;
                border-radius: 6px;
                padding: 5px 8px;
            }
            QComboBox QAbstractItemView {
                background-color: #1B1F27;
                color: #F9FAFB;
                selection-background-color: #2563EB;
            }
            QCheckBox {
                color: #E5E7EB;
                spacing: 8px;
            }
            QPushButton {
                background-color: #1F2430;
                color: #F9FAFB;
                border: 1px solid #323949;
                border-radius: 6px;
                padding: 6px 12px;
            }
            QPushButton:hover {
                background-color: #2A3140;
            }
            QPushButton#primaryBtn {
                background-color: #0284C7;
                border-color: #0EA5E9;
                font-weight: 600;
            }
            QPushButton#primaryBtn:hover {
                background-color: #0369A1;
            }
            QSlider::groove:horizontal {
                border-radius: 3px;
                height: 6px;
                background: #2A303C;
            }
            QSlider::handle:horizontal {
                background: #F9FAFB;
                width: 14px;
                height: 14px;
                margin: -4px 0;
                border-radius: 7px;
            }
            QSlider::sub-page:horizontal {
                background: #38BDF8;
                border-radius: 3px;
            }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        # ── Appearance & Behavior ────────────────────────────────────
        hdr_disp = QLabel("APPEARANCE & DISPLAY")
        hdr_disp.setObjectName("sectionTitle")
        form.addRow(hdr_disp)

        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Liquid Glass", "glass")
        self.theme_combo.addItem("OLED Black (Dynamic Island)", "black")
        cur_mode = getattr(island, "appearance_mode", "glass")
        self.theme_combo.setCurrentIndex(1 if cur_mode == "black" else 0)
        self.theme_combo.currentIndexChanged.connect(self._apply_live)
        form.addRow("Style:", self.theme_combo)

        self.monitor_combo = QComboBox()
        self.monitor_combo.addItem("Primary Display", -1)
        screens = QApplication.screens()
        for idx, scr in enumerate(screens):
            geo = scr.geometry()
            label = f"Display {idx + 1} ({geo.width()}×{geo.height()})"
            if scr == QApplication.primaryScreen():
                label += " — Primary"
            self.monitor_combo.addItem(label, idx)
        cur_scr_idx = getattr(island, "target_screen_index", -1)
        found_idx = self.monitor_combo.findData(cur_scr_idx)
        self.monitor_combo.setCurrentIndex(found_idx if found_idx >= 0 else 0)
        self.monitor_combo.currentIndexChanged.connect(self._apply_live)
        form.addRow("Monitor:", self.monitor_combo)

        offset_row = QHBoxLayout()
        self.offset_slider = QSlider(Qt.Orientation.Horizontal)
        self.offset_slider.setRange(0, 48)
        self.offset_slider.setValue(int(getattr(island, "y_pos", 10)))
        self.offset_val = QLabel(f"{self.offset_slider.value()} px")
        self.offset_val.setMinimumWidth(42)
        self.offset_slider.valueChanged.connect(self._on_offset_changed)
        offset_row.addWidget(self.offset_slider)
        offset_row.addWidget(self.offset_val)
        form.addRow("Top Margin:", offset_row)

        sens_row = QHBoxLayout()
        self.sens_slider = QSlider(Qt.Orientation.Horizontal)
        self.sens_slider.setRange(25, 50)
        self.sens_slider.setValue(int(getattr(island, "scroll_sensitivity", 37)))
        self.sens_val = QLabel(str(self.sens_slider.value()))
        self.sens_val.setMinimumWidth(42)
        self.sens_slider.valueChanged.connect(self._on_sens_changed)
        sens_row.addWidget(self.sens_slider)
        sens_row.addWidget(self.sens_val)
        form.addRow("Scroll Sensitivity:", sens_row)

        self.fullscreen_chk = QCheckBox("Auto-hide during fullscreen apps & games")
        self.fullscreen_chk.setChecked(bool(getattr(island, "auto_hide_fullscreen", True)))
        self.fullscreen_chk.toggled.connect(self._apply_live)
        form.addRow("", self.fullscreen_chk)

        # ── Lyrics ───────────────────────────────────────────────────
        hdr_lyr = QLabel("LYRICS")
        hdr_lyr.setObjectName("sectionTitle")
        form.addRow(hdr_lyr)

        self.media_mod = next((m for m in island.modules if m.__class__.__name__ == "MediaModule"), None)

        self.lyrics_chk = QCheckBox("Show live synced lyrics in Media view")
        self.lyrics_chk.setChecked(bool(getattr(self.media_mod, "live_lyrics_enabled", True)))
        self.lyrics_chk.toggled.connect(self._apply_live)
        form.addRow("", self.lyrics_chk)

        self.lyrics_source_combo = QComboBox()
        self.lyrics_source_combo.addItem("Local .lrc + LRCLIB (Online)", "hybrid")
        self.lyrics_source_combo.addItem("Local .lrc Files Only (Offline / Commercial-safe)", "local")
        cur_src = getattr(self.media_mod, "lyrics_source_mode", "hybrid")
        src_idx = self.lyrics_source_combo.findData(cur_src)
        self.lyrics_source_combo.setCurrentIndex(src_idx if src_idx >= 0 else 0)
        self.lyrics_source_combo.currentIndexChanged.connect(self._apply_live)
        form.addRow("Lyrics Source:", self.lyrics_source_combo)

        dir_row = QHBoxLayout()
        self.lrc_dir_edit = QLineEdit(str(getattr(self.media_mod, "lyrics_local_dir", "") or ""))
        self.lrc_dir_edit.setPlaceholderText("Optional folder with .lrc files (e.g. Music\\Lyrics)")
        self.lrc_dir_edit.editingFinished.connect(self._apply_live)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_lrc_dir)
        dir_row.addWidget(self.lrc_dir_edit)
        dir_row.addWidget(browse_btn)
        form.addRow("Local .lrc Folder:", dir_row)

        root.addLayout(form)

        # ── Footer Buttons ───────────────────────────────────────────
        footer = QHBoxLayout()
        logs_btn = QPushButton("Open Logs Folder")
        logs_btn.clicked.connect(self._open_logs_folder)
        footer.addWidget(logs_btn)
        footer.addStretch(1)

        close_btn = QPushButton("Done")
        close_btn.setObjectName("primaryBtn")
        close_btn.clicked.connect(self._save_and_close)
        footer.addWidget(close_btn)
        root.addLayout(footer)

    def _on_offset_changed(self, val: int):
        self.offset_val.setText(f"{val} px")
        self._apply_live()

    def _on_sens_changed(self, val: int):
        self.sens_val.setText(str(val))
        self._apply_live()

    def _browse_lrc_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, "Select Local .lrc Folder", self.lrc_dir_edit.text() or os.path.expanduser("~"))
        if chosen:
            self.lrc_dir_edit.setText(chosen)
            self._apply_live()

    def _open_logs_folder(self):
        try:
            os.startfile(str(get_log_dir()))
        except Exception:
            pass

    def _apply_live(self):
        mode = self.theme_combo.currentData()
        self.island.set_appearance_mode(mode)

        scr_idx = self.monitor_combo.currentData()
        y_off = self.offset_slider.value()
        if hasattr(self.island, "set_display_position"):
            self.island.set_display_position(int(scr_idx), int(y_off))

        sens = int(self.sens_slider.value())
        self.island.scroll_sensitivity = sens
        QSettings("IsleGlass", "Settings").setValue("scroll_sensitivity", sens)

        if hasattr(self.island, "set_auto_hide_fullscreen"):
            self.island.set_auto_hide_fullscreen(self.fullscreen_chk.isChecked())

        if self.media_mod is not None:
            if hasattr(self.media_mod, "set_live_lyrics_enabled"):
                self.media_mod.set_live_lyrics_enabled(self.lyrics_chk.isChecked())
            if hasattr(self.media_mod, "set_lyrics_source_config"):
                self.media_mod.set_lyrics_source_config(
                    str(self.lyrics_source_combo.currentData()),
                    self.lrc_dir_edit.text().strip(),
                )

    def _save_and_close(self):
        self._apply_live()
        self.accept()
