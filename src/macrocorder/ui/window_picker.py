"""Full-desktop crosshair overlay for picking a Ghost BG playback target window with one click."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import QWidget

from macrocorder.core.win32_input import get_cursor_pos, get_window_at_point
from macrocorder.ui.themes import ThemePalette


class WindowPickerOverlay(QWidget):
    """Dimmed, crosshair-cursor layer over every monitor.

    Left-click picks the top-level window under the cursor (the overlay hides itself first,
    so WindowFromPoint sees the real window). Right-click or Esc cancels. Windows for which
    `is_own_window(hwnd)` is True (Macrocorder itself) are ignored and picking continues.
    """

    picked = Signal(int, str)  # hwnd, window title
    cancelled = Signal()

    def __init__(self, theme: ThemePalette, is_own_window: Callable[[int], bool]) -> None:
        super().__init__(None)
        self._theme = theme
        self._is_own_window = is_own_window
        self._message = "Click any window to target it  ·  Right-click / Esc to cancel"
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def apply_theme(self, theme: ThemePalette) -> None:
        self._theme = theme
        self.update()

    def start(self) -> None:
        geo = QRect()
        for screen in QGuiApplication.screens():
            geo = geo.united(screen.geometry())
        self.setGeometry(geo)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def cancel(self) -> None:
        if self.isVisible():
            self.hide()
            self.cancelled.emit()

    def _finish_pick(self, x: int, y: int) -> None:
        hit = get_window_at_point(x, y)
        if hit is None:
            self._message = "No window found there — try again  ·  Esc to cancel"
            self.start()
            self.update()
            return
        hwnd, title = hit
        if self._is_own_window(hwnd) or self._is_overlay_window(hwnd):
            self._message = "That's Macrocorder — pick another window  ·  Esc to cancel"
            self.start()
            self.update()
            return
        self.picked.emit(hwnd, title)

    def _is_overlay_window(self, hwnd: int) -> bool:
        """True for this picker overlay itself (a race after hide() can still hit-test it)."""
        try:
            return int(hwnd) == int(self.winId())
        except Exception:
            return False

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            x, y = get_cursor_pos()  # physical pixels, matches recorded macro coordinates
            self.hide()
            # Let the hide take effect before hit-testing the desktop underneath
            QTimer.singleShot(40, lambda: self._finish_pick(x, y))
        elif event.button() == Qt.MouseButton.RightButton:
            self.cancel()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Non-zero alpha everywhere so the layered window receives the click
        p.fillRect(self.rect(), QColor(0, 0, 0, 40))

        primary = QGuiApplication.primaryScreen()
        area = primary.geometry().translated(-self.geometry().topLeft()) if primary else self.rect()
        font = QFont(self.font())
        font.setPointSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        text_w = p.fontMetrics().horizontalAdvance(self._message) + 36
        pill = QRectF(area.center().x() - text_w / 2, area.top() + 28, text_w, 38)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._theme.blurple))
        p.drawRoundedRect(pill, 19, 19)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, self._message)
