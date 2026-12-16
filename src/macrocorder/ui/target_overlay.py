"""On-screen draggable numbered target pins (1 -> 2 -> 3 ...), path lines, and floating mini-bar."""

from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QScreen,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QMenu,
    QPushButton,
    QWidget,
)

from macrocorder.core.models import ClickTarget
from macrocorder.core.win32_input import (
    get_cursor_pos,
    get_window_center_physical,
    move_window_center_physical,
    normalized_client_to_screen,
    set_window_click_through,
)
from macrocorder.ui import icons
from macrocorder.ui.themes import ThemePalette, build_menu_stylesheet
from macrocorder.ui.window_drag import start_system_move


def _has_native_windows() -> bool:
    return QGuiApplication.platformName() == "windows"


def screen_at_physical(px: float, py: float) -> QScreen | None:
    """The screen showing a desktop pixel: each screen keeps its physical origin and is scaled from there."""
    for screen in QGuiApplication.screens():
        geo, dpr = screen.geometry(), screen.devicePixelRatio()
        if 0 <= (px - geo.x()) / dpr < geo.width() and 0 <= (py - geo.y()) / dpr < geo.height():
            return screen
    return None


def physical_to_logical(px: int, py: int) -> QPoint:
    """Map a desktop pixel to Qt coordinates."""
    screen = screen_at_physical(px, py)
    if screen is None:
        return QPoint(px, py)
    geo, dpr = screen.geometry(), screen.devicePixelRatio()
    return QPoint(round(geo.x() + (px - geo.x()) / dpr), round(geo.y() + (py - geo.y()) / dpr))


def scale_at_physical(px: float, py: float) -> float:
    screen = screen_at_physical(px, py)
    return screen.devicePixelRatio() if screen is not None else 1.0


