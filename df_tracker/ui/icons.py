from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_PIXMAP_CACHE: dict[tuple[str, str, int], QPixmap] = {}


def make_vector_pixmap(name: str, color_hex: str = "#e8d8c0", size: int = 16) -> QPixmap:
    """Return a cached crisp vector pixmap rendered once with QPainter."""
    px = max(8, int(size))
    key = (str(name), str(color_hex), px)
    cached = _PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached

    pix = QPixmap(px, px)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    try:
        color = QColor(color_hex)
        stroke = max(1.3, px * 0.12)
        pen = QPen(color, stroke)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

        if name == "lock":
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(px * 0.30, px * 0.15, px * 0.40, px * 0.46), 0, 180 * 16)
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(px * 0.22, px * 0.44, px * 0.56, px * 0.42), px * 0.08, px * 0.08)
        elif name == "unlock":
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawArc(QRectF(px * 0.38, px * 0.14, px * 0.40, px * 0.44), 10 * 16, 170 * 16)
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(px * 0.20, px * 0.46, px * 0.54, px * 0.40), px * 0.08, px * 0.08)
        elif name == "pause":
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(px * 0.24, px * 0.20, px * 0.19, px * 0.60), px * 0.05, px * 0.05)
            painter.drawRoundedRect(QRectF(px * 0.57, px * 0.20, px * 0.19, px * 0.60), px * 0.05, px * 0.05)
        elif name == "play":
            path = QPainterPath()
            path.moveTo(px * 0.28, px * 0.18)
            path.lineTo(px * 0.80, px * 0.50)
            path.lineTo(px * 0.28, px * 0.82)
            path.closeSubpath()
            painter.setBrush(color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPath(path)
        elif name == "minimize":
            painter.setPen(pen)
            painter.drawLine(QPointF(px * 0.20, px * 0.58), QPointF(px * 0.80, px * 0.58))
        elif name == "expand":
            painter.setPen(pen)
            painter.drawLine(QPointF(px * 0.20, px * 0.50), QPointF(px * 0.80, px * 0.50))
            painter.drawLine(QPointF(px * 0.50, px * 0.20), QPointF(px * 0.50, px * 0.80))
        elif name == "check":
            painter.setPen(pen)
            path = QPainterPath()
            path.moveTo(px * 0.18, px * 0.52)
            path.lineTo(px * 0.42, px * 0.76)
            path.lineTo(px * 0.84, px * 0.24)
            painter.drawPath(path)
        elif name == "cross":
            painter.setPen(pen)
            painter.drawLine(QPointF(px * 0.24, px * 0.24), QPointF(px * 0.76, px * 0.76))
            painter.drawLine(QPointF(px * 0.76, px * 0.24), QPointF(px * 0.24, px * 0.76))
        elif name == "loot":
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(px * 0.16, px * 0.30, px * 0.68, px * 0.52), px * 0.08, px * 0.08)
            painter.drawLine(QPointF(px * 0.16, px * 0.48), QPointF(px * 0.84, px * 0.48))
            painter.drawLine(QPointF(px * 0.44, px * 0.48), QPointF(px * 0.56, px * 0.48))
    finally:
        painter.end()

    _PIXMAP_CACHE[key] = pix
    return pix


def make_vector_icon(name: str, color_hex: str = "#e8d8c0", size: int = 16) -> QIcon:
    return QIcon(make_vector_pixmap(name, color_hex, size))
