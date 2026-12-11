"""Crisp programmatic vector icons painted with QPainter for retina/high-DPI sharpness."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def _render_icon(size: int, draw_fn) -> QIcon:
    scale = 2
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.GlobalColor.transparent)
    px.setDevicePixelRatio(scale)

    painter = QPainter(px)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    draw_fn(painter, size)
    painter.end()
    return QIcon(px)


def icon_record(color: str = "#FFFFFF", size: int = 18) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        c = QColor(color)
        p.setPen(QPen(c, 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(2.2, 2.2, s - 4.4, s - 4.4))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        m = s * 0.31
        p.drawEllipse(QRectF(m, m, s - 2 * m, s - 2 * m))

    return _render_icon(size, draw)


def icon_stop(color: str = "#FFFFFF", size: int = 18) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        m = s * 0.25
        p.drawRoundedRect(QRectF(m, m, s - 2 * m, s - 2 * m), 3.0, 3.0)

    return _render_icon(size, draw)


def icon_play(color: str = "#FFFFFF", size: int = 18) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        path = QPainterPath()
        path.moveTo(s * 0.30, s * 0.20)
        path.lineTo(s * 0.80, s * 0.50)
        path.lineTo(s * 0.30, s * 0.80)
        path.closeSubpath()
        p.drawPath(path)

    return _render_icon(size, draw)


def icon_save(color: str = "#B5BAC1", size: int = 16) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        pen = QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(2.5, 2.5, s - 5.0, s - 5.0), 2.5, 2.5)
        p.drawRect(QRectF(5.0, 2.5, s - 10.0, 4.0))
        p.drawRect(QRectF(4.8, s - 6.5, s - 9.6, 4.0))

    return _render_icon(size, draw)


def icon_folder(color: str = "#B5BAC1", size: int = 16) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        pen = QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.moveTo(2.5, 4.5)
        path.lineTo(6.5, 4.5)
        path.lineTo(8.0, 6.2)
        path.lineTo(s - 2.5, 6.2)
        path.lineTo(s - 2.5, s - 3.0)
        path.lineTo(2.5, s - 3.0)
        path.closeSubpath()
        p.drawPath(path)

    return _render_icon(size, draw)


def icon_trash(color: str = "#B5BAC1", size: int = 16) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        pen = QPen(QColor(color), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(3.0, 4.8), QPointF(s - 3.0, 4.8))
        p.drawLine(QPointF(6.2, 2.8), QPointF(s - 6.2, 2.8))
        p.drawRoundedRect(QRectF(4.2, 4.8, s - 8.4, s - 7.3), 1.8, 1.8)
        p.drawLine(QPointF(s * 0.41, 7.5), QPointF(s * 0.41, s - 4.8))
        p.drawLine(QPointF(s * 0.59, 7.5), QPointF(s * 0.59, s - 4.8))

    return _render_icon(size, draw)


def icon_pin(color: str = "#B5BAC1", size: int = 16) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        pen = QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawLine(QPointF(s * 0.50, s * 0.62), QPointF(s * 0.50, s * 0.88))
        p.drawLine(QPointF(s * 0.28, s * 0.60), QPointF(s * 0.72, s * 0.60))
        p.drawRoundedRect(QRectF(s * 0.35, s * 0.18, s * 0.30, s * 0.42), 2.0, 2.0)

    return _render_icon(size, draw)


def icon_sparkles(color: str = "#B5BAC1", size: int = 16) -> QIcon:
    def draw(p: QPainter, s: int) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        cx, cy = s * 0.5, s * 0.5
        r_out = s * 0.36
        r_in = s * 0.12
        path = QPainterPath()
        pts = [
            (cx, cy - r_out),
            (cx + r_in, cy - r_in),
            (cx + r_out, cy),
            (cx + r_in, cy + r_in),
            (cx, cy + r_out),
            (cx - r_in, cy + r_in),
            (cx - r_out, cy),
            (cx - r_in, cy - r_in),
        ]
        path.moveTo(*pts[0])
        for x, y in pts[1:]:
            path.lineTo(x, y)
        path.closeSubpath()
        p.drawPath(path)

    return _render_icon(size, draw)


def app_logo_pixmap(size: int = 28) -> QPixmap:
    """Create a sleek iOS squircle app icon in Discord Blurple with a cursor+pulse glyph."""
    scale = 2
    px = QPixmap(size * scale, size * scale)
    px.fill(Qt.GlobalColor.transparent)
    px.setDevicePixelRatio(scale)

    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#5865F2"))
    p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.28, size * 0.28)

    # Outer subtle ring
    p.setPen(QPen(QColor(255, 255, 255, 70), 1.4))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(size * 0.18, size * 0.18, size * 0.64, size * 0.64))

    # Crisp cursor arrow in white
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#FFFFFF"))
    arrow = QPainterPath()
    arrow.moveTo(size * 0.36, size * 0.28)
    arrow.lineTo(size * 0.72, size * 0.56)
    arrow.lineTo(size * 0.54, size * 0.59)
    arrow.lineTo(size * 0.45, size * 0.74)
    arrow.closeSubpath()
    p.drawPath(arrow)

    # Small red rec dot accent
    p.setBrush(QColor("#F23F42"))
    p.drawEllipse(QRectF(size * 0.64, size * 0.22, size * 0.18, size * 0.18))
    p.end()
    return px