class TargetPinWidget(QWidget):
    """Draggable always-on-top numbered circular target marker on the desktop.

    The pin's center is the pixel that gets clicked, so it is positioned in physical pixels. It does
    not use startSystemMove(): Windows pushes a window released above the top of the screen back
    down, which would move targets near the top edge.
    """

    moved = Signal(int)                # index
    selected = Signal(int)             # index
    remove_requested = Signal(int)     # index
    config_changed = Signal(int)       # index

    PIN_SIZE = 52

    def __init__(self, index: int, target: ClickTarget, theme: ThemePalette) -> None:
        super().__init__()
        self._index = index
        self._target = target
        self._theme = theme
        self._hovered = False
        self._selected = False
        self._active = False
        self._click_through = False
        self._drag_offset: QPoint | None = None
        self._drag_center: tuple[int, int] | None = None  # pin center minus cursor, physical
        self._place_on_show = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(self.PIN_SIZE, self.PIN_SIZE)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._refresh_tooltip()

    @property
    def index(self) -> int:
        return self._index

    @property
    def target(self) -> ClickTarget:
        return self._target

    def set_index(self, index: int) -> None:
        self._index = index
        self._refresh_tooltip()
        self.update()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.update()

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self.update()

    def set_click_through(self, enabled: bool) -> None:
        self._click_through = enabled
        set_window_click_through(int(self.winId()), enabled)
        self.update()

    def move_center_to_logical(self, lx: int, ly: int) -> None:
        self._place_on_show = False
        self.move(lx - self.PIN_SIZE // 2, ly - self.PIN_SIZE // 2)
        self.sync_target_from_window()

    def move_center_to_physical(self, px: int, py: int) -> None:
        self._target.x = int(px)
        self._target.y = int(py)
        if not self._place_on_target():
            dpr = self.devicePixelRatioF() or 1.0
            lx = int(round(px / dpr))
            ly = int(round(py / dpr))
            self.move(lx - self.PIN_SIZE // 2, ly - self.PIN_SIZE // 2)
        self._place_on_show = not self.isVisible()
        self._refresh_tooltip()

    def _place_on_target(self) -> bool:
        """Center the pin on its target; dividing by the scale is wrong on a second monitor."""
        return _has_native_windows() and move_window_center_physical(
            int(self.winId()), self._target.x, self._target.y
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._place_on_show:
            self._place_on_show = False
            self._place_on_target()

    def sync_target_from_window(self) -> None:
        phys = get_window_center_physical(int(self.winId())) if self.isVisible() else None
        if phys is not None:
            self._target.x, self._target.y = phys
        else:
            dpr = self.devicePixelRatioF() or 1.0
            c = self.geometry().center()
            self._target.x = int(round(c.x() * dpr))
            self._target.y = int(round(c.y() * dpr))
        self._refresh_tooltip()

    def physical_center(self) -> QPoint | None:
        # geometry() only follows a native move once its events are processed, so ask Windows
        center = get_window_center_physical(int(self.winId())) if _has_native_windows() else None
        return QPoint(*center) if center is not None else None

    def logical_center(self) -> QPoint:
        center = self.physical_center()
        return physical_to_logical(center.x(), center.y()) if center is not None else self.geometry().center()

    def _refresh_tooltip(self) -> None:
        btn = self._target.button.capitalize()
        clk = "Double " if self._target.clicks == 2 else ""
        self.setToolTip(
            f"Target #{self._index + 1} · ({self._target.x}, {self._target.y})\n"
            f"{clk}{btn} Click · {self._target.delay_ms}ms delay\n"
            f"Drag to move · Right-click to configure"
        )

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._click_through:
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            center = get_window_center_physical(int(self.winId())) if _has_native_windows() else None
            if center is not None:
                cx, cy = get_cursor_pos()
                self._drag_center = (center[0] - cx, center[1] - cy)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.selected.emit(self._index)
            event.accept()
        elif event.button() == Qt.MouseButton.RightButton:
            self.selected.emit(self._index)
            self._open_context_menu(event.globalPosition().toPoint())
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if not self._drag_to_cursor():
                self.move(event.globalPosition().toPoint() - self._drag_offset)
            self.sync_target_from_window()
            # A saved window-relative position no longer describes where the user put the pin
            self._target.rel_x = self._target.rel_y = None
            self.moved.emit(self._index)
            event.accept()

    def _drag_to_cursor(self) -> bool:
        if self._drag_center is None:
            return False
        cx, cy = get_cursor_pos()
        return move_window_center_physical(
            int(self.winId()), cx + self._drag_center[0], cy + self._drag_center[1]
        )

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            self._drag_center = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.sync_target_from_window()
            self.moved.emit(self._index)
            event.accept()

    def _open_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(build_menu_stylesheet(self._theme))
        act_left = menu.addAction("Left Click")
        act_right = menu.addAction("Right Click")
        act_double = menu.addAction("Double Left Click")
        menu.addSeparator()
        act_delay = menu.addAction(f"Set Delay ({self._target.delay_ms} ms)...")
        menu.addSeparator()
        act_remove = menu.addAction(f"Remove Target #{self._index + 1}")

        chosen = menu.exec(global_pos)
        if chosen == act_left:
            self._target.button = "left"
            self._target.clicks = 1
            self._refresh_tooltip()
            self.config_changed.emit(self._index)
            self.update()
        elif chosen == act_right:
            self._target.button = "right"
            self._target.clicks = 1
            self._refresh_tooltip()
            self.config_changed.emit(self._index)
            self.update()
        elif chosen == act_double:
            self._target.button = "left"
            self._target.clicks = 2
            self._refresh_tooltip()
            self.config_changed.emit(self._index)
            self.update()
        elif chosen == act_delay:
            val, ok = QInputDialog.getInt(
                self,
                f"Target #{self._index + 1} Delay",
                "Delay after clicking this target (ms):",
                self._target.delay_ms,
                10,
                30000,
                50,
            )
            if ok:
                self._target.delay_ms = val
                self._refresh_tooltip()
                self.config_changed.emit(self._index)
        elif chosen == act_remove:
            self.remove_requested.emit(self._index)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        radius = 19.0

        # Active or hover outer glow ring
        if self._active:
            glow = QColor(self._theme.green)
            glow.setAlpha(95)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(cx, cy), radius + 5.5, radius + 5.5)
        elif self._hovered or self._selected:
            glow = QColor(self._theme.blurple)
            glow.setAlpha(85)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawEllipse(QPointF(cx, cy), radius + 4.5, radius + 4.5)

        # Main circle fill (iOS frosted Discord dark / active green / click-through translucent)
        if self._active:
            fill = QColor(self._theme.green)
            fill.setAlpha(230)
            border_color = QColor("#FFFFFF")
        else:
            fill = QColor("#202438" if self._theme.is_dark else "#2B2D31")
            fill.setAlpha(175 if self._click_through else 225)
            border_color = QColor(self._theme.blurple if (self._hovered or self._selected) else "#F2F3F5")

        p.setBrush(fill)
        p.setPen(QPen(border_color, 2.4))
        p.drawEllipse(QPointF(cx, cy), radius, radius)

        # Crisp center number
        font = QFont("Segoe UI", 12, QFont.Weight.Bold)
        p.setFont(font)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(
            QRectF(0, 0, self.width(), self.height()),
            Qt.AlignmentFlag.AlignCenter,
            str(self._index + 1),
        )

        # Subtle badge dot for Right-click ("R") or Double-click ("2×")
        badge = "R" if self._target.button == "right" else ("2×" if self._target.clicks == 2 else "")
        if badge:
            br = QRectF(self.width() - 18, 2, 16, 14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._theme.blurple if badge == "2×" else self._theme.amber))
            p.drawRoundedRect(br, 6.0, 6.0)
            bfont = QFont("Segoe UI", 7, QFont.Weight.Bold)
            p.setFont(bfont)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, badge)


