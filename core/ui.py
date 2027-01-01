"""Drawing helpers shared by the minimal module panels."""

# pyrefly: ignore [missing-import]
from PySide6.QtGui import QColor, QFont


def white(alpha: float) -> QColor:
    return QColor(255, 255, 255, int(round(alpha)))


def ui_font(size: float, weight: QFont.Weight) -> QFont:
    font = QFont()
    font.setFamilies(["Segoe UI Variable Display", "Segoe UI"])
    font.setPointSizeF(size)
    font.setWeight(weight)
    return font
