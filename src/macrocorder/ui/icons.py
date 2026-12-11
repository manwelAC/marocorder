"""Crisp programmatic vector icons painted with QPainter for retina/high-DPI sharpness."""

from __future__ import annotations

import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap

# Frame sizes of the official multi-resolution Windows icon (assets/macrocorder.ico)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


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


def app_logo_image(size: int) -> QImage:
    """The app logo as an exact `size` x `size` ARGB image (drawn at 2x, then downsampled)."""
    img = app_logo_pixmap(size).toImage()
    img = img.scaled(
        size,
        size,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    img.setDevicePixelRatio(1.0)
    return img.convertToFormat(QImage.Format.Format_ARGB32)


def app_logo_icon() -> QIcon:
    """Multi-size QIcon of the app logo (title bar, taskbar, Alt+Tab). Requires a QGuiApplication."""
    icon = QIcon()
    for n in ICO_SIZES:
        icon.addPixmap(QPixmap.fromImage(app_logo_image(n)))
    return icon


def app_logo_png_bytes(size: int) -> bytes:
    """PNG-encoded app logo at `size` x `size` pixels. Requires a QGuiApplication."""
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not app_logo_image(size).save(buf, "PNG"):
        raise RuntimeError(f"Failed to encode {size}px logo as PNG")
    data = bytes(buf.data())
    buf.close()
    return data


def build_ico_bytes(frames: list[tuple[int, bytes]]) -> bytes:
    """Pack (size, png_bytes) frames into a Windows .ico container (PNG-compressed entries)."""
    header = struct.pack("<HHH", 0, 1, len(frames))  # reserved, type 1 = icon, count
    offset = len(header) + 16 * len(frames)
    entries = b""
    images = b""
    for size, png in frames:
        dim = 0 if size >= 256 else size  # 0 means 256 in ICONDIRENTRY
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        images += png
        offset += len(png)
    return header + entries + images


def write_app_icon_files(assets_dir: Path, sizes: tuple[int, ...] = ICO_SIZES) -> tuple[Path, Path]:
    """Write assets_dir/macrocorder.ico (all `sizes`) and assets_dir/macrocorder.png (256 px)."""
    assets_dir = Path(assets_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)
    ico_path = assets_dir / "macrocorder.ico"
    png_path = assets_dir / "macrocorder.png"
    ico_path.write_bytes(build_ico_bytes([(n, app_logo_png_bytes(n)) for n in sizes]))
    png_path.write_bytes(app_logo_png_bytes(256))
    return ico_path, png_path