class PathLineWindow(QWidget):
    """Transparent click-through window painting one screen's part of the connecting lines."""

    def __init__(self, overlay: TargetPathOverlay) -> None:
        super().__init__()
        self._overlay = overlay
        self._origin = QPoint()
        self._scale = 1.0

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def cover(self, screen: QScreen) -> None:
        geo = screen.geometry()
        self._origin, self._scale = geo.topLeft(), screen.devicePixelRatio()
        if self.geometry() != geo:
            self.setGeometry(geo)
        if not self.isVisible():
            self.show()
            set_window_click_through(int(self.winId()), True)
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(1.0 / self._scale, 1.0 / self._scale)
        p.translate(-self._origin.x(), -self._origin.y())
        self._overlay.paint_lines(p, self._scale)


class TargetPathOverlay:
    """Connecting lines 1 -> 2 -> 3 between physical pin centers, over all screens.

    A window has a single scale, so one window across screens with different scaling misses the
    pins. Each screen gets its own window, and all of them paint the same desktop-pixel lines.
    """

    def __init__(self, theme: ThemePalette) -> None:
        self._theme = theme
        self._points: list[QPoint] = []
        self._active_index = -1
        self._windows: list[PathLineWindow] = []

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        for window in self._windows:
            window.update()

    def set_points(self, physical_points: list[QPoint], active_index: int = -1) -> None:
        self._points = list(physical_points)
        self._active_index = active_index
        if len(self._points) < 2:
            self.hide()
            return
        screens = QGuiApplication.screens()
        while len(self._windows) > len(screens):
            window = self._windows.pop()
            window.hide()
            window.deleteLater()
        while len(self._windows) < len(screens):
            self._windows.append(PathLineWindow(self))
        for window, screen in zip(self._windows, screens):
            window.cover(screen)

    def hide(self) -> None:
        for window in self._windows:
            window.hide()

    def paint_lines(self, p: QPainter, scale: float) -> None:
        """Paint all lines in desktop pixels; `scale` is that of the screen being painted."""
        for i, (first, second) in enumerate(zip(self._points, self._points[1:])):
            a, b = QPointF(first), QPointF(second)
            dx = b.x() - a.x()
            dy = b.y() - a.y()
            dist = math.hypot(dx, dy)
            # Start & end outside the 20px pin circles, which are drawn at their own screen's scale
            gap_a = 22.0 * scale_at_physical(a.x(), a.y())
            gap_b = 22.0 * scale_at_physical(b.x(), b.y())
            if dist < gap_a + gap_b:
                continue

            ux, uy = dx / dist, dy / dist
            start = QPointF(a.x() + ux * gap_a, a.y() + uy * gap_a)
            end = QPointF(b.x() - ux * gap_b, b.y() - uy * gap_b)

            is_active_seg = i == self._active_index
            color = QColor(self._theme.green if is_active_seg else self._theme.blurple)
            color.setAlpha(210 if is_active_seg else 165)

            width = (4.0 if is_active_seg else 3.2) * scale
            p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(start, end)

            # Clean directional chevron at midpoint
            mid = QPointF((start.x() + end.x()) / 2.0, (start.y() + end.y()) / 2.0)
            mid_scale = scale_at_physical(mid.x(), mid.y())
            tip, back, half = 4.8 * mid_scale, 4.0 * mid_scale, 5.0 * mid_scale

            path = QPainterPath()
            path.moveTo(mid.x() + ux * tip, mid.y() + uy * tip)
            path.lineTo(mid.x() - ux * back - uy * half, mid.y() - uy * back + ux * half)
            path.lineTo(mid.x() - ux * back + uy * half, mid.y() - uy * back - ux * half)
            path.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawPath(path)


class TargetFloatingBar(QWidget):
    """Compact floating iOS x Discord pill bar on screen for quick + / - / Play target setup."""

    add_requested = Signal()
    remove_last_requested = Signal()
    play_toggle_requested = Signal()
    show_app_requested = Signal()

    def __init__(self, theme: ThemePalette) -> None:
        super().__init__()
        self._theme = theme
        self._drag_offset: QPoint | None = None
        self._playing = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 7, 10, 7)  # 46 px high with the 32 px buttons
        lay.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)  # the size can't run away (window_drag.py)
        lay.setSpacing(6)

        self.count_lbl = QLabel("0 pts")
        self.count_lbl.setStyleSheet(
            "color: #B5BAC1; font-size: 11px; font-weight: 700; font-family: 'Cascadia Mono', 'Consolas', monospace;"
        )

        self.add_btn = QPushButton("+")
        self.add_btn.setFixedSize(32, 32)
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setToolTip("Add next numbered target")
        self.add_btn.clicked.connect(self.add_requested.emit)

        self.rem_btn = QPushButton("−")
        self.rem_btn.setFixedSize(32, 32)
        self.rem_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rem_btn.setToolTip("Remove last target")
        self.rem_btn.clicked.connect(self.remove_last_requested.emit)

        self.play_btn = QPushButton(" Play")
        self.play_btn.setFixedHeight(32)
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setToolTip("Run targets in sequence (1 → 2 → 3 ...)")
        self.play_btn.clicked.connect(self.play_toggle_requested.emit)

        self.app_btn = QPushButton("App")
        self.app_btn.setFixedHeight(30)
        self.app_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.app_btn.setToolTip("Show Macrocorder window")
        self.app_btn.clicked.connect(self.show_app_requested.emit)

        self.close_btn = QPushButton("×")
        self.close_btn.setFixedSize(26, 26)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("Hide floating bar")
        self.close_btn.clicked.connect(self.hide)

        lay.addWidget(self.count_lbl)
        lay.addWidget(self.add_btn)
        lay.addWidget(self.rem_btn)
        lay.addWidget(self.play_btn)
        lay.addWidget(self.app_btn)
        lay.addWidget(self.close_btn)

        self.apply_theme(theme)
        self.set_playing(False)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self.add_btn.setStyleSheet(
            f"QPushButton {{ background: {theme.blurple}; color: #FFF; border: none; border-radius: 16px; font-size: 16px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: {theme.blurple_hover}; }}"
        )
        self.rem_btn.setStyleSheet(
            f"QPushButton {{ background: #2B2D31; color: #F2F3F5; border: 1px solid #3F4147; border-radius: 16px; font-size: 15px; font-weight: 700; }}"
            f"QPushButton:hover {{ background: #383A40; }}"
        )
        self.app_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #B5BAC1; border: 1px solid #35373C; border-radius: 12px; padding: 0 9px; font-size: 11px; font-weight: 600; }"
            "QPushButton:hover { background: #2B2D31; color: #FFFFFF; }"
        )
        self.close_btn.setStyleSheet(
            "QPushButton { background: transparent; color: #80848E; border: none; border-radius: 13px; font-size: 14px; font-weight: 700; }"
            "QPushButton:hover { background: #2B2D31; color: #FFFFFF; }"
        )
        self.set_playing(self._playing)
        self.update()

    def set_count(self, count: int) -> None:
        self.count_lbl.setText(f"{count} pt" if count == 1 else f"{count} pts")
        self.rem_btn.setEnabled(count > 0)
        self.play_btn.setEnabled(count > 0 or self._playing)

    def set_playing(self, playing: bool) -> None:
        self._playing = playing
        if playing:
            self.play_btn.setText(" Stop")
            self.play_btn.setIcon(icons.icon_stop("#FFFFFF", 12))
            self.play_btn.setStyleSheet(
                f"QPushButton {{ background: {self._theme.red}; color: #FFF; border: none; border-radius: 15px; padding: 0 12px; font-size: 11px; font-weight: 700; }}"
                f"QPushButton:hover {{ background: {self._theme.red_hover}; }}"
            )
            self.add_btn.setEnabled(False)
            self.rem_btn.setEnabled(False)
        else:
            self.play_btn.setText(" Play")
            self.play_btn.setIcon(icons.icon_play("#FFFFFF", 12))
            self.play_btn.setStyleSheet(
                f"QPushButton {{ background: {self._theme.green}; color: #FFF; border: none; border-radius: 15px; padding: 0 12px; font-size: 11px; font-weight: 700; }}"
                f"QPushButton:hover {{ background: {self._theme.green_hover}; }}"
            )
            self.add_btn.setEnabled(True)

    def position_top_left(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self.move(geo.x() + 24, geo.y() + 24)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if start_system_move(self):
                self._drag_offset = None
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setBrush(QColor(self._theme.island_bg))
        p.setPen(QPen(QColor(self._theme.island_border), 1.2))
        p.drawRoundedRect(rect, self.height() / 2.0, self.height() / 2.0)


class TargetOverlayController(QObject):
    """Coordinates all on-screen numbered target pins, path lines, and floating bar."""

    targets_changed = Signal()
    target_selected = Signal(int)
    play_toggle_requested = Signal()
    show_app_requested = Signal()

    def __init__(self, theme: ThemePalette, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._pins: list[TargetPinWidget] = []
        self._pins_visible = True
        self._show_lines = True
        self._active_index = -1

        self._path_overlay = TargetPathOverlay(theme)
        self._floating_bar = TargetFloatingBar(theme)
        self._floating_bar.add_requested.connect(self.add_default_target)
        self._floating_bar.remove_last_requested.connect(self.remove_last_target)
        self._floating_bar.play_toggle_requested.connect(self.play_toggle_requested.emit)
        self._floating_bar.show_app_requested.connect(self.show_app_requested.emit)

        self._default_delay_ms = 200
        self._default_button = "left"
        self._default_clicks = 1

    @property
    def targets(self) -> list[ClickTarget]:
        return [pin.target for pin in self._pins]

    def set_defaults(self, delay_ms: int, button: str, clicks: int) -> None:
        self._default_delay_ms = max(10, int(delay_ms))
        self._default_button = button
        self._default_clicks = max(1, min(3, int(clicks)))

    def apply_delay_to_all(self, delay_ms: int) -> None:
        self._default_delay_ms = max(10, int(delay_ms))
        for pin in self._pins:
            pin.target.delay_ms = self._default_delay_ms
            pin._refresh_tooltip()
        self.targets_changed.emit()

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self._path_overlay.apply_theme(theme)
        self._floating_bar.apply_theme(theme)
        for pin in self._pins:
            pin.apply_theme(theme)

    def add_default_target(self) -> None:
        """Spawn the next auto-incremented pin neatly staggered from the previous pin."""
        screen = QGuiApplication.primaryScreen()
        geo = screen.availableGeometry() if screen is not None else QRectF(0, 0, 1280, 720).toRect()

        if self._pins:
            prev = self._pins[-1].logical_center()
            lx = prev.x() + 68
            ly = prev.y() - 42
            # Wrap gently if approaching edge of screen
            if lx > geo.right() - 80:
                lx = geo.x() + 180
                ly = prev.y() + 64
            if ly < geo.top() + 80 or ly > geo.bottom() - 80:
                ly = geo.center().y()
        else:
            lx = geo.center().x()
            ly = geo.center().y()

        tgt = ClickTarget(
            x=lx,
            y=ly,
            button=self._default_button,
            delay_ms=self._default_delay_ms,
            clicks=self._default_clicks,
        )
        pin = self._create_pin(tgt)
        pin.move_center_to_logical(lx, ly)
        if self._pins_visible:
            pin.show()
            pin.sync_target_from_window()
        self._refresh_all()

    def load_targets(self, targets: list[ClickTarget], target_hwnd: int | None = None) -> None:
        """Replace all pins; window-relative ones are placed over `target_hwnd` when it is usable."""
        self.clear_targets(emit=False)
        for t in targets:
            copy_t = replace(t)
            pin = self._create_pin(copy_t)
            pin.move_center_to_physical(copy_t.x, copy_t.y)
            if self._pins_visible:
                pin.show()
        self.align_to_window(target_hwnd)
        self._refresh_all()

    def align_to_window(self, target_hwnd: int | None) -> None:
        """Move pins with a saved window-relative position to where Ghost BG will click."""
        for pin in self._pins:
            if pin.target.rel_x is None or pin.target.rel_y is None:
                continue
            point = normalized_client_to_screen(target_hwnd, pin.target.rel_x, pin.target.rel_y)
            if point is not None:
                pin.move_center_to_physical(*point)
        self._update_path_lines()

    def _create_pin(self, target: ClickTarget) -> TargetPinWidget:
        idx = len(self._pins)
        pin = TargetPinWidget(idx, target, self._theme)
        pin.moved.connect(self._on_pin_moved)
        pin.selected.connect(self.select_target)
        pin.remove_requested.connect(self.remove_target)
        pin.config_changed.connect(lambda _i: self.targets_changed.emit())
        self._pins.append(pin)
        return pin

    def remove_last_target(self) -> None:
        if self._pins:
            self.remove_target(len(self._pins) - 1)

    def remove_target(self, index: int) -> None:
        if 0 <= index < len(self._pins):
            pin = self._pins.pop(index)
            pin.hide()
            pin.deleteLater()
            self._renumber()
            self._refresh_all()

    def move_target_order(self, index: int, delta: int) -> int:
        new_idx = index + delta
        if 0 <= index < len(self._pins) and 0 <= new_idx < len(self._pins):
            self._pins[index], self._pins[new_idx] = self._pins[new_idx], self._pins[index]
            self._renumber()
            self._refresh_all()
            return new_idx
        return index

    def clear_targets(self, emit: bool = True) -> None:
        for pin in self._pins:
            pin.hide()
            pin.deleteLater()
        self._pins.clear()
        self._active_index = -1
        self._path_overlay.hide()
        self._floating_bar.set_count(0)
        if emit:
            self.targets_changed.emit()

    def select_target(self, index: int) -> None:
        for i, pin in enumerate(self._pins):
            pin.set_selected(i == index)
        self.target_selected.emit(index)

    def set_pins_visible(self, visible: bool) -> None:
        self._pins_visible = visible
        for pin in self._pins:
            if visible:
                pin.show()
            else:
                pin.hide()
        self._update_path_lines()

    def set_show_lines(self, show: bool) -> None:
        self._show_lines = show
        self._update_path_lines()

    def show_floating_bar(self) -> None:
        if not self._floating_bar.isVisible():
            self._floating_bar.position_top_left()
            self._floating_bar.show()
        self._floating_bar.raise_()

    def hide_floating_bar(self) -> None:
        self._floating_bar.hide()

    def set_playback_mode(self, playing: bool) -> None:
        """Make numbered pins click-through during playback so OS clicks hit beneath them."""
        self._floating_bar.set_playing(playing)
        for pin in self._pins:
            pin.set_click_through(playing)
            if not playing:
                pin.set_active(False)
        if not playing:
            self._active_index = -1
            self._update_path_lines()

    def highlight_active_target(self, target_index: int) -> None:
        self._active_index = target_index
        for i, pin in enumerate(self._pins):
            pin.set_active(i == target_index)
        self._update_path_lines()

    def is_point_on_overlay(self, x: int, y: int) -> bool:
        pt = QPoint(x, y)
        if self._floating_bar.isVisible() and self._floating_bar.frameGeometry().contains(pt):
            return True
        return False

    def dismiss_all(self) -> None:
        self.clear_targets(emit=False)
        self._path_overlay.hide()
        self._floating_bar.hide()

    def _renumber(self) -> None:
        for i, pin in enumerate(self._pins):
            pin.set_index(i)

    def _on_pin_moved(self, _index: int) -> None:
        self._update_path_lines()
        self.targets_changed.emit()

    def _update_path_lines(self) -> None:
        if self._pins_visible and self._show_lines and len(self._pins) >= 2:
            pts = [pin.physical_center() or pin.logical_center() for pin in self._pins]
            self._path_overlay.set_points(pts, active_index=self._active_index)
        else:
            self._path_overlay.hide()

    def _refresh_all(self) -> None:
        self._floating_bar.set_count(len(self._pins))
        self._update_path_lines()
        self.targets_changed.emit()
